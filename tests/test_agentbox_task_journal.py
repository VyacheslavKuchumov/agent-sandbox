"""Task journal mounts and instructions can be tested without Docker."""
import json
import os
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


class TaskJournalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.launcher = runpy.run_path(str(ROOT / "bin/agentbox"))["run_command"]
        self.launcher.__globals__["ROOT"] = self.root
        self.config = self.root / "agentbox.toml"
        self.config.write_text("task_logs = true\n", encoding="utf-8")
        env = patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / ".state")})
        env.start()
        self.addCleanup(env.stop)

    def test_journal_files_and_cli_instructions(self):
        seen = set()
        for tool in ("codex", "omp", "agy"):
            with self.subTest(tool=tool):
                cmd = self.launcher(self.config, tool, ["not-a-real-user-prompt"])
                bind = next(x for x in cmd if "dst=/task-log," in x)
                journal = Path(bind.split("src=", 1)[1].split(",", 1)[0])
                self.assertEqual(journal.parent, self.root / "tasks")
                self.assertNotIn(journal, seen)
                seen.add(journal)
                self.assertEqual(journal.stat().st_mode & 0o777, 0o700)
                path = journal / "status.md"
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                self.assertNotIn("not-a-real-user-prompt", path.read_text())
                self.assertNotIn("--privileged", cmd)
                if tool == "codex":
                    prompt = next(x for x in cmd if x.startswith("developer_instructions="))
                    self.assertIn("/task-log/status.md", json.loads(prompt.split("=", 1)[1]))
                elif tool == "omp":
                    self.assertIn("/task-log/status.md", cmd[cmd.index("--append-system-prompt") + 1])
                else:
                    config_arg = next(x for x in cmd if "agentbox-task-journal.md," in x)
                    self.assertTrue(config_arg.endswith(",readonly"))
                    src = Path(config_arg.split("src=", 1)[1].split(",", 1)[0])
                    self.assertFalse(src.is_relative_to(journal))
                    rule = src.read_text()
                    self.assertIn("trigger: always_on", rule)
                    self.assertIn("/task-log/status.md", rule)
        self.assertEqual((self.root / "tasks").stat().st_mode & 0o777, 0o700)

    def test_opt_out_and_control_commands_dont_create_tasks(self):
        for tool, args in (
            ("codex", ["--help"]),
            ("omp", ["--version"]),
            ("agy", ["--profile", "sample", "login"]),
            ("codex", ["login", "--device-auth"]),
            ("omp", ["auth-broker", "login"]),
        ):
            with self.subTest(tool=tool, args=args):
                cmd = self.launcher(self.config, tool, args)
                self.assertFalse(any("/task-log" in x for x in cmd))
        self.config.write_text("task_logs = false\n", encoding="utf-8")
        self.launcher(self.config, "codex", [])
        self.assertFalse((self.root / "tasks").exists())

    def test_task_root_symlinks_refused(self):
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        (self.root / "tasks").symlink_to(elsewhere)
        with self.assertRaisesRegex(ValueError, "tasks/ must be a local directory"):
            self.launcher(self.config, "codex", [])
        self.assertFalse(any(elsewhere.iterdir()))

    def test_explicit_instructions_not_overridden(self):
        cmd = self.launcher(self.config, "codex", ["-c", 'developer_instructions="private"'])
        self.assertEqual([x for x in cmd if x.startswith("developer_instructions=")],
                         ['developer_instructions="private"'])
        cmd = self.launcher(self.config, "omp", ["--append-system-prompt=private"])
        self.assertNotIn("--append-system-prompt", cmd)
        self.assertIn("--append-system-prompt=private", cmd)

    def test_persistent_agent_instructions_are_preserved(self):
        self.config.write_text("task_logs = true\npersist_home = true\n", encoding="utf-8")
        for tool, rel, original in (
            ("codex", ".codex/config.toml", 'developer_instructions = "custom"\n'),
            ("agy", ".gemini/config/rules/agentbox-task-journal.md", "custom"),
        ):
            with self.subTest(tool=tool):
                control = self.launcher(self.config, tool, ["--help"])
                mount = next(x for x in control if "dst=/home/agent," in x)
                home = Path(mount.split("src=", 1)[1].split(",", 1)[0])
                custom = home / rel
                custom.parent.mkdir(parents=True, exist_ok=True)
                custom.write_text(original, encoding="utf-8")
                cmd = self.launcher(self.config, tool, [])
                self.assertEqual(custom.read_text(encoding="utf-8"), original)
                self.assertTrue(any("dst=/task-log," in x for x in cmd))
                self.assertFalse(any(x.startswith("developer_instructions=") or
                                     "agentbox-task-journal.md," in x for x in cmd))

    def test_existing_tasks_cannot_be_exposed_as_project_mount(self):
        tasks = self.root / "tasks"
        tasks.mkdir()
        self.config.write_text('task_logs = true\n[[mounts]]\n'
                               'name="tasks"\npath="tasks"\nmode="ro"\n', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "cannot expose tasks/"):
            self.launcher(self.config, "codex", [])

    def test_non_boolean_task_logs_rejected(self):
        self.config.write_text('task_logs = "yes"\n', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "task_logs must be true or false"):
            self.launcher(self.config, "codex", [])


if __name__ == "__main__":
    unittest.main()
