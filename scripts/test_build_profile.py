"""python3 -m unittest discover -s scripts"""
import copy
import json
import pathlib
import tempfile
import unittest
from unittest import mock

import build_profile as bp

RULES = json.loads(bp.RULES.read_text())
CALENDAR = [[f"2026-01-{d:02}", d % 4] for d in range(1, 32)]


def repo(languages, paths=(), files=None, topics=()):
    return {"languages": languages, "topics": list(topics), "paths": list(paths) + list(files or {}),
            "read": lambda p: (files or {})[p]}


class Detection(unittest.TestCase):
    def test_pinned_items_survive_when_every_repo_is_private(self):
        found, other = bp.detect([], RULES)
        shown = [n for _, items in bp.stack_groups(RULES, found, other) for n in items]
        self.assertEqual((found, other), ([], []))
        for name in ("Unreal Engine 5", "C++", "Java", "Spring Boot", ".NET", "Docker", "Claude", "Codex"):
            self.assertIn(name, shown)

    def test_new_technology_appears_from_files_topics_and_languages(self):
        repos = [repo({"Python": 9, "JavaScript": 1}, files={"requirements-lock.txt": "fastapi==1\ntorch==2"}),
                 repo({"Go": 5}, topics=["react"])]
        found, other = bp.detect(repos, RULES)
        self.assertEqual(set(found), {"FastAPI", "PyTorch", "JavaScript", "React"})
        self.assertEqual(other, ["Go"])

    def test_file_pattern_rule(self):
        rules = {**RULES, "groups": [{"label": "x", "items": [{"name": "Helm", "files": ["*/Chart.yaml"]}]}]}
        self.assertEqual(bp.detect([repo({"Java": 1}, paths=["deploy/Chart.yaml"])], rules)[0], ["Helm"])
        self.assertEqual(bp.detect([repo({"Java": 1}, paths=["pom.xml"])], rules)[0], [])

    def test_one_huge_repo_does_not_drown_the_rest(self):
        shares = bp.language_shares([repo({"C#": 10**9}), repo({"C++": 10})])
        self.assertAlmostEqual(shares["C++"], 0.5)

    def test_hide_beats_pinning(self):
        rules = copy.deepcopy(RULES)
        rules["hide"] = ["Codex"]
        self.assertNotIn("Codex", str(bp.stack_groups(rules, [], [])))


class Fetching(unittest.TestCase):
    def test_private_fork_archived_and_skipped_repos_are_never_read(self):
        def listing(name, **over):
            return {"name": name, "full_name": f"o/{name}", "private": False, "fork": False, "archived": False,
                    "default_branch": "main", "topics": [], **over}

        seen = []

        def fake(path, body=None):
            seen.append(path)
            if path.startswith("/users/"):
                return [listing("ok"), listing("secret", private=True), listing("forked", fork=True),
                        listing("old", archived=True), listing(RULES["skip_repos"][0])]
            return {"Go": 1} if path.endswith("/languages") else {"tree": []}

        with mock.patch.object(bp, "request", fake):
            self.assertEqual(len(bp.fetch_repos("o", RULES)), 1)
        self.assertTrue(all("/o/ok/" in p for p in seen[1:]), seen)


class Rendering(unittest.TestCase):
    def test_a_failed_fetch_changes_no_file(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(bp, "OUT", pathlib.Path(d)), \
                mock.patch.object(bp, "DATA", pathlib.Path(d) / "data.json"), \
                mock.patch.object(bp, "request", side_effect=OSError("down")):
            with self.assertRaises(OSError):
                bp.main([])
            self.assertEqual(list(pathlib.Path(d).iterdir()), [])

    def test_empty_and_busy_years_both_draw(self):
        for calendar in (CALENDAR, [[d, 0] for d, _ in CALENDAR]):
            for layout in bp.YEAR:
                self.assertIn("</svg>", bp.year(calendar, layout, "dark"))
        self.assertIn("없습니다", bp.year_sentence([["2026-01-01", 0]]))

    def test_weeks_start_on_sunday_and_lose_nothing(self):
        weeks = bp.weekly(CALENDAR)
        self.assertTrue(all(day.weekday() == 6 for day, _ in weeks[1:]))
        self.assertEqual(sum(n for _, n in weeks), sum(n for _, n in CALENDAR))

    def test_wrap_breaks_only_between_items(self):
        self.assertEqual(bp.wrap(["Unreal Engine 5", "C++", "Blueprint"], 21), ["Unreal Engine 5, C++,", "Blueprint"])

    def test_readme_markers_are_required(self):
        self.assertEqual(bp.fill("<!-- a -->\nold\n<!-- /a -->", "a", "new"), "<!-- a -->\nnew\n<!-- /a -->")
        with self.assertRaises(RuntimeError):
            bp.fill("no markers", "a", "new")


if __name__ == "__main__":
    unittest.main()
