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
