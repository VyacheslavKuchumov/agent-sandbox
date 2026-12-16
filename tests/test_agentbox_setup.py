"""Run the actual setup CLI against a recorded launcher and Docker boundary."""
import json
import os
import pty
import runpy
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import tomllib
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
CREDENTIAL = "vless://dummy-test-only"

STUB_LAUNCHER = """#!/usr/bin/env python3
import json, os, runpy, sys
from pathlib import Path
original = runpy.run_path(str(Path(__file__).with_name("agentbox-real")))
for name in ("read_config", "image", "ROOT", "valid_domain", "mount_candidates",
             "validate_mount", "is_below", "GLOB_MAGIC"):
    globals()[name] = original[name]
def verify_vpn_network(domains, secret):
    if not os.getenv("MOCK_GATEWAY"):
        raise ValueError("VPN unavailable")
if __name__ == "__main__":
    with open(os.environ["MOCK_RECORD"], "a") as out:
        print(json.dumps(sys.argv[1:]), file=out)
    args = sys.argv[3:]
    if args == ["doctor", "--check-vpn"] and os.getenv("MOCK_VPN_FAIL"):
        sys.exit(4)
    if args == ["run", "codex", "login", "status"] and not os.getenv("MOCK_AUTHENTICATED"):
        sys.exit(1)
"""

STUB_DOCKER = """#!/usr/bin/env python3
import os, sys
args = sys.argv[1:]
if args[0] == "info":
    if os.getenv("MOCK_ENGINE_DOWN"):
        sys.exit(1)
    print("28.0.4")
elif args[:2] == ["image", "inspect"]:
    sys.exit(0 if os.getenv("MOCK_IMAGE") else 1)
elif args[:2] == ["compose", "version"]:
    print("2.30.0")
else:
    sys.exit(3)
"""


class SetupTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "checkout with spaces"
        bin_dir = self.root / "bin"
        bin_dir.mkdir(parents=True)
        for name in ("agentbox-setup", "agentbox"):
            dest = name if name == "agentbox-setup" else "agentbox-real"
            shutil.copy2(ROOT / "bin" / name, bin_dir / dest)
        shutil.copy2(ROOT / "bin/agentbox-profile", bin_dir)
        for stub, contents in (("agentbox", STUB_LAUNCHER), ("docker", STUB_DOCKER)):
            path = bin_dir / stub
            path.write_text(contents)
            path.chmod(0o755)
        self.log = Path(temp.name) / "record"
        self.config = self.root / "agentbox.toml"
        self.xdg = Path(temp.name) / "xdg"
        self.home = Path(temp.name) / "home"
        self.home.mkdir()
        self.secret = self.xdg / "agent-sandbox/vless.url"
        self.env = os.environ | {
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.xdg),
            "MOCK_RECORD": str(self.log),
        }
        self.env.pop("AGENTBOX_CONFIG", None)

    def cli(self, *args, **env):
        return subprocess.run([self.root / "bin/agentbox-setup", *args],
                              env=self.env | env, text=True, capture_output=True)

    def commands(self, config=None):
        rows = [json.loads(row) for row in self.log.read_text().splitlines()] if self.log.exists() else []
        for row in rows:
            self.assertEqual(row[:2], ["--config", str(config or self.config)])
        return [row[2:] for row in rows]

    def test_prepare_creates_private_config_and_secret_and_builds(self):
        result = self.cli()
        self.assertEqual(result.returncode, 0, result.stderr)
        config = tomllib.loads(self.config.read_text())
        self.assertEqual(config["network"], "vpn")
        self.assertTrue(config["persist_home"])
        self.assertEqual(config["web"], "restricted")
        self.assertEqual(config["vless_file"], str(self.secret))
        self.assertEqual(self.secret.read_bytes(), b"")
        for path in (self.config, self.secret):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(self.commands(), [["build"]])
        self.assertIn(str(self.secret), result.stdout)

    def test_relaxed_quick_setup_uses_the_same_profile_rules(self):
        project = self.home / "project with spaces"
        project.mkdir()
        result = self.cli("--profile", "relaxed", "--project", str(project),
                          "--allow-domain", "example.org", MOCK_IMAGE="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        config = tomllib.loads(self.config.read_text())
        self.assertEqual(config["web"], "restricted")
        self.assertEqual(config["allow_domains"], ["example.org"])
        self.assertEqual(config["workdir"], "project")
        self.assertEqual(config["mounts"], [{"name": "project", "path": str(project), "mode": "rw"}])

    def test_dangerous_preset_does_not_expose_home_root_or_host_credentials(self):
        (self.home / ".ssh").mkdir()
        (self.home / "projects").mkdir()
        result = self.cli("--profile", "dangerous-full-access", MOCK_IMAGE="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        config = tomllib.loads(self.config.read_text())
        self.assertEqual(config["network"], "vpn")
        self.assertEqual(config["web"], "all")
        self.assertEqual(config["mounts"], [{"name": "linux-data", "path": "~/*", "mode": "rw"}])
        launcher = runpy.run_path(str(ROOT / "bin/agentbox"))
        with patch.dict(os.environ, self.env):
            _, _, mounts, _, _, _ = launcher["read_config"](self.config)
        self.assertEqual(mounts, [("linux-data/projects", self.home / "projects", "rw")])

    def test_interactive_default_is_strict(self):
        master, slave = pty.openpty()
        try:
            with subprocess.Popen([self.root / "bin/agentbox-setup"], stdin=slave, stdout=slave,
                                  stderr=slave, env=self.env | {"MOCK_IMAGE": "1"}) as proc:
                os.write(master, b"\n\n")
                self.assertEqual(proc.wait(timeout=10), 0)
            output = os.read(master, 8192).decode()
        finally:
            os.close(slave)
            os.close(master)
        self.assertIn("dangerous-full-access", output)
        config = tomllib.loads(self.config.read_text())
        self.assertEqual(config["web"], "restricted")
        self.assertNotIn("mounts", config)

    def test_invalid_or_existing_profile_request_does_not_modify_files(self):
        invalid = self.cli("--profile", "relaxed", MOCK_IMAGE="1")
        self.assertNotEqual(invalid.returncode, 0)
        self.assertFalse(self.config.exists())
        self.assertFalse(self.secret.exists())
        self.assertEqual(self.cli(MOCK_IMAGE="1").returncode, 0)
        before = self.config.read_bytes()
        denied = self.cli("--profile", "dangerous-full-access", MOCK_IMAGE="1")
        self.assertNotEqual(denied.returncode, 0)
        self.assertIn("config already exists", denied.stderr)
        self.assertEqual(before, self.config.read_bytes())

    def test_existing_config_and_credential_are_not_overwritten(self):
        self.secret.parent.mkdir(parents=True)
        self.secret.write_text(CREDENTIAL)
        self.secret.chmod(0o600)
        config = self.secret.with_name("agentbox.toml")
        before = f'network = "off"\npersist_home = false\nvless_file = {json.dumps(str(self.secret))}\n'
        config.write_text(before)
        result = self.cli(MOCK_IMAGE="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(config.read_text(), before)
        self.assertFalse(self.config.exists())
        self.assertEqual(self.secret.read_text(), CREDENTIAL)
        self.assertNotIn(CREDENTIAL, result.stdout)
        self.assertEqual(self.commands(config), [])

    def test_codex_stops_without_a_secret_or_a_working_vpn(self):
        result = self.cli("codex", MOCK_IMAGE="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("save your VLESS URL", result.stderr)
        self.assertEqual(self.commands(), [])
        self.secret.write_text(CREDENTIAL)
        result = self.cli("codex", MOCK_IMAGE="1", MOCK_VPN_FAIL="1")
        self.assertEqual(result.returncode, 4)
        self.assertEqual(self.commands(), [["vpn", "up"], ["doctor", "--check-vpn"]])
        self.assertNotIn(CREDENTIAL, result.stdout + result.stderr)

    def test_codex_logs_in_then_runs_or_reuses_authentication(self):
        self.assertEqual(self.cli(MOCK_IMAGE="1").returncode, 0)
        self.secret.write_text(CREDENTIAL)
        result = self.cli("codex", MOCK_IMAGE="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.commands(), [
            ["vpn", "up"], ["doctor", "--check-vpn"], ["run", "codex", "login", "status"],
            ["run", "codex", "login", "--device-auth"], ["run", "codex"],
        ])
        self.log.unlink()
        result = self.cli("codex", MOCK_IMAGE="1", MOCK_GATEWAY="1", MOCK_AUTHENTICATED="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.commands(), [
            ["doctor", "--check-vpn"], ["run", "codex", "login", "status"], ["run", "codex"],
        ])

    def test_missing_engine_or_explicit_config_fails_without_writes(self):
        for result in (self.cli(MOCK_ENGINE_DOWN="1"), self.cli("--config", "missing.toml")):
            self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.config.exists())
        self.assertFalse(self.secret.exists())


if __name__ == "__main__":
    unittest.main()
