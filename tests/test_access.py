import contextlib
import datetime as dt
import io
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

from gregory import __main__ as cli
from gregory import access, config
from gregory.ask import Asker, Usage
from gregory.backends import ClaudeCode
from gregory.bridge import ACCESS, TOOLS, Bridge
from gregory.config import AskConfig, HandoffConfig, SkillsConfig

NOW = dt.datetime(2026, 12, 14, 8, 0, 0, tzinfo=dt.timezone.utc)
SECRETS = ("CLIENT-TOKEN-SECRET", "BACKEND-TOKEN-SECRET", "SKILLS-KEY-SECRET")
# names of folders and skills from the private setup: they must not leak either
PRIVATE = ("published-skills-dir", "handoff-files-dir", "shownotes", "review", "podcast", "MODEL-PROMPT")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.root = root
        self.paths = config.Paths(root / "conf", root / "state")
        self.out = root / "out"
        for d in (self.paths.conf, self.out):
            d.mkdir()
        self.skills = SkillsConfig("git@github.com:o/s.git", root / "published-skills-dir")
        self.handoff = HandoffConfig(root / "handoff-files-dir")

    def put(self, path: Path, text: str) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text + "\n")
        return path

    def set_up_everything(self):
        for client in ("merlin", "anton"):
            self.put(self.paths.conf / f"token-{client}", "CLIENT-TOKEN-SECRET" * 3 + f"-{client}")  # each its own
        self.put(self.paths.conf / "claude/token", "BACKEND-TOKEN-SECRET")
        self.put(self.paths.skills_key, "SKILLS-KEY-SECRET")
        current = self.skills.dir / "current"
        self.put(current / "podcast/access.toml", 'clients = ["merlin"]')
        self.put(current / "podcast/shownotes/SKILL.md", "MODEL-PROMPT")
        self.put(current / "podcast/titles/SKILL.md", "MODEL-PROMPT")
        self.put(current / "dev/access.toml", 'clients = ["anton", "merlin"]')
        self.put(current / "dev/review/SKILL.md", "MODEL-PROMPT")
        self.put(self.handoff.dir / "merlin/notes.md", "MODEL-PROMPT")

    def bridge(self, skills=True, limit=30):
        cfg = AskConfig(backend="claude", daily_limit=limit)
        loaded = {"claude": ClaudeCode("claude", {"type": "claude-code"}, self.paths.conf, home=self.root)}
        asker = Asker(cfg, loaded, Usage(self.paths.state / "usage.json", limit), self.paths.state / "work",
                      skills=self.skills if skills else None, handoff=self.handoff, log=lambda *_: None)
        return Bridge(asker, log=lambda *_: None, skills=self.skills if skills else None)

    def report(self, **kw):
        bridge = self.bridge(**kw)
        return access.report("gregory", "9.9.9", bridge, self.paths.token_files(),
                             access.credentials(self.paths, bridge.asker.backends, skills=bridge.skills is not None),
                             NOW, extra=access.client_extra(bridge.asker))


class ClassTests(Base):
    def test_every_tool_has_a_class(self):
        self.assertEqual(set(ACCESS), {t["name"] for t in TOOLS})
        self.assertLessEqual(set(ACCESS.values()), set(access.CLASSES))

    def test_the_classes_are_the_ones_the_readme_names(self):
        self.assertEqual(ACCESS, {"gregory_ask": "foreign-read", "gregory_list_skills": "own-read", "gregory_check": "own-read",
                                  "gregory_update_check": "own-read", "gregory_update_skills": "internal-write",
                                  "gregory_update_apply": "internal-write"})
        readme = (Path(__file__).resolve().parent.parent / "README.md").read_text()
        table = readme[readme.index("## Who may do what"):readme.index("## Backends")]
        for cls in access.CLASSES:
            row = next(line for line in table.splitlines() if line.startswith(f"| `{cls}`"))
            for tool, tool_class in ACCESS.items():
                with self.subTest(tool=tool, cls=cls):
                    self.assertEqual(f"`{tool}`" in row, tool_class == cls)


