"""Tests for scripts/graduation-check.py: the measured graduation bar that
recommends which post-boot assertions qualify to graduate to STRICT_IDS
(dakota#381).

The bar is measured offline against a run-history fixture (no `gh`, no
network), so it is deterministic and CI-runnable. The live path (fetching
TAP lines from the last 20 scheduled E2E runs) is covered by the same
evaluate() logic through the offline fixture.
"""
import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "graduation-check.py"


def _load():
    spec = importlib.util.spec_from_file_location("graduation_check", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["graduation_check"] = mod
    spec.loader.exec_module(mod)
    return mod


mod = _load()


class TestBar(unittest.TestCase):
    def setUp(self):
        self.bar = mod.Bar.from_config(mod.load_criteria())

    def test_all_pass_qualifies(self):
        ok, fails, total, _ = mod.evaluate(["ok"] * 20, self.bar)
        self.assertTrue(ok)
        self.assertEqual((fails, total), (0, 20))

    def test_old_failures_within_rate_qualify(self):
        # 2 of 20 failed but 18 consecutive recent passes: the bar is both
        # 3 consecutive AND <=10% failures, so this qualifies.
        ok, *_ = mod.evaluate(["not ok", "not ok"] + ["ok"] * 18, self.bar)
        self.assertTrue(ok)

    def test_too_many_failures_does_not_qualify(self):
        ok, *_ = mod.evaluate(["not ok"] * 3 + ["ok"] * 17, self.bar)
        self.assertFalse(ok)

    def test_recent_failure_breaks_the_streak(self):
        # 1 failure most-recent: rate is fine (5%) but the streak is 0 < 3.
        ok, *_ = mod.evaluate(["ok"] * 19 + ["not ok"], self.bar)
        self.assertFalse(ok)

    def test_two_recent_failures_still_short_of_streak(self):
        ok, *_ = mod.evaluate(["ok"] * 18 + ["not ok"] * 2, self.bar)
        self.assertFalse(ok)

    def test_empty_window_does_not_qualify(self):
        ok, *_ = mod.evaluate([], self.bar)
        self.assertFalse(ok)


class TestParseTap(unittest.TestCase):
    def test_later_pass_does_not_mask_earlier_fail(self):
        # Matrix legs each re-run the same checks. A later "ok" leg must not
        # mask an earlier "not ok" leg, or a failing leg would be hidden from
        # the graduation bar (dakota#392).
        self.assertEqual(mod.parse_tap("not ok - a\nok - a\nok - b"),
                         {"a": "not ok", "b": "ok"})

    def test_all_occurrences_ok_is_ok(self):
        self.assertEqual(mod.parse_tap("ok - a\nok - a\nnot ok - b"),
                         {"a": "ok", "b": "not ok"})

    def test_only_id_lines_parsed(self):
        self.assertEqual(mod.parse_tap("ok - a\nsome log\n::warning:: b\n"), {"a": "ok"})

    def test_timestamp_prefixed_lines_match(self):
        # Actions logs prefix each line with an ISO timestamp; the verdict must
        # still be parsed.
        log = (
            "2026-11-22T07:00:01.1234567Z ok - luks-uuid\n"
            "2026-11-22T07:00:02.6543210Z not ok - uefi-bootcurrent\n"
        )
        self.assertEqual(
            mod.parse_tap(log),
            {"luks-uuid": "ok", "uefi-bootcurrent": "not ok"},
        )


class TestOfflineRun(unittest.TestCase):
    def run_cli(self, fixture, *extra):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
            json.dump(fixture, fh)
            path = fh.name
        try:
            return subprocess.run(
                [sys.executable, str(SCRIPT), "--runs", path, "--json", *extra],
                capture_output=True, text=True, cwd=REPO,
            )
        finally:
            Path(path).unlink(missing_ok=True)

    def test_offline_json_reports_pass_rates(self):
        fixture = {
            "uefi-bootcurrent": ["ok"] * 20,
            "no-installer-flatpak": ["not ok", "not ok"] + ["ok"] * 18,
            "luks-uuid": ["not ok"] * 3 + ["ok"] * 17,
        }
        proc = self.run_cli(fixture)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        report = json.loads(proc.stdout)["checks"]
        self.assertTrue(report["uefi-bootcurrent"]["qualified"])
        self.assertFalse(report["uefi-bootcurrent"]["strict"])
        self.assertTrue(report["no-installer-flatpak"]["qualified"])
        self.assertTrue(report["no-installer-flatpak"]["strict"])
        self.assertFalse(report["luks-uuid"]["qualified"])
        self.assertTrue(report["luks-uuid"]["strict"])

    def test_offline_never_opens_issues(self):
        # Offline mode measures and reports only; it must not attempt to open an
        # issue (no repo / no gh in a unit test) nor complain about a missing
        # repository.
        proc = self.run_cli({"uefi-bootcurrent": ["ok"] * 20})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("no repository", proc.stderr)


class TestLiveGhCalls(unittest.TestCase):
    """The live gh path is not exercised by the offline fixture, so assert the
    exact argv here. ``gh api`` takes no ``--repo`` flag (unlike ``gh run list``
    / ``gh issue``), so the endpoint carries the repo and we call ``gh``
    directly instead of through ``run_gh`` (dakota#392)."""

    def _run_with_stub(self, fn):
        calls = []

        def fake_run(cmd, *a, **k):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

        orig = subprocess.run
        subprocess.run = fake_run
        try:
            fn()
        finally:
            subprocess.run = orig
        return calls

    def test_fetch_run_log_calls_api_without_repo_flag(self):
        calls = self._run_with_stub(
            lambda: mod.fetch_run_log("projectbluefin/dakota-iso", 12345)
        )
        self.assertEqual(len(calls), 1)
        cmd = calls[0]
        self.assertEqual(cmd[0], "gh")
        self.assertNotIn("--repo", cmd)          # gh api has no --repo flag
        self.assertEqual(cmd[1], "api")
        self.assertTrue(cmd[2].endswith("/actions/runs/12345/logs"))

    def test_list_runs_keeps_repo_flag(self):
        calls = self._run_with_stub(
            lambda: mod.list_runs("projectbluefin/dakota-iso")
        )
        self.assertEqual(len(calls), 2)          # one per E2E workflow
        for cmd in calls:
            self.assertEqual(cmd[0], "gh")
            self.assertIn("--repo", cmd)          # gh run list accepts --repo
            self.assertIn("run", cmd)             # gh run list
            self.assertIn("--workflow", cmd)

    def test_find_existing_issue_searches_open_only(self):
        # Only open issues are matched, so a previous (closed) recommendation
        # issue is never reopened and edited (dakota#392).
        calls = self._run_with_stub(
            lambda: mod.find_existing_issue("projectbluefin/dakota-iso", "x")
        )
        cmd = calls[0]
        self.assertIn("issue", cmd)
        self.assertIn("list", cmd)
        state_idx = cmd.index("--state")
        self.assertEqual(cmd[state_idx + 1], "open")
        self.assertNotIn("all", cmd)


class TestLiveHistory(unittest.TestCase):
    """gather() turns real run logs into the history evaluate() judges. The
    offline fixture bypasses it, so feed it log archives shaped like the ones
    GitHub returns: one top-level text file per job."""

    CHECK = "uefi-bootcurrent"

    @staticmethod
    def _archive(*job_logs):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            for i, text in enumerate(job_logs, 1):
                zf.writestr(f"{i}_Plain E2E dakota.txt", text)
        return buf.getvalue()

    def _line(self, status):
        return f"2026-12-22T04:45:46.6480220Z {status} - {self.CHECK}\n"

    def _stub_logs(self, logs, returncode=0):
        def fake_run(cmd, *a, **k):
            run_id = int(cmd[2].split("/")[-2])
            return subprocess.CompletedProcess(
                cmd, returncode, stdout=logs[run_id], stderr=b""
            )

        orig = subprocess.run
        subprocess.run = fake_run
        self.addCleanup(setattr, subprocess, "run", orig)

    def _gather(self, runs):
        return mod.gather([self.CHECK], runs, "o/r")[self.CHECK]

    def test_failure_in_any_job_fails_the_run(self):
        # The stable and dev legs are separate files in one archive.
        self._stub_logs({
            1: self._archive(self._line("ok"), self._line("not ok")),
            2: self._archive(self._line("not ok"), self._line("ok")),
        })
        history = self._gather([
            {"databaseId": 1, "createdAt": "2026-12-01T04:00:00Z"},
            {"databaseId": 2, "createdAt": "2026-12-08T04:00:00Z"},
        ])
        self.assertEqual([s for _, s in history], ["not ok", "not ok"])

    def test_history_is_chronological_across_workflows(self):
        # list_runs() returns each workflow newest first, one after the other.
        # The newest run failed, so the passing streak must be zero.
        self._stub_logs({
            1: self._archive(self._line("not ok")),
            2: self._archive(self._line("ok")),
            3: self._archive(self._line("ok")),
            4: self._archive(self._line("ok")),
        })
        history = self._gather([
            {"databaseId": 1, "createdAt": "2026-12-22T04:00:00Z"},
            {"databaseId": 2, "createdAt": "2026-12-15T04:00:00Z"},
            {"databaseId": 3, "createdAt": "2026-12-21T04:00:00Z"},
            {"databaseId": 4, "createdAt": "2026-12-14T04:00:00Z"},
        ])
        self.assertEqual([s for _, s in history], ["ok", "ok", "ok", "not ok"])
        bar = mod.Bar(maximum_failure_rate=0.5)
        self.assertFalse(mod.evaluate([s for _, s in history], bar)[0])

    def test_unreadable_archive_is_not_counted_as_a_result(self):
        self._stub_logs({
            1: b"not a zip archive",
            2: self._archive(self._line("ok")),
        })
        history = self._gather([
            {"databaseId": 1, "createdAt": "2026-12-01T04:00:00Z"},
            {"databaseId": 2, "createdAt": "2026-12-08T04:00:00Z"},
        ])
        self.assertEqual(history, [("2026-12-08T04:00:00Z", "ok")])

    def test_failed_log_download_is_not_counted_as_a_result(self):
        self._stub_logs({1: self._archive(self._line("ok"))}, returncode=1)
        self.assertEqual(
            self._gather([{"databaseId": 1, "createdAt": "2026-12-01T04:00:00Z"}]),
            [],
        )

    def test_failed_run_listing_stops_the_report(self):
        def fake_run(cmd, *a, **k):
            return subprocess.CompletedProcess(cmd, 1, stdout=b"", stderr=b"HTTP 502")

        orig = subprocess.run
        subprocess.run = fake_run
        self.addCleanup(setattr, subprocess, "run", orig)
        with self.assertRaisesRegex(RuntimeError, "HTTP 502"):
            mod.list_runs("o/r")


class TestIssueDedupe(unittest.TestCase):
    """The weekly run must refresh the open recommendation issue, not open a
    new one every Monday."""

    TITLE = "Post-boot assertion ready to graduate to strict"

    def _stub(self, responses):
        calls = []

        def fake_run(cmd, *a, **k):
            calls.append(cmd)
            out = responses.pop(0) if responses else b""
            return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr=b"")

        orig = subprocess.run
        subprocess.run = fake_run
        self.addCleanup(setattr, subprocess, "run", orig)
        return calls

    def test_search_uses_lowercase_title_qualifier(self):
        # GitHub only recognises the lowercase `in:title` qualifier; with
        # `In:title:` the search returns no results even for an open issue
        # whose title matches exactly, so the lookup never finds it.
        calls = self._stub([b"[]"])
        mod.find_existing_issue("projectbluefin/dakota-iso", self.TITLE)
        search = calls[0][calls[0].index("--search") + 1]
        self.assertTrue(search.startswith("in:title:"), search)

    def test_finds_open_issue_with_exact_title(self):
        listing = json.dumps([
            {"number": 7, "title": self.TITLE + " (old)"},
            {"number": 9, "title": self.TITLE},
        ]).encode()
        self._stub([listing])
        self.assertEqual(mod.find_existing_issue("o/r", self.TITLE), 9)

    def test_upsert_edits_the_open_issue_instead_of_creating(self):
        listing = json.dumps([{"number": 9, "title": self.TITLE}]).encode()
        calls = self._stub([listing, b""])
        self.assertEqual(mod.upsert_issue("o/r", self.TITLE, "body", False), 9)
        self.assertEqual(calls[1][3:6], ["issue", "edit", "9"])
        self.assertNotIn("create", calls[1])

    def test_upsert_creates_when_none_is_open(self):
        calls = self._stub([b"[]", b""])
        self.assertIsNone(mod.upsert_issue("o/r", self.TITLE, "body", False))
        self.assertEqual(calls[1][3:5], ["issue", "create"])


