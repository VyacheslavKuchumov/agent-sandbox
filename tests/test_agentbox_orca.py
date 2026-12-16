"""Test Orca command construction without launching the desktop application."""
import json
import os
import platform
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "bin/agentbox-orca"


class OrcaLauncherTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.env = os.environ | {"PATH": f"{self.root}:/usr/bin:/bin"}
        self.config = self.root / "my config.toml"
        self.config.touch()

    def call(self, *args):
        return subprocess.run([SCRIPT, *args], env=self.env, cwd=self.root,
                              check=False, capture_output=True, text=True)

    def test_uses_regular_orca_terminal_and_keeps_cli_args_in_container(self):
        orca = self.root / ("orca-ide" if platform.system() == "Linux" else "orca")
        orca.write_text("#!/usr/bin/env python3\nimport json,sys\nprint(json.dumps(sys.argv[1:]))\n")
        orca.chmod(0o755)
        injected = "a prompt; echo not a command $(id)"
        response = self.call("--worktree", "path:/Projects/a project", "--config",
                             self.config, "codex", "--", "exec", injected)
        self.assertEqual(response.returncode, 0, response.stderr)
        args = json.loads(response.stdout)
        self.assertEqual(args[:4], ["terminal", "create", "--worktree", "path:/Projects/a project"])
        argv = shlex.split(args[args.index("--command") + 1])
        self.assertEqual(argv, [str(ROOT / "bin/agentbox"), "--config", str(self.config),
                                "run", "codex", "--", "exec", injected])
        self.assertNotIn("launch", args)

    def test_command_preview_and_config_validation(self):
        response = self.call("--print-command", "agy")
        self.assertEqual(response.returncode, 0, response.stderr)
        self.assertEqual(shlex.split(response.stdout), [str(ROOT / "bin/agentbox"), "run", "agy", "--"])
        response = self.call("--print-command", "--config", "nope.toml", "agy")
        self.assertEqual(response.returncode, 2)
        self.assertIn("not a config file", response.stderr)

    def test_no_orca_cli_gives_copyable_regular_terminal_command(self):
        response = self.call("omp")
        if response.returncode != 2 or "not on PATH" not in response.stderr:
            self.skipTest("Orca CLI is installed in system PATH")
        self.assertIn("WSL shell", response.stderr)
        self.assertEqual(shlex.split(response.stderr.splitlines()[-1]),
                         [str(ROOT / "bin/agentbox"), "run", "omp", "--"])


if __name__ == "__main__":
    unittest.main()
