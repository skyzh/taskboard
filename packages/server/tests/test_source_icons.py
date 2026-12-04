import unittest

from taskboard_server import source_icons


class SourceIconTest(unittest.TestCase):
    def test_builtin_hosts_and_lookalikes(self):
        cases = {
            "https://github.com/example/tool": "github",
            "http://RAFT.BUILD/workspace": "raft",
            "https://app.raft.build/workspace": "raft",
            "https://stamp.build/review": "stamp",
            "https://slack.com/downloads": "slack",
            "https://fictional.slack.com/a/previously-unknown/path?query=1#fragment": "slack",
            "slack://channel?team=T0FIXTURE&id=D0FIXTURE": "slack",
            "SLACK:open?team=T0FIXTURE": "slack",
            "https://fictional.slack.com/archives/example": "slack",
            "https://fictional.slack.com.example.test/archives/example": "link",
            "https://not-slack.com/archives/example": "link",
            "https://github.com.example.test/example/tool": "link",
            "file:///tmp/fixture": "link",
        }
        for url, expected in cases.items():
            with self.subTest(url=url):
                self.assertEqual(source_icons.resolve(url), expected)

    def test_saved_override_and_clear(self):
        custom = "https://collaboration.example.test/raft/workspace"
        self.assertEqual(source_icons.resolve(custom), "link")
        self.assertEqual(source_icons.resolve(custom, "raft"), "raft")
        self.assertEqual(source_icons.resolve(custom, None), "link")
        github = "https://github.com/example/tool"
        self.assertEqual(source_icons.resolve(github, "link"), "link")
        self.assertEqual(source_icons.resolve(github, None), "github")
        native = "slack://channel?team=T0FIXTURE&id=D0FIXTURE"
        self.assertEqual(source_icons.resolve(native, "link"), "link")
        self.assertEqual(source_icons.resolve(native), "slack")

    def test_longest_true_path_prefix_precedes_saved_and_inferred_icons(self):
        rules = source_icons.parse_rules([
            {"prefix": "https://collaboration.example.test/team", "icon": "raft"},
            {"prefix": "https://collaboration.example.test:443/team/special/", "icon": "slack"},
            {"prefix": "https://github.com/example", "icon": "link"},
        ])
        cases = {
            "https://collaboration.example.test/team": "raft",
            "https://collaboration.example.test/team/?message=1": "raft",
            "https://COLLABORATION.example.test/team/special": "slack",
            "https://collaboration.example.test/team/special/channel": "slack",
            "https://collaboration.example.test/team/specialized": "raft",
            "https://collaboration.example.test/teammate": "stamp",
            "https://collaboration.example.test/team%2Fspecial": "stamp",
            "https://collaboration.example.test/team/../outside": "stamp",
            "https://collaboration.example.test/team/%2e%2E/outside": "stamp",
            "https://collaboration.example.test/team/.%2e": "stamp",
            "https://collaboration.example.test/other/../team": "raft",
            "https://collaboration.example.test/team/%2e/special": "slack",
            "https://collaboration.example.test:444/team": "stamp",
            "http://collaboration.example.test/team": "stamp",
            "https://collaboration.example.test.other.test/team": "stamp",
            "https://github.com/example/tool": "link",
        }
        for url, expected in cases.items():
            with self.subTest(url=url):
                self.assertEqual(source_icons.resolve(url, "stamp", rules), expected)
        self.assertEqual(source_icons.resolve("https://github.com/example/tool", rules=rules), "link")

    def test_root_prefix_applies_only_to_its_origin(self):
        rules = source_icons.parse_rules([{"prefix": "https://custom.example.test/", "icon": "raft"}])
        self.assertEqual(source_icons.resolve("https://custom.example.test", rules=rules), "raft")
        self.assertEqual(source_icons.resolve("https://custom.example.test/path", rules=rules), "raft")
        self.assertEqual(source_icons.resolve("https://sub.custom.example.test/path", rules=rules), "link")

    def test_same_taskboard_installation_defaults_below_explicit_overrides(self):
        origin = "https://board.example.test"
        board = source_icons.taskboard_prefix(f"{origin}/projects/tasks/")
        cases = {
            f"{origin}/projects/tasks?scope=all": "taskboard",
            f"{origin}:443/projects/tasks/#event-42-log": "taskboard",
            f"{origin}/projects/tasks/tickets/T-1?view=activity#event-42-log": "taskboard",
            f"{origin}/projects/tasks-other/tickets/T-1": "link",
            f"{origin}/projects/tasks%2Ftickets/T-1": "link",
            f"{origin}/projects/tasks/%2e%2e/tickets/T-1": "link",
            f"{origin}.other.test/projects/tasks/tickets/T-1": "link",
            f"{origin}:444/projects/tasks/": "link",
            "http://board.example.test/projects/tasks/": "link",
        }
        for url, expected in cases.items():
            with self.subTest(url=url):
                self.assertEqual(source_icons.resolve(url, taskboard=board), expected)

        ticket = f"{origin}/projects/tasks/tickets/T-1"
        self.assertEqual(source_icons.resolve(ticket, "link", taskboard=board), "link")
        rules = source_icons.parse_rules([{"prefix": f"{origin}/projects/tasks/tickets", "icon": "raft"}])
        self.assertEqual(source_icons.resolve(ticket, "link", rules, taskboard=board), "raft")
        root_board = source_icons.taskboard_prefix(origin)
        self.assertEqual(source_icons.resolve(origin, taskboard=root_board), "taskboard")
        self.assertEqual(source_icons.resolve(ticket, taskboard=root_board), "taskboard")
        self.assertEqual(source_icons.resolve(ticket, taskboard=source_icons.taskboard_prefix("/tasks")), "link")

    def test_malformed_and_duplicate_rules_are_rejected(self):
        self.assertEqual(source_icons.parse_rules(None), ())
        self.assertEqual(source_icons.parse_rules([]), ())
        for prefix in (
            "custom.example.test/team", "ftp://custom.example.test/team", "https://",
            "https://user:password@custom.example.test/team",
            "https://custom.example.test/team?query=1",
            "https://custom.example.test/team#anchor",
            "https://custom.example.test:invalid/team",
            "https://custom.example.test/path with spaces",
            42,
        ):
            with self.subTest(prefix=prefix), self.assertRaisesRegex(ValueError, "HTTP or HTTPS"):
                source_icons.parse_rules([{"prefix": prefix, "icon": "raft"}])
        with self.assertRaisesRegex(ValueError, "Choose a source icon"):
            source_icons.parse_rules([{"prefix": "https://custom.example.test", "icon": "custom"}])
        with self.assertRaisesRegex(ValueError, "needs prefix and icon"):
            source_icons.parse_rules([{"icon": "custom"}])
        with self.assertRaisesRegex(ValueError, "duplicate"):
            source_icons.parse_rules([
                {"prefix": "https://custom.example.test/team/", "icon": "raft"},
                {"prefix": "https://CUSTOM.example.test:443/team", "icon": "slack"},
            ])
