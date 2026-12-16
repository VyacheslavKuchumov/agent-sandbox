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
