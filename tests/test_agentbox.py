"""Launcher tests do not require a Docker daemon."""
import json
from pathlib import Path
import os
import subprocess
import tempfile
import unittest

LAUNCHER = Path(__file__).resolve().parents[1] / "bin" / "agentbox"


class LauncherTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config = self.root / "agentbox.toml"
        self.config.touch()
        self.project = self.root / "project with spaces"
        self.reference = self.root / "reference"
        self.project.mkdir()
        self.reference.mkdir()
        fake = self.root / "docker"
        fake.write_text("#!/usr/bin/env python3\nimport json,sys\nprint(json.dumps(sys.argv[1:]))\n")
        fake.chmod(0o755)
        self.env = os.environ | {"PATH": f"{self.root}:{os.environ['PATH']}",
                                 "XDG_STATE_HOME": str(self.root / "state")}

    def call(self, *args):
        return subprocess.run([str(LAUNCHER), "--config", str(self.config), *args],
                              env=self.env, capture_output=True, text=True, check=False)

    def options(self, *args):
        p = self.call(*args)
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout)

    def test_isolated_default_and_cli_args(self):
        result = self.options("run", "omp", "--version")
        self.assertEqual(result[-2:], ["omp", "--version"])
        self.assertEqual(result[result.index("--network") + 1], "none")
        self.assertIn("--read-only", result)
        self.assertIn("--cap-drop=ALL", result)
        self.assertIn("--security-opt=no-new-privileges", result)
        self.assertNotIn("--mount", result)
        self.assertNotIn("--privileged", result)
        self.assertIn("HTTP_PROXY=", result)
        self.assertIn("--user", result)
        self.assertEqual(result[result.index("--user") + 1], f"{os.getuid()}:{os.getgid()}")

    def test_mounts_and_network_off(self):
        self.config.write_text('network="off"\nworkdir="project"\n'
                               '[[mounts]]\nname="project"\npath="project with spaces"\nmode="rw"\n'
                               '[[mounts]]\nname="reference"\npath="reference"\nmode="ro"\n')
        result = self.options("run", "agy", "--", "--version")
        self.assertEqual(result[-2:], ["agy-session", "--version"])
        self.assertIn("none", result)
        self.assertIn("/workspace/project", result)
        self.assertIn(f"type=bind,src={self.project},dst=/workspace/project,"
                      "bind-recursive=disabled", result)
        self.assertIn(f"type=bind,src={self.reference},dst=/workspace/reference,"
                      "bind-recursive=disabled,readonly", result)

    def test_persistent_homes_do_not_cross_tools_or_configs(self):
        self.config.write_text("persist_home=true\n")
        codex = self.options("run", "codex", "login", "--device-auth")
        self.assertEqual(codex[-5:], ["codex", "-c", 'sandbox_mode="danger-full-access"',
                                      "login", "--device-auth"])
        omp = self.options("run", "omp")
        self.config = self.root / "other.toml"
        self.config.write_text("persist_home=true\n")
        other = self.options("run", "omp")
        state = self.root / "state" / "agent-sandbox"
        homes = list(state.glob("*/*"))
        self.assertEqual(len(homes), 3)
        self.assertTrue(all(home.stat().st_mode & 0o777 == 0o700 for home in homes))
        mounts = [r[r.index("--mount") + 1] for r in (codex, omp, other)]
        self.assertEqual(len(set(mounts)), 3)

    def test_unknown_or_unsafe_config_is_rejected(self):
        for config in ('network="host"', 'network="online"', 'persist_home="true"', 'workdir="unknown"',
                       'netwrok="online"',
                       '[[mounts]]\nname="x"\npath="/var/run"\nmode="ro"',
                       '[[mounts]]\nname="x"\npath="/"\nmode="rw"',
                       '[[mounts]]\nname="x"\npath="."\nmode="rw"'):
            with self.subTest(config=config):
                self.config.write_text(config)
                p = self.call("run", "omp")
                self.assertEqual(p.returncode, 2, p.stderr)
                self.assertEqual(p.stdout, "")
                self.assertIn("agentbox:", p.stderr)

    def test_readonly_path_cannot_be_exposed_again_via_symlink(self):
        (self.root / "alias").symlink_to(self.reference)
        self.config.write_text('[[mounts]]\nname="r"\npath="reference"\nmode="ro"\n'
                               '[[mounts]]\nname="w"\npath="alias"\nmode="rw"\n')
        p = self.call("run", "omp")
        self.assertEqual(p.returncode, 2)
        self.assertIn("overlap", p.stderr)

    def test_build_context_excludes_legacy_secrets(self):
        result = self.options("build", "--omp-ref", "v19.4.1")
        self.assertEqual(result[0], "build")
        self.assertIn("OMP_REF=v19.4.1", result)
        self.assertEqual(Path(result[-1]), LAUNCHER.parent.parent / "agentbox")


if __name__ == "__main__":
    unittest.main()