class ReportTests(Base):
    def client(self, report, name):
        return next(c for c in report["clients"] if c["name"] == name)

    def test_every_client_gets_every_tool_with_its_class(self):
        self.set_up_everything()
        report = self.report()
        self.assertEqual(set(report), {"schema", "service", "version", "written", "clients", "credentials"})
        self.assertEqual((report["schema"], report["service"], report["version"], report["written"]),
                         (1, "gregory", "9.9.9", "2026-12-14T08:00:00Z"))
        self.assertEqual([c["name"] for c in report["clients"]], ["anton", "merlin"])
        for name in ("anton", "merlin"):
            entry = self.client(report, name)
            self.assertEqual(set(entry), {"name", "token_changed", "tools", "extra"})
            self.assertRegex(entry["token_changed"], r"^\d{4}-\d\d-\d\d$")
            tools = {t["name"]: (t["group"], t["class"]) for t in entry["tools"]}
            self.assertEqual(len(tools), len(TOOLS))
            self.assertEqual(tools["gregory_ask"], ("gregory", "foreign-read"))
            self.assertEqual(tools["gregory_list_skills"], ("gregory", "own-read"))
            self.assertEqual(tools["gregory_update_apply"], ("gregory", "internal-write"))
            self.assertEqual({tuple(sorted(t)) for t in entry["tools"]}, {("class", "group", "name")})

    def test_extra_counts_the_skills_of_each_client_and_names_the_daily_limit(self):
        self.set_up_everything()
        report = self.report(limit=12)
        self.assertEqual(self.client(report, "merlin")["extra"], {"skills": 3, "asks_per_day": 12})
        self.assertEqual(self.client(report, "anton")["extra"], {"skills": 1, "asks_per_day": 12})

    def test_without_skills_extra_holds_only_the_limit_and_no_key_is_reported(self):
        self.set_up_everything()
        report = self.report(skills=False)
        self.assertEqual(self.client(report, "merlin")["extra"], {"asks_per_day": 30})
        self.assertEqual([c["name"] for c in report["credentials"]], ["claude"])

    def test_skills_that_cannot_be_read_count_as_none(self):
        self.put(self.paths.conf / "token-merlin", "CLIENT-TOKEN-SECRET" * 3)   # nothing is published yet
        self.assertEqual(self.report()["clients"][0]["extra"], {"skills": 0, "asks_per_day": 30})

    def test_extra_is_optional_and_left_out_when_it_is_empty(self):
        self.set_up_everything()
        bridge = self.bridge()
        for extra in (None, lambda name: {}, lambda name: None):
            report = access.report("gregory", "9.9.9", bridge, self.paths.token_files(), [], NOW, extra)
            self.assertEqual([set(c) for c in report["clients"]], [{"name", "token_changed", "tools"}] * 2)
        asked = []
        report = access.report("gregory", "9.9.9", bridge, self.paths.token_files(), [], NOW,
                               extra=lambda name: asked.append(name) or {"n": 1, "mode": "x"})
        self.assertEqual(asked, ["anton", "merlin"])
        self.assertEqual(report["clients"][0]["extra"], {"n": 1, "mode": "x"})

    def test_an_extra_that_is_not_small_and_flat_is_refused(self):
        self.set_up_everything()
        for bad in ({f"k{i}": i for i in range(9)}, {"Skills": 1}, {"a b": 1}, {"k" * 31: 1}, {1: 1}, {"k": 1.5}, {"k": -1}, {"k": 10 ** 10},
                    {"k": ""}, {"k": "two words"}, {"k": "/a/path"},
                    {"k": True}, {"k": None}, {"k": ["x"]}, {"k": {"x": 1}}, {"k": "x" * 65}, ["skills"], "skills"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                access.report("gregory", "9.9.9", self.bridge(), self.paths.token_files(), [], NOW, extra=lambda name: bad)

    def test_credentials_are_named_but_never_shown(self):
        self.set_up_everything()
        os.utime(self.paths.conf / "claude/token", (0, dt.datetime(2026, 10, 11, 12, tzinfo=dt.timezone.utc).timestamp()))
        os.utime(self.paths.skills_key, (0, dt.datetime(2026, 9, 1, 23, 59, tzinfo=dt.timezone.utc).timestamp()))
        report = self.report()
        self.assertEqual(report["credentials"], [
            {"name": "claude", "kind": "oauth", "present": True, "changed": "2026-10-11", "scopes": []},
            {"name": "skills", "kind": "deploy-key", "present": True, "changed": "2026-09-01", "scopes": []}])
        text = json.dumps(report)
        for marker in SECRETS + PRIVATE + (str(self.root), "token-merlin", "skills-key", "/"):
            with self.subTest(marker=marker):
                self.assertNotIn(marker, text)

    def test_a_missing_credential_is_reported_as_missing(self):
        self.put(self.paths.conf / "token-merlin", "CLIENT-TOKEN-SECRET" * 3)
        by_name = {c["name"]: c for c in self.report()["credentials"]}
        for name in ("claude", "skills"):
            with self.subTest(name=name):
                self.assertEqual((by_name[name]["present"], by_name[name]["changed"]), (False, None))

    def test_the_credential_of_a_backend_is_the_file_the_backend_reads(self):
        backend = ClaudeCode("claude", {"type": "claude-code"}, self.paths.conf, home=self.root)
        self.assertEqual(access.credentials(self.paths, ["claude"])[0].files, (backend.token_file,))

    def test_the_newest_file_counts_and_one_missing_file_means_missing(self):
        old, new = self.put(self.root / "a", "x"), self.put(self.root / "b", "x")
        os.utime(old, (0, dt.datetime(2026, 1, 2, tzinfo=dt.timezone.utc).timestamp()))
        os.utime(new, (0, dt.datetime(2026, 3, 4, tzinfo=dt.timezone.utc).timestamp()))
        from agent_tool_base import access as shared  # the rule lives in the shared report

        self.assertEqual(shared._changed((old, new)), "2026-03-04")
        self.assertIsNone(shared._changed((old, self.root / "missing")))
        self.assertIsNone(shared._changed(()))


class TokenFileTests(Base):
    def test_clients_are_the_token_files_with_a_valid_name(self):
        self.set_up_everything()
        (self.paths.conf / "token-dir").mkdir()
        self.assertEqual(self.paths.token_files(), {"anton": self.paths.conf / "token-anton",
                                                    "merlin": self.paths.conf / "token-merlin"})
        self.put(self.paths.conf / "token-Bad_Name", "x")
        with self.assertRaises(config.ConfigError):
            self.paths.token_files()


class WriteTests(Base):
    def test_the_file_is_replaced_in_one_step_and_readable_by_everyone(self):
        (self.out / "gregory.json").write_text("old")
        target = access.write({"schema": 1, "service": "gregory", "note": "Grüße"}, self.out, "gregory")
        self.assertEqual(json.loads(target.read_text()), {"schema": 1, "service": "gregory", "note": "Grüße"})
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o644)
        self.assertEqual([p.name for p in self.out.iterdir()], ["gregory.json"])   # no temporary file is left

    def test_a_failure_leaves_no_temporary_file(self):
        with self.assertRaises(TypeError):
            access.write({"bad": object()}, self.out, "gregory")
        self.assertEqual(list(self.out.iterdir()), [])


