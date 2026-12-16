"""Docker-only loopback integration test, using a local dummy VLESS server."""
from pathlib import Path
import json
import os
import runpy
import subprocess
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
launcher = runpy.run_path(str(ROOT / "bin/agentbox"))
UUID = "a41e43b7-dc43-4fd8-89e7-e5992d10a101"
IMAGE = "agent-sandbox-vpn:local"
TARGET = "agentbox-allowed.test"
DENIED = "agentbox-denied.test"
WILDCARD = "child.agentbox-wild.test"
WILDCARD_APEX = "agentbox-wild.test"
HTTP_EXTRA = "agentbox-http-extra-test"
SERVER = "agentbox-vless-test"
HTTP = "agentbox-http-test"
EGRESS_NETWORK = "agentbox-vpn_egress"


def docker(*args, **kwargs):
    return subprocess.run(["docker", *args], check=True, **kwargs)


with tempfile.TemporaryDirectory() as temp:
    root = Path(temp)
    secret = root / "vless"
    secret.write_text(f"vless://{UUID}@{SERVER}:18888?type=tcp\n")
    secret.chmod(0o600)
    config = root / "agentbox.toml"
    config.write_text(f'network="vpn"\nallow_domains=["{TARGET}","*.{WILDCARD_APEX}"]\nvless_file="vless"\n')
    server_cfg = root / "server.json"
    server_cfg.write_text(json.dumps({
        "inbounds": [{"type": "vless", "tag": "in", "listen": "0.0.0.0",
                      "listen_port": 18888, "users": [{"uuid": UUID}]}],
        "outbounds": [{"type": "direct", "tag": "direct"}],
        "route": {"final": "direct"},
    }))
    command, env = launcher["vpn_command"](config, "up")
    compose = command[:4]
    try:
        docker(*compose[1:], "create", "--build", "vpn", env=env)
        docker("run", "-d", "--rm", "--name", HTTP, "--network", EGRESS_NETWORK,
               "--network-alias", TARGET, "--network-alias", DENIED,
               "--network-alias", WILDCARD, "--network-alias", WILDCARD_APEX,
               launcher["image"](), "python3", "-m", "http.server", "80")
        docker("run", "-d", "--rm", "--name", HTTP_EXTRA, "--network", EGRESS_NETWORK,
               "--network-alias", "agentbox-extra.test", launcher["image"](),
               "python3", "-m", "http.server", "8081")
        docker("run", "-d", "--rm", "--name", SERVER, "--network", EGRESS_NETWORK,
               "--mount", f"type=bind,src={server_cfg},dst=/server.json,readonly",
               "--entrypoint", "sing-box", IMAGE, "run", "-c", "/server.json")
        docker(*compose[1:], "up", "-d", "--wait", "--wait-timeout", "35", "vpn", env=env)
        cmd = launcher["run_command"](config, "omp", [])[:-1]
        launch = [str(ROOT / "bin/agentbox"), "--config", str(config)]
        subprocess.run([*launch, "run", "omp", "--version"], check=True)
        # A harmless created reservation must block replacement before attach.
        reserved = docker("create", "--label", launcher["VPN_SESSION_LABEL"],
                          "--network", launcher["VPN_NETWORK"], launcher["image"](),
                          "true", capture_output=True, text=True).stdout.strip()
        try:
            blocked = subprocess.run([*launch, "vpn", "up"], capture_output=True, text=True)
            assert blocked.returncode == 2 and "active or starting" in blocked.stderr, blocked.stderr
        finally:
            docker("rm", reserved)
        target_ip = docker("inspect", "-f",
                           "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}",
                           HTTP, capture_output=True, text=True).stdout.strip()

        def run(*argv, check=True):
            return subprocess.run([*cmd, *argv], check=check, capture_output=True, text=True)

        def curl(address):
            return run("curl", "--max-time", "3", "-fsS", address, check=False)

        # Checkout runs on a local Docker network; never uses a real provider or VPN key.
        for _ in range(10):
            allowed = curl(f"http://{TARGET}/")
            if allowed.returncode == 0:
                break
            time.sleep(1)
        assert allowed.returncode == 0, allowed.stderr
        assert curl(f"http://{WILDCARD}/").returncode == 0
        assert curl(f"http://{WILDCARD_APEX}/").returncode != 0
        assert curl(f"http://{DENIED}/").returncode != 0
        logs_cmd, logs_env = launcher["vpn_command"](config, "logs")
        logs = subprocess.run(logs_cmd, env=logs_env, check=True, capture_output=True, text=True)
        assert TARGET in (logs.stdout + logs.stderr)
        assert curl(f"http://{target_ip}/").returncode != 0
        raw = f"import socket; socket.create_connection(('{target_ip}', 80), 2).close()"
        assert run("python3", "-c", raw, check=False).returncode != 0
        direct_from_gateway = subprocess.run(
            [*compose, "exec", "-T", "vpn", "python3", "-c", raw], env=env,
            capture_output=True, text=True)
        assert direct_from_gateway.returncode != 0, "gateway nftables allowed direct egress"
        config.write_text('network="vpn"\nallow_domains=["*"]\nvless_file="vless"\n')
        _, env = launcher["vpn_command"](config, "up")
        docker(*compose[1:], "up", "-d", "--wait", "--wait-timeout", "35", "vpn", env=env)
        cmd = launcher["run_command"](config, "omp", [])[:-1]
        assert curl(f"http://{DENIED}/").returncode == 0
        assert curl("http://agentbox-extra.test:8081/").returncode == 0
        assert run("python3", "-c", raw, check=False).returncode != 0
        docker("stop", "--timeout", "2", SERVER)
        assert curl(f"http://{TARGET}/").returncode != 0
        assert run("python3", "-c", raw, check=False).returncode != 0
        docker(*compose[1:], "stop", "--timeout", "3", "vpn", env=env)
        assert curl(f"http://{TARGET}/").returncode != 0
        assert run("python3", "-c", raw, check=False).returncode != 0
    except Exception:
        docker(*compose[1:], "logs", "--no-color", "vpn", env=env)
        raise
    finally:
        subprocess.run(["docker", "rm", "-f", SERVER, HTTP, HTTP_EXTRA], check=False)
        subprocess.run([*compose, "down"], env=env, check=False)
