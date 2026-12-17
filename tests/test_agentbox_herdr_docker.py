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


ROOT = Path(__file__).resolve().parents[1]
launcher = runpy.run_path(str(ROOT / "bin/agentbox"))
subprocess.run([str(ROOT / "bin/agentbox"), "herdr", "build"], check=True)

with tempfile.TemporaryDirectory() as temp:
    root = Path(temp)
    config = root / "agentbox.toml"
    config.write_text('network = "off"\npersist_home = false\npersist_skills = false\n')
    cmd = launcher["run_command"](config, "codex", [], herdr=True)
    cid = subprocess.check_output([*cmd[:2], "--detach", *cmd[2:]], text=True).strip()
    docker = ["docker", "exec", cid]
    try:
        for _ in range(25):
            ready = subprocess.run([
                "docker", "exec", "--env", "XDG_CONFIG_HOME=/tmp/agentbox-herdr/config",
                "--env", "XDG_STATE_HOME=/tmp/agentbox-herdr/state",
                "--env", "XDG_RUNTIME_DIR=/tmp/agentbox-herdr/run",
                cid, "herdr", "api", "snapshot"
            ], capture_output=True, text=True)
            if ready.returncode == 0:
                break
            time.sleep(0.4)
        assert ready.returncode == 0, ready.stderr
        assert isinstance(json.loads(ready.stdout), dict)
        attach_and_detach(cid)
        attach_and_detach(cid)
        version = subprocess.check_output([*docker, "codex", "--version"], text=True)
        assert "codex" in version
        subprocess.run([*docker, "python3", "-c",
                        "import os,socket; assert os.geteuid() and socket.if_nameindex()==[(1,'lo')]; "
                        "assert not os.path.exists('/var/run/docker.sock')"], check=True)
    except BaseException:
        subprocess.run(["docker", "logs", cid], check=False)
        raise
    finally:
        subprocess.run(["docker", "stop", cid], check=False)
