"""Tests for updater commands; no installs, network or Docker daemon required."""

import contextlib
import io
import json
from pathlib import Path
import runpy
import subprocess
import unittest
from unittest.mock import patch

UPDATE = runpy.run_path(str(Path(__file__).resolve().parents[1] / "bin/agentbox-update"))
GLOBALS = UPDATE["main"].__globals__


class UpdateTests(unittest.TestCase):
    def call(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as out, \
                contextlib.redirect_stderr(io.StringIO()) as err:
            code = UPDATE["main"](list(args))
        return code, out.getvalue(), err.getvalue()

    def test_latest_from_official_registry(self):
        payload = json.dumps({"name": "@openai/codex", "version": "99.2.1"}).encode()
        with patch("urllib.request.urlopen", return_value=io.BytesIO(payload)) as fetch:
            self.assertEqual(UPDATE["latest_codex"](), "99.2.1")
        self.assertEqual(fetch.call_args.args[0].full_url,
                         "https://registry.npmjs.org/@openai%2fcodex/latest")
        self.assertEqual(fetch.call_args.kwargs["timeout"], 15)

    def test_rejects_nonstable_wrong_package_and_invalid_metadata(self):
        for payload in ({"name": "@openai/codex", "version": "1.2.3-beta.1"},
                        {"name": "@other/codex", "version": "1.2.3"},
                        {"name": "@openai/codex", "version": "../1.2.3"}, []):
            with self.subTest(payload=payload):
                body = io.BytesIO(json.dumps(payload).encode())
                with patch("urllib.request.urlopen", return_value=body):
                    with self.assertRaises(ValueError):
                        UPDATE["latest_codex"]()

    def test_rebuild_uses_staging_and_keeps_running_containers(self):
        result = subprocess.CompletedProcess([], 0)
        with patch("os.getuid", return_value=1001), patch("os.getgid", return_value=123), \
                patch("subprocess.run", return_value=result) as docker, \
                contextlib.redirect_stdout(io.StringIO()) as out:
            UPDATE["refresh_image"]("1.2.3")
        build, retag, cleanup = [call.args[0] for call in docker.call_args_list]
        self.assertEqual(build[:4], ["docker", "build", "--pull", "--no-cache"])
        self.assertIn("CODEX_VERSION=1.2.3", build)
        self.assertIn("AGENT_UID=1001", build)
        self.assertIn("AGENT_GID=123", build)
        target = "agent-sandbox-cli:1001-123"
        stage = build[build.index("--tag") + 1]
        self.assertNotEqual(stage, target)
        self.assertEqual(retag, ["docker", "image", "tag", stage, target])
        self.assertEqual(cleanup, ["docker", "image", "rm", stage])
        self.assertIn("running containers", out.getvalue())

    def test_failed_build_never_retags(self):
        error = subprocess.CalledProcessError(1, ["docker", "build"])
        with patch("platform.system", return_value="Linux"), patch("os.getuid", return_value=1001), \
                patch("subprocess.run", side_effect=error) as docker:
            code, out, err = self.call("--codex-version", "1.2.3")
        self.assertEqual(code, 1)
        self.assertEqual(docker.call_count, 1)
        self.assertNotIn("Updated", out)
        self.assertIn("previous image tag is unchanged", err)

    def test_stable_override_skips_registry_and_rejects_bad_version(self):
        with patch("platform.system", return_value="Linux"), patch("os.getuid", return_value=1001), \
                patch.dict(GLOBALS, {"latest_codex": lambda: self.fail("unexpected registry lookup"),
                                     "refresh_image": lambda ver: self.assertEqual(ver, "1.2.3")}):
            self.assertEqual(self.call("--codex-version", "1.2.3")[0], 0)
            code, _, err = self.call("--codex-version", "latest")
            self.assertEqual(code, 1)
            self.assertIn("stable X.Y.Z", err)

    def test_optional_vpn_rebuild_never_restarts_running_gateway(self):
        with patch("platform.system", return_value="Linux"), patch("os.getuid", return_value=1001), \
                patch.dict(GLOBALS, {"refresh_image": lambda _: None}), \
                patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0)) as docker:
            code, out, err = self.call("--codex-version", "1.2.3", "--vpn")
        self.assertEqual(code, 0, err)
        docker.assert_called_once()
        cmd = docker.call_args.args[0]
        self.assertEqual(cmd[:4], ["docker", "build", "--pull", "--no-cache"])
        self.assertIn("agent-sandbox-vpn:local", cmd)
        self.assertIn("The running VPN is unchanged", out)
        self.assertNotIn("up", cmd)

    def test_orca_routes_match_official_installations(self):
        guidance = UPDATE["orca_route"]
        self.assertIn("On the Windows desktop", guidance("Linux", True))
        self.assertIn("does not run a Windows installer from WSL", guidance("Linux", True))
        self.assertIn("Help → Check for Updates", guidance("Windows", False))
        self.assertIn("AppImage updates in Orca", guidance("Linux", False))
        self.assertIn("quit Orca", guidance("Linux", False))
        self.assertIn("orca-ide", guidance("Linux", False))
        self.assertIn("brew upgrade --cask orca", guidance("Darwin", False))

    def test_orca_is_explicit_and_never_calls_an_installer(self):
        with patch("platform.system", return_value="Linux"), patch("os.getuid", return_value=1001), \
                patch.dict(GLOBALS, {"is_wsl": lambda: True,
                                     "refresh_image": lambda version: None}), \
                patch("subprocess.run", side_effect=AssertionError("unexpected installer")):
            code, out, _ = self.call("--orca-only")
            self.assertEqual(code, 0)
            self.assertIn("On the Windows desktop", out)
            self.assertIn("No Orca installation", out)
            code, out, _ = self.call("--codex-version", "1.2.3", "--orca")
            self.assertEqual(code, 0)
            self.assertIn("On the Windows desktop", out)
            code, out, _ = self.call("--codex-version", "1.2.3")
            self.assertEqual(code, 0)
            self.assertNotIn("Orca", out)


if __name__ == "__main__":
    unittest.main()
