"""Launcher tests do not require a Docker daemon."""
import contextlib
import io
import json
from pathlib import Path
import os
import pty
import runpy
import re
from unittest.mock import patch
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
        fake.write_text("#!/usr/bin/env python3\nimport fcntl,json,os,sys\na=sys.argv[1:]\nif os.environ.get('TEST_TERMINAL_RECORD'):\n with open(os.environ['TEST_TERMINAL_RECORD'], 'w') as f: json.dump([a, os.environ.get('HERDR_AGENT')], f)\nif a[:2] == ['network','inspect']:\n print(os.environ.get('TEST_NETWORK','[]'))\nelif a[:3] == ['inspect','--type','container']:\n print(os.environ.get('TEST_GATEWAY','[]'))\nelif a[:1] == ['create']:\n with open(f'/tmp/agentbox-vpn-lifecycle-{os.getuid()}.lock', 'rb') as lock:\n  try:\n   fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)\n  except BlockingIOError:\n   pass\n  else:\n   raise RuntimeError('VPN container created without the lifecycle lock')\n with open(os.environ['TEST_VPN_CREATE_RECORD'], 'w') as f: json.dump(a, f)\n print('a'*64)\nelif a[:1] == ['start']:\n with open(f'/tmp/agentbox-vpn-lifecycle-{os.getuid()}.lock', 'rb') as lock:\n  fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)\n with open(os.environ['TEST_VPN_CREATE_RECORD']) as f: print(f.read())\nelif a[:1] == ['ps']:\n if os.environ.get('TEST_DOCKER_PS_FAIL'):\n  sys.exit(1)\n print(os.environ.get('TEST_VPN_RESERVED' if '--all' in a else 'TEST_VPN_PEERS', ''), end='')\nelse:\n print(json.dumps(a))\n")
        fake.chmod(0o755)
        self.env = os.environ | {"PATH": f"{self.root}:{os.environ['PATH']}",
                                 "XDG_STATE_HOME": str(self.root / "state"),
                                 "TEST_VPN_CREATE_RECORD": str(self.root / "vpn-create.json")}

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
        self.assertFalse(any("dst=/workspace/" in a for a in result))
        self.assertNotIn("--privileged", result)
        self.assertIn("HTTP_PROXY=", result)
        self.assertIn("--user", result)
        self.assertEqual(result[result.index("--user") + 1], f"{os.getuid()}:{os.getgid()}")

    def test_mounts_and_vpn_mode(self):
        launcher = runpy.run_path(str(LAUNCHER))
        self.env["TEST_NETWORK"] = json.dumps([{
            "Driver": "bridge", "Internal": True, "EnableIPv6": False,
            "Labels": {"io.agentbox.vpn": "1"},
            "Options": {launcher["VPN_DRIVER_OPT"]: "isolated"},
            "IPAM": {"Config": [{"Subnet": launcher["VPN_SUBNET"]}]},
            "Containers": {"test-id": {"IPv4Address": "10.89.253.2/24"}},
        }])
        domains = tuple(sorted(set(launcher["PROVIDER_DOMAINS"]) | {"example.test"}))
        self.env["TEST_GATEWAY"] = json.dumps([{
            "Config": {"Labels": {"com.docker.compose.project": "agentbox-vpn",
                                  "com.docker.compose.service": "vpn",
                                  "io.agentbox.policy": launcher["policy_digest"](domains, LAUNCHER.parent.parent / "secrets/vless.url")}},
            "State": {"Running": True},
        }])
        self.config.write_text('network="vpn"\nworkdir="project"\nallow_domains=["example.test"]\n'
                               '[[mounts]]\nname="project"\npath="project with spaces"\nmode="rw"\n'
                               '[[mounts]]\nname="reference"\npath="reference"\nmode="ro"\n')
        result = self.options("run", "agy", "--", "--version")
        self.assertEqual(result[-2:], ["agy-session", "--version"])
        self.assertEqual(result[:3], ["create", "--label", "io.agentbox.vpn-session=1"])
        self.assertIn("agentbox-vpn-agents", result)
        self.assertIn("HTTPS_PROXY=http://10.89.253.2:7890", result)
        self.assertNotIn("bridge", result)
        self.assertIn("--dns", result)
        # Once the TOML changes, the old gateway policy cannot silently apply.
        self.config.write_text(self.config.read_text().replace("example.test", "other.test"))
        self.assertIn("different web policy", self.call("run", "agy").stderr)
        self.assertIn("/workspace/project", result)
        self.assertIn(f"type=bind,src={self.project},dst=/workspace/project,"
                      "bind-recursive=disabled", result)
        self.assertIn(f"type=bind,src={self.reference},dst=/workspace/reference,"
                      "bind-recursive=disabled,readonly", result)

    def test_gateway_reconfiguration_refuses_active_or_starting_sessions(self):
        secret = self.root / "vless"
        secret.touch(mode=0o600)
        self.config.write_text('network="vpn"\nvless_file="vless"\n')
        self.env["TEST_VPN_PEERS"] = "gateway agentbox-vpn vpn\n"
        self.assertIn("--force-recreate", self.options("vpn", "up"))
        self.env["TEST_VPN_RESERVED"] = "starting-container\n"
        for action in ("up", "down"):
            result = self.call("vpn", action)
            self.assertEqual(result.returncode, 2)
            self.assertIn("active or starting", result.stderr)
        self.assertEqual(self.options("vpn", "stop")[-2:], ["stop", "vpn"])
        del self.env["TEST_VPN_RESERVED"]
        self.env["TEST_VPN_PEERS"] += "legacy-container  \n"
        result = self.call("vpn", "up")
        self.assertEqual(result.returncode, 2)
        self.assertIn("active or starting", result.stderr)
        self.env["TEST_DOCKER_PS_FAIL"] = "1"
        result = self.call("vpn", "down")
        self.assertEqual(result.returncode, 2)
        self.assertIn("could not check VPN sessions", result.stderr)

    def test_home_defaults_to_persistent_but_false_uses_tmpfs(self):
        for config in ("", None):
            with self.subTest(config_exists=config is not None):
                if config is None:
                    default = subprocess.run(
                        [str(LAUNCHER), "run", "codex", "login", "status"],
                        env=self.env | {"XDG_CONFIG_HOME": str(self.root / "xdg-config")},
                        capture_output=True, text=True, check=True,
                    )
                    result = json.loads(default.stdout)
                else:
                    self.config.write_text(config)
                    result = self.options("run", "codex", "login", "status")
                self.assertTrue(any("dst=/home/agent," in arg for arg in result))
                self.assertFalse(any(arg.startswith("/home/agent:") for arg in result))
        self.config.write_text("persist_home = false\n")
        result = self.options("run", "codex", "login", "status")
        self.assertFalse(any("dst=/home/agent," in arg for arg in result))
        self.assertTrue(any(arg.startswith("/home/agent:") for arg in result))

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
        homes = [p for p in state.glob("*/*") if p.name != "skills"]
        self.assertEqual(len(homes), 3)
        self.assertTrue(all(home.stat().st_mode & 0o777 == 0o700 for home in homes))
        mounts = [r[r.index("--mount") + 1] for r in (codex, omp, other)]
        self.assertEqual(len(set(mounts)), 3)

    def test_unknown_or_unsafe_config_is_rejected(self):
        for config in ('network="host"', 'network="online"', 'allow_domains=["https://example.test"]', 'persist_home="true"', 'workdir="unknown"',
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

    def test_control_checkout_is_not_writable_even_without_task_logs(self):
        control = LAUNCHER.parent.parent
        for path in (control, control.parent, LAUNCHER.parent):
            with self.subTest(path=path):
                self.config.write_text("task_logs=false\n[[mounts]]\nname=\"p\"\n"
                                       f"path={json.dumps(str(path))}\nmode=\"rw\"\n")
                result = self.call("run", "omp", "--version")
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("Agentbox control checkout", result.stderr)
                self.assertEqual(result.stdout, "")

    def test_control_checkout_readonly_and_separate_project_writable(self):
        self.config.write_text("task_logs=false\n[[mounts]]\nname=\"source\"\n"
                               f"path={json.dumps(str(LAUNCHER.parent))}\nmode=\"ro\"\n"
                               "[[mounts]]\nname=\"project\"\n"
                               "path=\"project with spaces\"\nmode=\"rw\"\n")
        result = self.options("run", "omp", "--version")
        self.assertIn(f"type=bind,src={LAUNCHER.parent},dst=/workspace/source,"
                      "bind-recursive=disabled,readonly", result)
        self.assertIn(f"type=bind,src={self.project},dst=/workspace/project,"
                      "bind-recursive=disabled", result)

    def test_control_checkout_aliases_are_checked(self):
        alias = self.root / "agentbox-src"
        alias.symlink_to(LAUNCHER.parent)
        self.config.write_text('[[mounts]]\nname="alias"\npath="agentbox-src"\nmode="rw"\n')
        p = self.call("run", "omp", "--version")
        self.assertEqual(p.returncode, 2, p.stderr)
        self.assertIn("Agentbox control checkout", p.stderr)

    def test_control_checkout_on_windows_drive_checks_path_without_case(self):
        validate = runpy.run_path(str(LAUNCHER))["validate_mount"]
        with patch.dict(validate.__globals__, ROOT=Path("/mnt/c/Users/Alice/Agentbox")):
            for path in ("/mnt/C/users/alice/agentbox", "/mnt/c/USERS/ALICE",
                         "/mnt/c/Users/Alice/AgentBox/BIN"):
                with self.subTest(path=path), self.assertRaisesRegex(ValueError, "control checkout"):
                    validate(Path(path), self.config, writable=True)

    def test_readonly_path_cannot_be_exposed_again_via_symlink(self):
        (self.root / "alias").symlink_to(self.reference)
        self.config.write_text('[[mounts]]\nname="r"\npath="reference"\nmode="ro"\n'
                               '[[mounts]]\nname="w"\npath="alias"\nmode="rw"\n')
        p = self.call("run", "omp")
        self.assertEqual(p.returncode, 2)
        self.assertIn("overlap", p.stderr)

    def test_vpn_fails_closed_if_network_missing(self):
        self.config.write_text('network="vpn"\n')
        p = self.call("run", "codex")
        self.assertEqual(p.returncode, 2)
        self.assertEqual(p.stdout, "")
        self.assertIn("refusing to run", p.stderr)

    def test_vpn_secret_cannot_be_mounted_or_world_readable(self):
        secret = self.reference / "vless.url"
        secret.touch(mode=0o644)
        self.config.write_text('network="vpn"\nvless_file="reference/vless.url"\n')
        self.assertIn("private file", self.call("vpn", "up").stderr)
        secret.chmod(0o600)
        self.assertIn("--wait", self.options("vpn", "up"))
        self.config.write_text(self.config.read_text() +
                               '[[mounts]]\nname="r"\npath="reference"\nmode="ro"\n')
        self.assertIn("secret must not be visible", self.call("run", "omp").stderr)

    def test_vpn_generator_has_no_direct_or_dns_fallback(self):
        src = LAUNCHER.parent.parent / "vpn/gen-config.py"
        with patch.dict(os.environ, {"RUN_DIR": str(self.root / "run"),
                                     "AGENTBOX_PROXY_IP": "10.89.253.2",
                                     "WEB_ONLY_PORTS": "agentbox",
                                     "AGENTBOX_DOMAIN_ALLOW": "api.openai.com,example.test,*.wild.test"}):
            build = runpy.run_path(str(src))["main"]
            build.__globals__["read_secret"] = lambda _: (
                "vless://a41e43b7-dc43-4fd8-89e7-e5992d10a101@192.0.2.1:443")
            build()
        config = json.loads((self.root / "run/config.json").read_text())
        self.assertNotIn("experimental", config)
        self.assertEqual(config["dns"]["servers"][0]["detour"], "proxy")
        self.assertEqual([o["type"] for o in config["outbounds"]], ["vless"])
        self.assertEqual(config["route"]["final"], "proxy")
        self.assertNotIn("sniff", {r["action"] for r in config["route"]["rules"]})
        rules = [r for r in config["route"]["rules"] if r.get("type") == "logical"]
        match = rules[0]["rules"][1]
        self.assertEqual(match["domain"], ["api.openai.com", "example.test"])
        self.assertTrue(match["invert"])
        wildcard = match["domain_regex"][0]
        self.assertIsNotNone(re.fullmatch(wildcard, "a.b.wild.test"))
        self.assertIsNone(re.fullmatch(wildcard, "wild.test"))
        self.assertIsNone(re.fullmatch(wildcard, "a.badwild.test"))
        self.assertIn({"port": [80, 443], "invert": True}, rules[1]["rules"])

    def test_herdr_hint_is_opt_in_and_never_sent_into_container(self):
        record = self.root / "terminal.json"
        env = self.env | {"TEST_TERMINAL_RECORD": str(record)}
        env.pop("HERDR_AGENT", None)
        for flag, expected in (([], None), (["--herdr"], "agy")):
            with self.subTest(flag=flag):
                master, slave = pty.openpty()
                try:
                    subprocess.run([str(LAUNCHER), "--config", str(self.config),
                                    "run", *flag, "antigravity", "--version"], env=env,
                                   stdin=slave, stdout=slave, stderr=subprocess.PIPE,
                                   check=True, timeout=5)
                finally:
                    os.close(slave)
                    os.close(master)
                args, hint = json.loads(record.read_text())
                self.assertIn("--tty", args)
                self.assertEqual(hint, expected)
                self.assertFalse(any("HERDR_AGENT" in arg for arg in args))
                self.assertEqual(args[args.index("--network") + 1], "none")

    def test_glob_mounts_skip_private_dotdirs_symlinks_and_vless(self):
        leaf = self.root / "shared"
        leaf.mkdir()
        (leaf / "notes").mkdir()
        (leaf / ".ssh").mkdir()
        (leaf / "symlink").symlink_to(self.reference)
        private = leaf / "private"
        private.mkdir()
        (private / "vless.url").touch()
        (leaf / "plain.txt").touch()
        self.config.write_text('vless_file="shared/private/vless.url"\nworkdir="data"\n'
                               '[[mounts]]\nname="data"\npath="shared/*"\nmode="ro"\n')
        p = self.call("run", "omp")
        self.assertEqual(p.returncode, 0, p.stderr)
        result = json.loads(p.stdout)
        self.assertIn("/workspace/data", result)
        mounted = [a for a in result if a.startswith("type=bind") and "dst=/workspace/" in a]
        self.assertEqual(len(mounted), 1)
        self.assertIn("dst=/workspace/data/notes", mounted[0])
        self.assertTrue(mounted[0].endswith("readonly"))

    def test_glob_applies_windows_syntax_and_refuses_recursive_pattern(self):
        launcher = runpy.run_path(str(LAUNCHER))
        for letter in ("c", "d"):
            (self.root / "mnt" / letter / "Projects").mkdir(parents=True)
        glob, candidates = launcher["mount_candidates"]("mnt/[a-z]/*", self.config)
        self.assertTrue(glob)
        self.assertEqual([name for name, _ in candidates], ["c/Projects", "d/Projects"])
        with self.assertRaisesRegex(ValueError, r"no \*\*"):
            launcher["mount_candidates"]("mnt/**/Projects", self.config)

    def test_wide_network_is_explicit_and_never_uses_direct_egress(self):
        launcher = runpy.run_path(str(LAUNCHER))
        for setting in ('allow_domains=["*"]', 'web="all"'):
            self.config.write_text('network="vpn"\n' + setting + '\n')
            net, _, _, _, _, domains = launcher["read_config"](self.config)
            self.assertEqual(net, "vpn")
            self.assertEqual(domains, ())
            cmd, env = launcher["vpn_command"](self.config, "logs")
            self.assertEqual(cmd[-4:], ["logs", "--tail", "100", "vpn"])
            self.assertEqual(env["AGENTBOX_WEB_ONLY_PORTS"], "")
        self.config.write_text('network="vpn"\nallow_domains=["*.example.test"]\n')
        _, env = launcher["vpn_command"](self.config, "status")
        self.assertIn("*.example.test", env["AGENTBOX_DOMAIN_ALLOW"].split(","))
        self.assertEqual(env["AGENTBOX_WEB_ONLY_PORTS"], "agentbox")

    def test_build_context_excludes_legacy_secrets(self):
        result = self.options("build", "--omp-ref", "v19.4.1")
        self.assertEqual(result[0], "build")
        self.assertIn("OMP_REF=v19.4.1", result)
        self.assertEqual(Path(result[-1]), LAUNCHER.parent.parent / "agentbox")


    def test_skill_store_by_default_is_shared_read_only_and_per_cli_writable(self):
        result = self.call("skills")
        self.assertEqual(result.returncode, 0, result.stderr)
        base = Path(result.stdout.strip())
        self.assertTrue((base / "shared").is_dir())
        private = {
            "codex": [("codex", ".codex/skills")],
            "agy": [("agy", ".gemini/config/skills")],
            "antigravity": [("agy", ".gemini/config/skills")],
            "omp": [("omp/skills", ".omp/agent/skills"), ("omp/managed", ".omp/agent/managed-skills")],
        }
        for tool, paths in private.items():
            cmd = self.options("run", tool, "--version")
            binds = [value for value in cmd if "dst=/home/agent/" in value]
            expected = [f"type=bind,src={base}/shared,dst=/home/agent/.agents/skills,"
                        "bind-recursive=disabled,readonly"]
            expected.extend(f"type=bind,src={base}/{src},dst=/home/agent/{dst},bind-recursive=disabled"
                            for src, dst in paths)
            self.assertEqual(binds, expected)
            self.assertIn("none", cmd)
        first = base
        self.config = self.root / "other.toml"
        self.config.write_text("persist_skills = true\n")
        self.assertNotEqual(self.call("skills").stdout.strip(), str(first))

    def test_skills_fail_closed_for_symlink_and_existing_home_skills(self):
        self.config.write_text("persist_skills = true\npersist_home = true\n")
        base = Path(self.call("skills").stdout.strip())
        self.options("run", "codex", "--version")
        target = base.parent / "codex/.codex/skills"
        (target / "existing").mkdir()
        self.assertIn("existing skills at", self.call("run", "codex", "--version").stderr)
        shared = base / "shared"
        shared.rmdir()
        shared.symlink_to(self.reference, target_is_directory=True)
        self.assertIn("non-symlink", self.call("run", "omp", "--version").stderr)

    def test_skill_store_can_be_disabled_and_does_not_expose_vless(self):
        self.config.write_text("persist_skills = false\npersist_home = false\n")
        self.assertIn("skill storage is disabled", self.call("skills").stderr)
        self.assertNotIn("--mount", self.options("run", "codex", "--version"))
        self.config.write_text("persist_skills = true\n")
        base = Path(self.call("skills").stdout.strip())
        secret = base / "codex/secret.url"
        secret.touch(mode=0o600)
        self.config.write_text("persist_skills = true\nvless_file = " + json.dumps(str(secret)) + "\n")
        self.assertIn("outside the skill store", self.call("run", "codex", "--version").stderr)


class DoctorTests(unittest.TestCase):
    def setUp(self):
        self.doctor = runpy.run_path(str(LAUNCHER))["doctor"]
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.config = self.root / "agentbox.toml"
        self.secret = self.root / "private-vless"
        self.secret.write_text("test-only-secret")
        self.secret.chmod(0o600)
        self.config.touch()
        self.commands = []

    def fake_docker(self, args, **kwargs):
        self.commands.append(args)
        result = {("info",): "28.1.1", ("compose",): "2.39.1"}.get(tuple(args[1:2]), "")
        return subprocess.CompletedProcess(args, 0, stdout=result, stderr="")

    def run_doctor(self, probe):
        output = io.StringIO()
        with (contextlib.redirect_stdout(output),
              patch("os.getuid", return_value=1000),
              patch("os.getgid", return_value=1000),
              patch("subprocess.run", side_effect=self.fake_docker),
              patch.dict(self.doctor.__globals__, {"verify_vpn_network": lambda *args: None})):
            self.assertEqual(self.doctor(self.config, probe), 0)
        return output.getvalue()

    def test_offline_reports_mounts_without_running_container(self):
        project = self.root / "project"
        project.mkdir()
        self.config.write_text('[[mounts]]\nname="source"\npath="project"\nmode="ro"\n')
        output = self.run_doctor(False)
        self.assertIn("Network: off", output)
        self.assertIn("ro " + repr(str(project)) + " -> /workspace/source", output)
        self.assertEqual([x[1] for x in self.commands], ["info"])

    def test_vpn_default_does_not_send_probe(self):
        self.config.write_text('network="vpn"\nvless_file="private-vless"\n')
        output = self.run_doctor(False)
        self.assertIn("End-to-end HTTPS: not checked", output)
        self.assertNotIn("private-vless", output)
        self.assertEqual([x[1] for x in self.commands], ["info", "compose"])

    def test_opt_in_vpn_probe_uses_proxy_without_host_binds(self):
        self.config.write_text('network="vpn"\nvless_file="private-vless"\n')
        output = self.run_doctor(True)
        command = self.commands[-1]
        self.assertIn("reachable through the VPN proxy", output)
        self.assertEqual(command[:2], ["docker", "run"])
        self.assertEqual(command[command.index("--network") + 1], "agentbox-vpn-agents")
        self.assertIn("--pull=never", command)
        self.assertIn("http://10.89.253.2:7890", command)
        self.assertEqual(command[-1], "https://api.openai.com/")
        self.assertNotIn("--mount", command)
        self.assertNotIn("--volume", command)
        self.assertNotIn("test-only-secret", repr(command))

    def test_opt_in_vpn_probe_refuses_offline_config(self):
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(ValueError, "requires network"):
                self.doctor(self.config, True)


if __name__ == "__main__":
    unittest.main()
