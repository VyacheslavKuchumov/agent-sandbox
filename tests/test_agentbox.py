"""Launcher tests do not require a Docker daemon."""
import json
from pathlib import Path
import os
import pty
import runpy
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
        fake.write_text("#!/usr/bin/env python3\nimport json,os,sys\na=sys.argv[1:]\nif os.environ.get('TEST_HERDR_RECORD'):\n with open(os.environ['TEST_HERDR_RECORD'], 'w') as f: json.dump([os.environ.get('HERDR_AGENT'), a], f)\nif a[:2] == ['network','inspect']:\n print(os.environ.get('TEST_NETWORK','[]'))\nelif a[:3] == ['inspect','--type','container']:\n print(os.environ.get('TEST_GATEWAY','[]'))\nelse:\n print(json.dumps(a))\n")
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
                                     "DISABLE_DASHBOARD": "1",
                                     "AGENTBOX_PROXY_ONLY": "1",
                                     "AGENT_INBOUNDS": "agentbox=10.89.253.2",
                                     "WEB_ONLY_PORTS": "agentbox",
                                     "AGENTBOX_DOMAIN_ALLOW": "api.openai.com,example.test"}):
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
        self.assertIn({"domain": ["api.openai.com", "example.test"], "invert": True},
                      rules[0]["rules"])
        self.assertIn({"port": [80, 443], "invert": True}, rules[1]["rules"])

    def test_herdr_hint_exists_only_on_host_terminal_process(self):
        record = self.root / "herdr.json"
        env = self.env | {"TEST_HERDR_RECORD": str(record)}
        env.pop("HERDR_AGENT", None)
        master, slave = pty.openpty()
        try:
            subprocess.run([str(LAUNCHER), "--config", str(self.config),
                            "run", "antigravity", "--version"], env=env,
                           stdin=slave, stdout=slave, stderr=subprocess.PIPE,
                           check=True, timeout=5)
        finally:
            os.close(slave)
            os.close(master)
        agent, args = json.loads(record.read_text())
        self.assertEqual(agent, "agy")
        self.assertIn("--tty", args)
        self.assertFalse(any(arg.startswith("HERDR_AGENT") for arg in args))

    def test_build_context_excludes_legacy_secrets(self):
        result = self.options("build", "--omp-ref", "v19.4.1")
        self.assertEqual(result[0], "build")
        self.assertIn("OMP_REF=v19.4.1", result)
        self.assertEqual(Path(result[-1]), LAUNCHER.parent.parent / "agentbox")


if __name__ == "__main__":
    unittest.main()