class ConfigTests(Base):
    def load(self, text):
        self.paths.config.write_text(text)
        return config.load_access(self.paths.config)

    def test_the_section_is_optional_and_checked(self):
        self.assertIsNone(self.load(""))
        self.assertEqual(self.load('[access]\ndir = "/srv/agent-access"'), config.AccessConfig(Path("/srv/agent-access"), "gregory"))
        self.assertEqual(self.load('[access]\ndir = "/x"\nname = "gregory-2"').name, "gregory-2")
        for bad in ('access = 1', '[access]', '[access]\ndir = "relative"', '[access]\ndir = 3', '[access]\ndir = "/x/../y"',
                    '[access]\ndir = "/x"\nname = "../etc"', '[access]\ndir = "/x"\nname = "A"'):
            with self.subTest(bad=bad), self.assertRaises(config.ConfigError):
                self.load(bad)


class PublishTests(Base):
    def publish(self, text, bridge=None):
        self.set_up_everything()
        self.paths.config.write_text(text)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            cli._publish_access(self.paths, bridge or self.bridge())
        return err.getvalue()

    def test_the_report_is_written_when_the_section_is_there(self):
        self.assertEqual(self.publish(f'[access]\ndir = "{self.out}"'), "")
        report = json.loads((self.out / "gregory.json").read_text())
        self.assertEqual((report["service"], [c["name"] for c in report["clients"]]), ("gregory", ["anton", "merlin"]))
        self.assertEqual({c["name"] for c in report["credentials"]}, {"claude", "skills"})
        self.assertEqual(report["clients"][1]["extra"], {"skills": 3, "asks_per_day": 30})
        text = (self.out / "gregory.json").read_text()
        for marker in SECRETS + PRIVATE + (str(self.root),):
            with self.subTest(marker=marker):
                self.assertNotIn(marker, text)

    def test_the_name_of_the_file_can_be_set(self):
        self.assertEqual(self.publish(f'[access]\ndir = "{self.out}"\nname = "gregory-2"'), "")
        self.assertEqual([p.name for p in self.out.iterdir()], ["gregory-2.json"])

    def test_a_bridge_without_an_asker_still_reports_its_tools(self):
        self.assertEqual(self.publish(f'[access]\ndir = "{self.out}"', Bridge(None, log=lambda *_: None)), "")
        report = json.loads((self.out / "gregory.json").read_text())
        self.assertEqual(report["credentials"], [])
        self.assertEqual(set(report["clients"][0]), {"name", "token_changed", "tools"})

    def test_nothing_is_written_without_the_section(self):
        self.assertEqual(self.publish(""), "")
        self.assertEqual(list(self.out.iterdir()), [])

    def test_a_directory_that_cannot_be_written_is_said_and_does_not_stop_the_service(self):
        message = self.publish(f'[access]\ndir = "{self.out}/missing"')
        self.assertEqual(message, "access report not written: FileNotFoundError\n")
        self.assertNotIn(str(self.out), message)

    def test_a_report_that_cannot_be_built_is_said_and_does_not_stop_the_service(self):
        bridge = self.bridge()
        bridge.access = lambda who: 1 / 0
        self.assertEqual(self.publish(f'[access]\ndir = "{self.out}"', bridge), "access report not written: ZeroDivisionError\n")
        self.assertEqual(list(self.out.iterdir()), [])


