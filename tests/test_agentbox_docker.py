"""Linux Docker smoke test: build the image with bin/agentbox build first."""
from pathlib import Path
import runpy
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
launcher = runpy.run_path(str(ROOT / "bin/agentbox"))

with tempfile.TemporaryDirectory() as temp:
    root = Path(temp)
    (root / "reference").mkdir()
    (root / "ref-child").mkdir()
    (root / "ref-child" / "glob-file").write_text("yes")
    (root / "project").mkdir()
    (root / "reference" / "can-read").write_text("yes")
    config = root / "agentbox.toml"
    config.write_text('workdir="project"\n'
                      '[[mounts]]\nname="project"\npath="project"\nmode="rw"\n'
                      '[[mounts]]\nname="reference"\npath="reference"\nmode="ro"\n'
                      '[[mounts]]\nname="group"\npath="ref-*"\nmode="ro"\n')
    cmd = launcher["run_command"](config, "omp", [])
    script = """
import os, socket
from pathlib import Path
assert os.geteuid() != 0
assert Path.cwd() == Path('/workspace/project')
Path('can-write').write_text('yes')
assert Path('/workspace/reference/can-read').read_text() == 'yes'
try:
    Path('/workspace/reference/no-write').write_text('no')
except PermissionError:
    pass
except OSError as e:
    import errno
    assert e.errno == errno.EROFS, e
else:
    raise AssertionError('read-only mount is writable')
assert [name for _, name in socket.if_nameindex()] == ['lo']
assert Path('/workspace/group/ref-child/glob-file').read_text() == "yes"
assert not Path('/var/run/docker.sock').exists()
"""
    # Test the exact container arguments, swapping only the executable under test.
    subprocess.run([*cmd[:-1], "python3", "-c", script], check=True)
    assert (root / "project" / "can-write").read_text() == "yes"


# Verify an actual Docker bind with an isolated AGY rule and writable journal.
# Substitute the test command for the CLI; no login/real model is needed.
with tempfile.TemporaryDirectory() as temp:
    root = Path(temp)
    config = root / "agentbox.toml"
    for persist in (False, True):
        config.write_text(f"task_logs=true\npersist_home={str(persist).lower()}\n")
        fn = launcher["run_command"]
        # Keep test logs and test HOME outside the checkout.
        original = fn.__globals__["ROOT"]
        original_state = fn.__globals__["state_root"]
        try:
            fn.__globals__["ROOT"] = root
            fn.__globals__["state_root"] = lambda: root / "state"
            cmd = fn(config, "agy", [])
        finally:
            fn.__globals__["ROOT"] = original
            fn.__globals__["state_root"] = original_state
        script = """
import os
from pathlib import Path
p = Path('/task-log/status.md')
p.write_text(p.read_text() + 'Docker wrote this update.')
rule = Path('/home/agent/.gemini/config/rules/agentbox-task-journal.md')
assert 'trigger: always_on' in rule.read_text()
assert '/task-log/status.md' in rule.read_text()
assert not os.access(rule, os.W_OK)
"""
        subprocess.run([*cmd[:-1], "python3", "-c", script], check=True)
    logs = list((root / "tasks").glob("*/status.md"))
    assert len(logs) == 2
    assert all("Docker wrote this update." in p.read_text() for p in logs)

# Compare shared and CLI-private binds using the real image and runtime,
# without launching a model or accessing the network.
with tempfile.TemporaryDirectory() as temp:
    root = Path(temp)
    config = root / "agentbox.toml"
    fn = launcher["run_command"]
    state = fn.__globals__["state_root"]
    scope = fn.__globals__
    destinations = {
        "codex": ("codex", ".codex/skills"),
        "agy": ("agy", ".gemini/config/skills"),
        "omp": ("omp/skills", ".omp/agent/skills"),
    }
    try:
        scope["state_root"] = lambda: root / "state"
        base = scope["profile_state"](config) / "skills"
        for persist in (False, True):
            config.write_text(f"persist_home={str(persist).lower()}\n")
            for tool, (folder, target) in destinations.items():
                cmd = fn(config, tool, ["--version"])
                shared = base / "shared/smoke/SKILL.md"
                shared.parent.mkdir(exist_ok=True)
                shared.write_text("shared skill")
                own = base / folder / "mine/SKILL.md"
                if own.exists():
                    own.unlink()
                script = """
import errno, sys
from pathlib import Path
home = Path.home()
shared = home / '.agents/skills/smoke/SKILL.md'
assert shared.read_text() == 'shared skill'
try:
    shared.write_text('should not write')
except OSError as e:
    assert e.errno in (errno.EROFS, errno.EACCES), e
else:
    raise AssertionError('shared skills are writable')
private = home / sys.argv[1] / 'mine/SKILL.md'
private.parent.mkdir(exist_ok=True)
private.write_text('private skill')
if sys.argv[1] == '.omp/agent/skills':
    (home / '.omp/agent/managed-skills/smoke.txt').write_text('managed skill')
"""
                prefix = cmd[:cmd.index(scope["image"]()) + 1]
                subprocess.run([*prefix, "python3", "-c", script, target], check=True)
                assert shared.read_text() == "shared skill"
                assert own.read_text() == "private skill"
        assert (base / "omp/managed/smoke.txt").read_text() == "managed skill"
    finally:
        scope["state_root"] = state

# A new container should see the same CLI state by default. Explicit false
# uses a fresh HOME without deleting the persistent state.
with tempfile.TemporaryDirectory() as temp:
    root = Path(temp)
    config = root / "agentbox.toml"
    config.touch()
    fn = launcher["run_command"]
    state = fn.__globals__["state_root"]
    try:
        fn.__globals__["state_root"] = lambda: root / "state"
        for contents, script in (
            ("", "marker.write_text('saved')"),
            ("", "assert marker.read_text() == 'saved'"),
            ("persist_home = false\n", "assert not marker.exists()"),
            ("", "assert marker.read_text() == 'saved'"),
        ):
            config.write_text(contents)
            cmd = fn(config, "omp", ["--version"])
            prefix = cmd[:cmd.index(launcher["image"]()) + 1]
            subprocess.run(
                [*prefix, "python3", "-c",
                 "from pathlib import Path; marker = Path.home() / 'state'; " + script],
                check=True,
            )
    finally:
        fn.__globals__["state_root"] = state
