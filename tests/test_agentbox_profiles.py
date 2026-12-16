"""Regression tests for the profile writer (no Docker required)."""
import argparse
import os
from pathlib import Path
import runpy
import stat
import subprocess
import tempfile
import tomllib
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "bin/agentbox-profile"


class ProfileTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.config = self.root / "settings/agentbox.toml"
        self.config.parent.mkdir()
        self.project = self.home / "Project with spaces"
        self.project.mkdir()
        self.env = os.environ | {"HOME": str(self.home),
                                 "XDG_STATE_HOME": str(self.root / "state"),
                                 "XDG_CONFIG_HOME": str(self.root / "xdg")}
        for key in ("AGENTBOX_CONFIG", "WSL_DISTRO_NAME", "WSL_INTEROP"):
            self.env.pop(key, None)

    def invoke(self, *args, explicit=True, env=None):
        config = ["--config", self.config] if explicit else []
        return subprocess.run([SCRIPT, *config, *args], env=env or self.env,
                              capture_output=True, text=True, check=False)

    def current(self):
        return tomllib.loads(self.config.read_text())

    def ok(self, *args, **kwargs):
        result = self.invoke(*args, **kwargs)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def backups(self):
        return list(self.config.parent.glob(".agentbox.toml.backup-*"))

    def test_strict_uses_only_providers_and_no_mounts_by_default(self):
        self.ok("strict")
        data = self.current()
        self.assertEqual(data["network"], "vpn")
        self.assertEqual(data["web"], "restricted")
        self.assertEqual(data["allow_domains"], [])
        self.assertNotIn("mounts", data)
        self.assertTrue(data["task_logs"])
        self.assertTrue(data["persist_skills"])
        self.assertTrue(data["persist_home"])
        self.assertEqual(stat.S_IMODE(self.config.stat().st_mode), 0o600)
        self.assertEqual(self.backups(), [])

    def test_profile_preserves_explicit_ephemeral_home(self):
        self.config.write_text("persist_home = false\n")
        self.ok("strict")
        self.assertFalse(self.current()["persist_home"])

    def test_private_backup_and_existing_auth_settings(self):
        old = b'# Original settings\npersist_home = true\nvless_file = "my.vless"\ntask_logs = false\npersist_skills = false\n'
        self.config.write_bytes(old)
        self.config.chmod(0o644)
        self.ok("strict", "--project", self.project)
        data = self.current()
        self.assertTrue(data["persist_home"])
        self.assertFalse(data["task_logs"])
        self.assertFalse(data["persist_skills"])
        self.assertEqual(data["vless_file"], "my.vless")
        self.assertEqual(data["workdir"], "project")
        self.assertEqual(data["mounts"][0]["mode"], "ro")
        backup, = self.backups()
        self.assertEqual(backup.read_bytes(), old)
        self.assertEqual(stat.S_IMODE(backup.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.config.stat().st_mode), 0o600)
        self.assertEqual(list(self.config.parent.glob(".agentbox.toml.new-*")), [])

    def test_relaxed_requires_project_and_uses_valid_extra_domains(self):
        self.assertNotEqual(self.invoke("relaxed").returncode, 0)
        self.ok("relaxed", "--project", self.project,
                "--allow-domain", "*.github.com", "--allow-domain", "example.org")
        data = self.current()
        self.assertEqual(data["web"], "restricted")
        self.assertEqual(data["allow_domains"], ["*.github.com", "example.org"])
        self.assertEqual(data["mounts"], [{"name": "project", "path": str(self.project),
                                         "mode": "rw"}])

    def test_invalid_requests_preserve_current_config(self):
        old = 'persist_home = true\n'
        self.config.write_text(old)
        for args in (("bad-preset",), ("relaxed", "--project", self.project, "--allow-domain", "*"),
                     ("relaxed", "--project", "/"),
                     ("strict", "--project", "/dev"),
                     ("strict", "--allow-domain", "example.org"),
                     ("dangerous-full-access", "--windows-home", self.home)):
            with self.subTest(args=args):
                self.assertNotEqual(self.invoke(*args).returncode, 0)
                self.assertEqual(self.config.read_text(), old)
                self.assertEqual(self.backups(), [])

    def test_dangerous_still_uses_vpn_and_ordinary_data_glob(self):
        self.ok("dangerous-full-access")
        data = self.current()
        self.assertEqual(data["network"], "vpn")
        self.assertEqual(data["web"], "all")
        self.assertEqual(data["mounts"], [{"name": "linux-data", "path": "~/*", "mode": "rw"}])

    def test_wsl_broad_mount_layout(self):
        function = runpy.run_path(str(SCRIPT))["profiles"]
        options = argparse.Namespace(profile="dangerous-full-access", allow_domain=[],
                                     project=None, windows_home=Path("/mnt/c/Users/Example"))
        with patch.dict(os.environ, {"WSL_DISTRO_NAME": "test"}), \
                patch.object(Path, "is_dir", return_value=True), \
                patch.object(Path, "resolve", autospec=True, side_effect=lambda path, **_: path), \
                patch.dict(function.__globals__, {"ordinary_matches": lambda *args: True}):
            mounts, _ = function(options, self.config, None)
        self.assertIn(("windows-data", "/mnt/[a-z]/*", "rw"), mounts)
        self.assertIn(("windows-home", "/mnt/c/Users/Example/*", "rw"), mounts)

    def test_env_override_and_xdg_default(self):
        default = Path(self.env["XDG_CONFIG_HOME"]) / "agent-sandbox/agentbox.toml"
        self.ok("strict", explicit=False)
        self.assertTrue(default.is_file())
        self.ok("strict", explicit=False, env=self.env | {"AGENTBOX_CONFIG": str(self.config)})
        self.assertTrue(self.config.is_file())

    def test_rejects_config_symlink_and_project_containing_secret(self):
        target = self.root / "original.toml"
        target.write_text("persist_home = true\n")
        self.config.symlink_to(target)
        self.assertNotEqual(self.invoke("strict").returncode, 0)
        self.assertEqual(target.read_text(), "persist_home = true\n")
        self.config.unlink()
        self.config.write_text(f'vless_file = "{self.project}/vless.url"\n')
        result = self.invoke("relaxed", "--project", self.project)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("VLESS secret", result.stderr)


if __name__ == "__main__":
    unittest.main()