class TestStrictFiltering(unittest.TestCase):
    """Checks already listed in `strict:` in post-boot-criteria.yml must not
    be re-recommended once graduated."""

    def _run_main_with_results(self, results_by_check):
        upserts = []
        orig_list = mod.list_runs
        orig_gather = mod.gather
        orig_upsert = mod.upsert_issue
        mod.list_runs = lambda repo: []
        mod.gather = lambda checks, runs, repo: {
            c: [(f"2026-11-{i + 1:02d}T00:00:00Z", s) for i, s in enumerate(results_by_check.get(c, []))]
            for c in checks
        }
        mod.upsert_issue = lambda repo, title, body, dry_run: upserts.append((repo, title, body, dry_run))
        try:
            rc = mod.main(["--repo", "projectbluefin/dakota-iso"])
        finally:
            mod.list_runs = orig_list
            mod.gather = orig_gather
            mod.upsert_issue = orig_upsert
        return rc, upserts

    def test_already_strict_check_does_not_open_issue(self):
        rc, upserts = self._run_main_with_results({
            "uefi-bootcurrent": ["not ok"] * 3,
            "no-installer-flatpak": ["ok"] * 3,
            "luks-uuid": ["ok"] * 3,
        })
        self.assertEqual(rc, 0)
        self.assertEqual(upserts, [])

    def test_only_ungraduated_qualifying_checks_are_recommended(self):
        rc, upserts = self._run_main_with_results({
            "uefi-bootcurrent": ["ok"] * 3,
            "no-installer-flatpak": ["ok"] * 3,
            "luks-uuid": ["ok"] * 3,
        })
        self.assertEqual(rc, 0)
        self.assertEqual(len(upserts), 1)
        body = upserts[0][2]
        self.assertIn("`uefi-bootcurrent`", body)
        self.assertNotIn("`no-installer-flatpak`", body)
        self.assertNotIn("`luks-uuid`", body)


if __name__ == "__main__":
    unittest.main()
