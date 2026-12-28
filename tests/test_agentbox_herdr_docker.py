"""Integration: build Herdr, verify the live isolated server and CLI reuse."""
import errno
import fcntl
import json
import os
import pty
import select
import signal
import struct
import termios
from pathlib import Path
import runpy
import subprocess
import tempfile
import time

def attach_and_detach(cid):
    pid, tty = pty.fork()
    if pid == 0:
        fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 100, 0, 0))
        os.execvp("docker", ["docker", "exec", "-it", "--detach-keys", "ctrl-p,ctrl-q",
                             "--env", "TERM=xterm-256color",
                             cid, "agentbox-herdr-attach"])
    output = bytearray()
    sent = False
    try:
        until = time.monotonic() + 10
        while time.monotonic() < until:
            if select.select([tty], [], [], 0.2)[0]:
                try:
                    output.extend(os.read(tty, 65536))
                except OSError as error:
                    if error.errno != errno.EIO:
                        raise
            if not sent and b"\x1b[?2026l" in output:
                # Exercise a supported disconnect without emulating a WSL terminal's
                # key-event protocol. The options match the production launcher.
                os.write(tty, b"\x10\x11")  # Docker detach: Ctrl+P, Ctrl+Q.
                sent = True
            ended, status = os.waitpid(pid, os.WNOHANG)
            if ended:
                pid = None
                code = os.waitstatus_to_exitcode(status)
                # Docker exec can signal a successful escape as exit 1. Do not
                # accept unrelated errors, and the next attach must still work.
                detached = code == 0 or (code == 1 and b"read escape sequence" in output)
                assert sent and detached, (code, bytes(output[-2000:]))
                return
        raise AssertionError(f"Herdr attach/detach timed out: {bytes(output[-2000:])!r}")
    finally:
        os.close(tty)
        if pid is not None:
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)


def herdr_api(cid, *args):
    return subprocess.check_output([
        "docker", "exec", "--env", "XDG_CONFIG_HOME=/tmp/agentbox-herdr/config",
        "--env", "XDG_STATE_HOME=/tmp/agentbox-herdr/state",
        "--env", "XDG_RUNTIME_DIR=/tmp/agentbox-herdr/run",
        cid, "herdr", *args
    ], text=True, timeout=20)


def wait_ready(cid):
    for _ in range(25):
        try:
            assert isinstance(json.loads(herdr_api(cid, "api", "snapshot")), dict)
            return
        except subprocess.CalledProcessError:
            time.sleep(0.4)
    raise AssertionError("Herdr did not become ready")


def check_shell(cid, *, seed_history):
    panes = json.loads(herdr_api(cid, "pane", "list"))["result"]["panes"]
    pane = panes[0]["pane_id"]
    # First wait until the default shell is ready and report useful diagnostics;
    # some terminals attach before Zsh finishes initializing completion.
    herdr_api(cid, "pane", "wait-output", pane, "--match", "%", "--timeout", "10000")
    # A real command in a default pane, not a separately launched zsh.
    command = ('print -r -- SHELL_CHECK "$ZSH_VERSION" "$SHELL" "$HISTFILE" "$options[sharehistory]" '
               '$+functions[_zsh_autosuggest_accept] $+functions[_zsh_highlight]; '
               '[[ -n "$ZSH_VERSION" && "$SHELL" = /bin/bash && '
               '-o sharehistory && -o histignorespace && '
               '$HISTFILE = "$HOME/.zsh_history" && '
               '$+functions[_zsh_autosuggest_accept] = 1 && '
               '$+functions[_zsh_highlight] = 1 ]] && '
               'print -r -- HERDR_SHELL_$((41+1))')
    herdr_api(cid, "pane", "send-text", pane, command)
    herdr_api(cid, "pane", "send-keys", pane, "enter")
    herdr_api(cid, "pane", "wait-output", pane, "--match", "HERDR_SHELL_42", "--timeout", "10000")
    if seed_history:
        # Seed history with a command whose output is not literally in its input.
        herdr_api(cid, "pane", "send-text", pane, "print -r -- HERDR_HISTORY_$((51+1))")
        herdr_api(cid, "pane", "send-keys", pane, "enter")
        herdr_api(cid, "pane", "wait-output", pane, "--match", "HERDR_HISTORY_52", "--timeout", "10000")
    else:
        # The previous container is gone. Accept the history suggestion with Right.
        herdr_api(cid, "pane", "send-text", pane, "print -r -- HERDR_HIST")
        herdr_api(cid, "pane", "wait-output", pane, "--match", "ORY_$((51+1))", "--timeout", "10000")
        herdr_api(cid, "pane", "send-keys", pane, "right", "enter")
        herdr_api(cid, "pane", "wait-output", pane, "--match", "HERDR_HISTORY_52", "--timeout", "10000")


ROOT = Path(__file__).resolve().parents[1]
launcher = runpy.run_path(str(ROOT / "bin/agentbox"))
subprocess.run([str(ROOT / "bin/agentbox"), "herdr", "build"], check=True)
assert launcher["matching_herdr_image_id"]() is not None, "fresh derived image must match base and source revision"

with tempfile.TemporaryDirectory() as temp:
    root = Path(temp)
    # Isolated persistent profile for the test only; do not touch the user's state.
    os.environ["XDG_STATE_HOME"] = str(root / "state")
    config = root / "agentbox.toml"
    config.write_text('network = "off"\npersist_home = true\npersist_skills = false\n')
    for seed_history in (True, False):
        cmd = launcher["run_command"](config, "codex", [], herdr=True)
        cid = subprocess.check_output([*cmd[:2], "--detach", *cmd[2:]], text=True).strip()
        docker = ["docker", "exec", cid]
        try:
            wait_ready(cid)
            attach_and_detach(cid)
            check_shell(cid, seed_history=seed_history)
            attach_and_detach(cid)
            version = subprocess.check_output([*docker, "codex", "--version"], text=True)
            assert "codex" in version
            subprocess.run([*docker, "python3", "-c",
                            "import os,socket; assert os.geteuid() and socket.if_nameindex()==[(1,'lo')]; "
                            "assert not os.path.exists('/var/run/docker.sock')"], check=True)
        except BaseException:
            try:
                for pane in json.loads(herdr_api(cid, "pane", "list"))["result"]["panes"]:
                    print(herdr_api(cid, "pane", "read", pane["pane_id"], "--source", "recent-unwrapped"),
                          flush=True)
            except Exception:
                pass
            subprocess.run(["docker", "logs", cid], check=False)
            raise
        finally:
            subprocess.run(["docker", "stop", cid], check=True)