class CommandTests(Base):
    def run_cli(self, fn, args, text):
        self.set_up_everything()
        self.paths.config.write_text(text)
        out = io.StringIO()
        original = config.Paths.default
        config.Paths.default = classmethod(lambda cls, *a, **k: self.paths)
        self.addCleanup(setattr, config.Paths, "default", original)
        with contextlib.redirect_stdout(out):
            self.assertEqual(fn(args), 0)
        return out.getvalue()

    BASE = '[ask]\nbackend = "claude"\n[backends.claude]\ntype = "claude-code"\n'

    def test_the_access_command_prints_the_report_and_writes_nothing(self):
        text = self.run_cli(cli.cmd_access, None, self.BASE + f'[skills]\nrepo = "git@github.com:o/s.git"\ndir = "{self.skills.dir}"\n'
                            f'[handoff]\ndir = "{self.handoff.dir}"\n[access]\ndir = "{self.out}"\n')
        report = json.loads(text)
        self.assertEqual((report["service"], report["schema"]), ("gregory", 1))
        self.assertEqual({c["name"]: c["extra"]["skills"] for c in report["clients"]}, {"anton": 1, "merlin": 3})
        self.assertEqual([(c["name"], c["present"]) for c in report["credentials"]], [("claude", True), ("skills", True)])
        self.assertEqual(list(self.out.iterdir()), [])
        for marker in SECRETS + PRIVATE + (str(self.root),):
            with self.subTest(marker=marker):
                self.assertNotIn(marker, text)

    def test_config_check_says_whether_the_report_is_on(self):
        import argparse

        args = argparse.Namespace(strict=False)
        self.assertIn("access report on)", self.run_cli(cli.cmd_config_check, args, self.BASE + '[access]\ndir = "/srv/agent-access"\n'))
        self.assertIn("access report off)", self.run_cli(cli.cmd_config_check, args, self.BASE))
        self.paths.config.write_text(self.BASE + '[access]\ndir = "relative"\n')
        with self.assertRaises(config.ConfigError):
            cli.cmd_config_check(args)


if __name__ == "__main__":
    unittest.main()
