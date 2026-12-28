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

    def test_herdr_update_uses_shared_builder_only_when_installed(self):
        image = "sha256:" + "a" * 64
        tag = "agent-sandbox-herdr:1001-123"
        with patch("os.getuid", return_value=1001), patch("os.getgid", return_value=123), \
                patch("subprocess.run", side_effect=[
                    subprocess.CompletedProcess([], 0, stdout=image),
                    subprocess.CompletedProcess([], 0),
                    subprocess.CompletedProcess([], 0),
                ]) as docker, contextlib.redirect_stdout(io.StringIO()) as out:
            UPDATE["sync_installed_herdr"]("Base CLI image updated")
        self.assertEqual(docker.call_args_list[0].args[0][-1], f"reference={tag}")
        build = docker.call_args_list[2].args[0]
        self.assertEqual(build[:4], ["docker", "build", "--tag", tag])
        self.assertIn("AGENTBOX_BASE=agent-sandbox-cli:1001-123", build)
        self.assertIn("Existing Herdr sessions are unchanged", out.getvalue())

    def test_no_herdr_image_does_not_install_it(self):
        with patch("os.getuid", return_value=1001), patch("os.getgid", return_value=123), \
                patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, stdout="")) as docker:
            UPDATE["sync_installed_herdr"]("Base CLI image updated")
        docker.assert_called_once()
        self.assertIn("reference=agent-sandbox-herdr:1001-123", docker.call_args.args[0])

    def test_versions_labels_base_and_herdr_images(self):
        base, herdr = ["sha256:" + digit * 64 for digit in "ab"]
        result = lambda value: subprocess.CompletedProcess([], 0, stdout=value)
        with patch("platform.system", return_value="Linux"), patch("os.getuid", return_value=1001), \
                patch("os.getgid", return_value=123), patch("subprocess.run", side_effect=[
                    result(base), result("Codex: 1.2.3\n"), result(herdr), result("Codex: 1.2.2\n"), result(""),
                ]) as docker:
            code, out, err = self.call("--versions")
        self.assertEqual(code, 0, err)
        self.assertIn(f"agent-sandbox-cli:1001-123 ({base})\nCodex: 1.2.3", out)
        self.assertIn(f"agent-sandbox-herdr:1001-123 ({herdr})\nCodex: 1.2.2", out)
        self.assertIn("codex --version in an existing Herdr pane", out)
        for call in docker.call_args_list[1::2]:
            self.assertIn("--network=none", call.args[0])

    def test_versions_reports_live_stale_herdr_separately(self):
        base, herdr, old = ["sha256:" + digit * 64 for digit in "abc"]
        cid, foreign, current = [digit * 64 for digit in "def"]
        result = lambda value: subprocess.CompletedProcess([], 0, stdout=value)
        with patch("platform.system", return_value="Linux"), patch("os.getuid", return_value=1001), \
                patch("os.getgid", return_value=123), patch("subprocess.run", side_effect=[
                    result(base), result("Codex: 1.2.3\n"), result(herdr), result("Codex: 1.2.3\n"),
                    result(f"{cid}\n{foreign}\n{current}\n"),
                    result(f"{old} 1001:123"), result("Codex: 1.2.2\n"),
                    result(f"{old} 999:999"), result(f"{herdr} 1001:123"),
                ]) as docker:
            code, out, err = self.call("--versions")
        self.assertEqual(code, 0, err)
        self.assertIn(f"Running Herdr CLI ({old})\nCodex: 1.2.2", out)
        self.assertIn("herdr stop", out)
        self.assertIn("Uses the installed Herdr image", out)
        self.assertNotIn(foreign[:12], out)
        self.assertFalse(any(call.args[0][1] in ("stop", "exec") for call in docker.call_args_list))

    def test_herdr_failure_reports_partial_success(self):
        with patch("platform.system", return_value="Linux"), patch("os.getuid", return_value=1001), \
                patch.dict(GLOBALS, {"refresh_image": lambda _: None, "local_image_id": lambda _: "installed"}), \
                patch("subprocess.run", side_effect=[
                    subprocess.CompletedProcess([], 0), subprocess.CompletedProcess([], 1)
                ]):
            code, _, err = self.call("--codex-version", "1.2.3")
        self.assertEqual(code, 1)
        self.assertIn("Base CLI image updated, but could not refresh Herdr", err)
        self.assertNotIn("active CLI image tag is unchanged", err)

    def test_rollback_warns_but_does_not_rebuild_installed_herdr(self):
        image = "sha256:" + "a" * 64
        with patch("platform.system", return_value="Linux"), patch("os.getuid", return_value=1001), \
                patch.dict(GLOBALS, {"rollback_image": lambda: None}), \
                patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, stdout=image)) as docker:
            code, _, err = self.call("--rollback")
        self.assertEqual(code, 0)
        self.assertIn("Herdr was not rebuilt during offline rollback", err)
        docker.assert_called_once()
        self.assertEqual(docker.call_args.args[0][:3], ["docker", "image", "ls"])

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
        image_id = "sha256:" + "a" * 64
        result = subprocess.CompletedProcess([], 0, stdout=image_id + "\n")
        with patch("os.getuid", return_value=1001), patch("os.getgid", return_value=123), \
                patch("subprocess.run", side_effect=[result, result,
                                                      subprocess.CompletedProcess([], 0, stdout=""),
                                                      result, result, result]) as docker, \
                contextlib.redirect_stdout(io.StringIO()) as out:
            UPDATE["refresh_image"]("1.2.3")
        build, inspect, inspect_old_backup, remember, retag, cleanup = [call.args[0] for call in docker.call_args_list]
        self.assertEqual(build[:4], ["docker", "build", "--pull", "--no-cache"])
        self.assertIn("CODEX_VERSION=1.2.3", build)
        self.assertIn("AGENT_UID=1001", build)
        self.assertIn("AGENT_GID=123", build)
        target = "agent-sandbox-cli:1001-123"
        stage = build[build.index("--tag") + 1]
        self.assertNotEqual(stage, target)
        self.assertEqual(inspect[-1], f"reference={target}")
        self.assertEqual(inspect_old_backup[-1], f"reference={target}-previous")
        self.assertEqual(remember, ["docker", "image", "tag", image_id, f"{target}-previous"])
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
        self.assertIn("active CLI image tag is unchanged", err)

    def test_first_update_keeps_no_previous_tag(self):
        result = subprocess.CompletedProcess([], 0, stdout="")
        with patch("os.getuid", return_value=1001), patch("os.getgid", return_value=123), \
                patch("subprocess.run", return_value=result) as docker, \
                contextlib.redirect_stdout(io.StringIO()):
            UPDATE["refresh_image"]("1.2.3")
        commands = [call.args[0] for call in docker.call_args_list]
        self.assertEqual(len(commands), 4)
        self.assertEqual(commands[2][-1], "agent-sandbox-cli:1001-123")
        self.assertNotIn("-previous", " ".join(sum(commands, [])))

    def test_backup_failure_prevents_promotion(self):
        current = subprocess.CompletedProcess([], 0, stdout=f"sha256:{'a' * 64}\n")
        success = subprocess.CompletedProcess([], 0)
        error = subprocess.CalledProcessError(1, ["docker", "image", "tag"])
        with patch("os.getuid", return_value=1001), patch("os.getgid", return_value=123), \
                patch("subprocess.run", side_effect=[success, current,
                                                     subprocess.CompletedProcess([], 0, stdout=""),
                                                     error, success]) as docker, \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(subprocess.CalledProcessError):
                UPDATE["refresh_image"]("1.2.3")
        commands = [call.args[0] for call in docker.call_args_list]
        self.assertEqual(commands[3][-1], "agent-sandbox-cli:1001-123-previous")
        self.assertEqual(commands[4][:3], ["docker", "image", "rm"])

    def test_failed_promotion_restores_the_earlier_rollback_target(self):
        old_backup = "sha256:" + "a" * 64
        current = "sha256:" + "b" * 64
        success = subprocess.CompletedProcess([], 0)
        error = subprocess.CalledProcessError(1, ["docker", "image", "tag"])
        with patch("os.getuid", return_value=1001), patch("os.getgid", return_value=123), \
                patch("subprocess.run", side_effect=[
                    success, subprocess.CompletedProcess([], 0, stdout=current),
                    subprocess.CompletedProcess([], 0, stdout=old_backup),
                    success, error, success, success,
                ]) as docker, contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(subprocess.CalledProcessError):
                UPDATE["refresh_image"]("1.2.3")
        commands = [call.args[0] for call in docker.call_args_list]
        self.assertEqual(commands[5], ["docker", "image", "tag", old_backup,
                                       "agent-sandbox-cli:1001-123-previous"])
        self.assertEqual(commands[6][:3], ["docker", "image", "rm"])

    def test_rollback_only_retags_existing_image(self):
        previous = "sha256:" + "a" * 64
        current = "sha256:" + "b" * 64
        with patch("platform.system", return_value="Linux"), patch("os.getuid", return_value=1001), \
                patch("os.getgid", return_value=123), \
                patch("subprocess.run", side_effect=[
                    subprocess.CompletedProcess([], 0, stdout=previous),
                    subprocess.CompletedProcess([], 0, stdout=current),
                    subprocess.CompletedProcess([], 0),
                    subprocess.CompletedProcess([], 0, stdout=""),
                ]) as docker:
            code, out, err = self.call("--rollback")
        self.assertEqual(code, 0, err)
        self.assertEqual(docker.call_args_list[2].args[0],
                         ["docker", "image", "tag", previous, "agent-sandbox-cli:1001-123"])
        self.assertIn("Running containers", out)

    def test_rollback_without_previous_does_not_mutate(self):
        with patch("platform.system", return_value="Linux"), patch("os.getuid", return_value=1001), \
                patch("subprocess.run",
                      return_value=subprocess.CompletedProcess([], 0, stdout="")) as docker:
            code, _, err = self.call("--rollback")
        self.assertEqual(code, 1)
        self.assertIn("no previous", err)
        docker.assert_called_once()

    def test_versions_reads_manifest_offline_without_mounts(self):
        image = "sha256:" + "a" * 64
        manifest = "Codex: 1.2.3\nOMP: 4.5.6\nAntigravity CLI: 7.8.9\n"
        with patch("platform.system", return_value="Linux"), patch("os.getuid", return_value=1001), \
                patch("subprocess.run", side_effect=[
                    subprocess.CompletedProcess([], 0, stdout=image),
                    subprocess.CompletedProcess([], 0, stdout=manifest),
                    subprocess.CompletedProcess([], 0, stdout=""),
                    subprocess.CompletedProcess([], 0, stdout=""),
                ]) as docker:
            code, out, err = self.call("--versions")
        self.assertEqual(code, 0, err)
        self.assertIn(manifest, out)
        cmd = docker.call_args_list[1].args[0]
        self.assertIn("--network=none", cmd)
        self.assertIn("--pull=never", cmd)
        self.assertIn("/bin/cat", cmd)
        self.assertIn(image, cmd)
        self.assertNotIn("--mount", cmd)

    def test_stable_override_skips_registry_and_rejects_bad_version(self):
        with patch("platform.system", return_value="Linux"), patch("os.getuid", return_value=1001), \
                patch.dict(GLOBALS, {"sync_installed_herdr": lambda _: None,
                                     "latest_codex": lambda: self.fail("unexpected registry lookup"),
                                     "refresh_image": lambda ver: self.assertEqual(ver, "1.2.3")}):
            self.assertEqual(self.call("--codex-version", "1.2.3")[0], 0)
            code, _, err = self.call("--codex-version", "latest")
            self.assertEqual(code, 1)
            self.assertIn("stable X.Y.Z", err)

    def test_optional_vpn_rebuild_never_restarts_running_gateway(self):
        with patch("platform.system", return_value="Linux"), patch("os.getuid", return_value=1001), \
                patch.dict(GLOBALS, {"refresh_image": lambda _: None, "sync_installed_herdr": lambda _: None}), \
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
                patch.dict(GLOBALS, {"is_wsl": lambda: True, "sync_installed_herdr": lambda _: None,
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
