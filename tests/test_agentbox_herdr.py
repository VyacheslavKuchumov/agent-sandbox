"""Herdr supervisor tests; Docker commands are recorded, not executed."""
import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
CID = "a" * 64
BASE_ID = "sha256:" + "b" * 64
HERDR_ID = "sha256:" + "c" * 64
REVISION = runpy.run_path(str(ROOT / "bin/agentbox"))["herdr_revision"]()
def inspected(base_layers, herdr_layers, revision):
    return json.dumps([
        {"Id": BASE_ID, "RootFS": {"Layers": base_layers}, "Config": {"Labels": None}},
        {"Id": HERDR_ID, "RootFS": {"Layers": herdr_layers},
         "Config": {"Labels": {"io.agentbox.herdr-revision": revision} if revision else None}},
    ])


MATCHING = inspected(["base"], ["base", "herdr"], REVISION)
OLD_LAYOUT = inspected(["base"], ["base", "herdr"], None)
OLD_BASE = inspected(["new"], ["old", "herdr"], REVISION)


class Terminal(io.StringIO):
    def isatty(self):
        return True


class HerdrTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config = self.root / "agentbox.toml"
        self.config.write_text("persist_home = true\npersist_skills = false\n")
        launch = runpy.run_path(str(ROOT / "bin/agentbox"))
        self.herdr = launch["herdr_session"]
        self.scope = self.herdr.__globals__
        self.live = False
        self.herdr_layers = MATCHING
        self.running_image = HERDR_ID
        self.build_status = 0
        self.build_matches = True
        self.labels = {}
        self.commands = []
        self.lock_held = False
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.dict(self.scope, {
            "vpn_lifecycle_lock": self.lifecycle,
            "state_root": lambda: self.root / "state",
            "verify_vpn_network": lambda *_: None,
        }))
        self.stack.enter_context(patch("subprocess.run", side_effect=self.docker))
        self.stack.enter_context(patch("sys.stdin", Terminal()))
        self.stack.enter_context(patch("sys.stdout", Terminal()))

    @contextlib.contextmanager
    def lifecycle(self):
        self.assertFalse(self.lock_held)
        self.lock_held = True
        try:
            yield
        finally:
            self.lock_held = False

    def docker(self, argv, **_):
        self.assertEqual(argv[0], "docker")
        _, command, *args = argv
        self.commands.append((command, args))
        stdout = ""
        if command == "ps":
            stdout = CID if self.live else ""
        elif command == "image" and args[0] == "inspect" and len(args) == 3:
            stdout = self.herdr_layers
        elif command == "build":
            self.assertFalse(self.lock_held)
            if not self.build_status and self.build_matches:
                self.herdr_layers = MATCHING
            return subprocess.CompletedProcess(argv, self.build_status, "")
        elif command == "inspect":
            if "{{.Image}} {{.Config.User}}" in args:
                stdout = f"{self.running_image} {os.getuid()}:{os.getgid()}"
            else:
                stdout = json.dumps({"Config": {"Labels": self.labels}, "State": {"Running": True}})
        elif command == "create":
            self.assertTrue(self.lock_held)
            self.labels = dict(args[i + 1].split("=", 1) for i in range(len(args))
                               if args[i] == "--label")
            self.running_image = args[-3]
            stdout = CID
        elif command == "start":
            self.assertTrue(self.lock_held)
            self.live = True
        elif command == "stop":
            self.live = False
        elif command == "exec":
            self.assertFalse(self.lock_held)
        return subprocess.CompletedProcess(argv, 0, stdout)

    def test_create_once_and_reattach_to_same_container(self):
        self.assertEqual(self.herdr(self.config, "open"), 0)
        self.assertEqual(self.herdr(self.config, "open"), 0)
        created, = [a for c, a in self.commands if c == "create"]
        self.assertEqual(created[created.index("--network") + 1], "none")
        self.assertIn("--rm", created)
        self.assertIn("--read-only", created)
        self.assertNotIn("--privileged", created)
        self.assertFalse(any("docker.sock" in x for x in created))
        self.assertTrue(any("dst=/home/agent," in x and "/codex," in x for x in created))
        self.assertEqual(created[-3:], [HERDR_ID, "agentbox-herdr-attach", "server"])
        self.assertFalse(any(c == "build" for c, _ in self.commands))
        attaches = [args[-2:] for cmd, args in self.commands if cmd == "exec"]
        self.assertEqual(attaches, [[CID, "agentbox-herdr-attach"]] * 2)

    def test_stale_or_missing_image_builds_once_without_holding_lock(self):
        for initial in (OLD_BASE, OLD_LAYOUT, MATCHING.replace(REVISION, "old"), ""):
            with self.subTest(initial=initial):
                self.live = False
                self.commands.clear()
                self.herdr_layers = initial
                self.assertEqual(self.herdr(self.config, "open"), 0)
                self.herdr_layers = ""  # An existing container still reattaches.
                self.assertEqual(self.herdr(self.config, "open"), 0)
                self.assertEqual(sum(cmd == "build" for cmd, _ in self.commands), 1)
                build, = [args for cmd, args in self.commands if cmd == "build"]
                self.assertIn("io.agentbox.herdr-revision=" + REVISION, build)
                self.assertEqual(sum(cmd == "create" for cmd, _ in self.commands), 1)
                self.assertEqual(sum(cmd == "exec" for cmd, _ in self.commands), 2)

    def test_build_failure_or_unmatched_output_does_not_create(self):
        self.herdr_layers = ""
        self.build_status = 9
        self.assertEqual(self.herdr(self.config, "open"), 9)
        self.build_status = 0
        self.build_matches = False
        with self.assertRaisesRegex(ValueError, "does not match"):
            self.herdr(self.config, "open")
        self.assertFalse(any(cmd == "create" for cmd, _ in self.commands))

    def test_stale_live_container_defaults_to_reattach_without_stop(self):
        self.assertEqual(self.herdr(self.config, "open"), 0)
        self.running_image = "sha256:" + "d" * 64
        with patch("builtins.input", return_value="") as prompt, \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(self.herdr(self.config, "open"), 0)
        prompt.assert_called_once()
        self.assertIn("Close ALL", prompt.call_args.args[0])
        self.assertIn("herdr stop", err.getvalue())
        self.assertFalse(any(cmd == "stop" for cmd, _ in self.commands))
        self.assertEqual(sum(cmd == "create" for cmd, _ in self.commands), 1)

    def test_stale_live_container_restarts_only_after_yes(self):
        self.assertEqual(self.herdr(self.config, "open"), 0)
        self.running_image = "sha256:" + "d" * 64
        def confirm(_):
            self.assertFalse(self.lock_held)
            return "yes"
        with patch("builtins.input", side_effect=confirm) as prompt:
            self.assertEqual(self.herdr(self.config, "open"), 0)
        prompt.assert_called_once()
        self.assertEqual(sum(cmd == "stop" for cmd, _ in self.commands), 1)
        self.assertEqual(sum(cmd == "create" for cmd, _ in self.commands), 2)
        self.assertEqual(self.running_image, HERDR_ID)

    def test_stale_restart_refuses_container_changed_after_prompt(self):
        self.assertEqual(self.herdr(self.config, "open"), 0)
        self.running_image = "sha256:" + "d" * 64
        def confirm(_):
            self.live = False
            return "yes"
        with patch("builtins.input", side_effect=confirm):
            with self.assertRaisesRegex(ValueError, "changed while awaiting confirmation"):
                self.herdr(self.config, "open")
        self.assertFalse(any(cmd == "stop" for cmd, _ in self.commands))

    def test_stale_restart_refuses_config_change_before_stop(self):
        self.assertEqual(self.herdr(self.config, "open"), 0)
        self.running_image = "sha256:" + "d" * 64
        def confirm(_):
            self.config.write_text('network = "off"\npersist_home = false\n')
            return "yes"
        with patch("builtins.input", side_effect=confirm):
            with self.assertRaisesRegex(ValueError, "settings changed"):
                self.herdr(self.config, "open")
        self.assertFalse(any(cmd == "stop" for cmd, _ in self.commands))

    def test_stale_restart_refuses_different_image_before_stop(self):
        self.assertEqual(self.herdr(self.config, "open"), 0)
        self.running_image = "sha256:" + "d" * 64
        def confirm(_):
            self.herdr_layers = MATCHING.replace(HERDR_ID, "sha256:" + "e" * 64)
            return "yes"
        with patch("builtins.input", side_effect=confirm):
            with self.assertRaisesRegex(ValueError, "selected Herdr image changed"):
                self.herdr(self.config, "open")
        self.assertFalse(any(cmd == "stop" for cmd, _ in self.commands))

    def test_policy_change_needs_stop_and_vpn_session_is_reserved(self):
        self.config.write_text('network = "vpn"\n')
        self.assertEqual(self.herdr(self.config, "open"), 0)
        cmd, = [a for c, a in self.commands if c == "create"]
        self.assertIn("io.agentbox.vpn-session=1", cmd)
        self.assertIn("agentbox-vpn-agents", cmd)
        self.config.write_text('network = "off"\n')
        with self.assertRaisesRegex(ValueError, "previous settings"):
            self.herdr(self.config, "open")
        self.assertEqual(self.herdr(self.config, "stop"), 0)
        self.assertFalse(self.live)

    def test_a_container_with_wrong_owner_is_not_attached_or_stopped(self):
        self.live = True
        for action in ("open", "stop"):
            with self.assertRaisesRegex(ValueError, "does not belong"):
                self.herdr(self.config, action)
        self.assertFalse(any(c in ("exec", "stop") for c, _ in self.commands))


if __name__ == "__main__":
    unittest.main()
