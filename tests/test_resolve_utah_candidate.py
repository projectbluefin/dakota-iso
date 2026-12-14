"""Tests for scripts/resolve-utah-candidate.py (issue #517).

publish-utah-installer.yml gates R2 publication of utah:stable on
utah-image-installer.yml's GUI E2E, which runs `bootc switch` to a second
digest (`--candidate`) and `bootc rollback` back to the baseline.

In run 47992058917 (#517), the inline `candidate()` helper picked the newest
`testing-YYYYMMDD-<sha>` build tag on GHCR (`testing-20261208-f496901`), an
unpromoted build newer than `utah:stable` (`testing-20261207-22ee0fb`) that
had dropped `/usr/share/flatpak/preinstall.d/io.github.maniacx.BudsLink.preinstall`
(utah#1951, utah#1955). On `bootc switch` into that newer unpromoted build,
`flatpak-preinstall.service` uninstalled `io.github.maniacx.BudsLink` and
failed `raw_e2e.py`'s `after bootc switch` Flatpak check across all three legs.

The candidate resolver must choose only an E2E-promoted, cosign-verified digest
strictly older than the baseline image.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "resolve-utah-candidate.py"


def load_module():
    spec = importlib.util.spec_from_file_location("resolve_utah_candidate", SCRIPT)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    sys.modules["resolve_utah_candidate"] = module
    spec.loader.exec_module(module)
    return module


BASE_DIGEST = "sha256:" + "f" * 64
NEWER_UNPROMOTED_DIGEST = "sha256:" + "b" * 64
SAME_DAY_LATER_PROMOTED_DIGEST = "sha256:" + "c" * 64
PREV_DAY_EARLY_DIGEST = "sha256:" + "1" * 64
PREV_DAY_LATE_DIGEST = "sha256:" + "2" * 64


def oci_config(created: str, version: str | None = None) -> str:
    labels = {"org.opencontainers.image.version": version} if version else {}
    return json.dumps({"created": created, "config": {"Labels": labels}})


def promoted_statuses(image: str, digest: str, creator: str = "github-actions[bot]") -> str:
    rows = [
        {
            "context": f"e2e/post-testing/{image}",
            "state": "success",
            "description": digest,
            "creator": creator,
        },
        {
            "context": f"e2e/testsuite/{image}",
            "state": "success",
            "description": digest,
            "creator": creator,
        },
    ]
    return "\n".join(json.dumps(r) for r in rows)


class FakeRunner:
    """Fake subprocess.run handling skopeo, gh api, and verify-image-signature.sh."""

    def __init__(self, *, tags, configs, statuses, verified=None):
        self.tags = list(tags)
        self.configs = dict(configs)
        self.statuses = dict(statuses)
        self.verified = set(configs) if verified is None else set(verified)
        self.calls: list[list[str]] = []

    def __call__(self, cmd, *, capture_output=True, text=True, check=False):
        cmd = [str(c) for c in cmd]
        self.calls.append(cmd)
        if cmd[:2] == ["skopeo", "list-tags"]:
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"Tags": self.tags}), "")
        if cmd[:2] == ["skopeo", "inspect"]:
            ref = cmd[-1].removeprefix("docker://")
            if ref not in self.configs:
                return subprocess.CompletedProcess(cmd, 1, "", "manifest unknown")
            return subprocess.CompletedProcess(cmd, 0, self.configs[ref], "")
        if cmd[:2] == ["gh", "api"]:
            path = cmd[2]
            sha = path.split("/commits/", 1)[1].split("/statuses", 1)[0]
            entry = self.statuses.get(sha, "")
            if isinstance(entry, tuple):
                rc, stderr = entry
                return subprocess.CompletedProcess(cmd, rc, "", stderr)
            return subprocess.CompletedProcess(cmd, 0, entry, "")
        if cmd[0] == "bash" and cmd[1].endswith("verify-image-signature.sh"):
            ref = cmd[2]
            if ref in self.verified:
                return subprocess.CompletedProcess(cmd, 0, ref + "\n", "")
            return subprocess.CompletedProcess(cmd, 1, "", "cosign verification failed")
        raise AssertionError(f"unexpected command: {cmd!r}")


class ResolveUtahCandidateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = load_module()

    def test_issue_517_skips_newer_and_unpromoted_tags_and_picks_newest_older_promoted_digest(self):
        repo = "ghcr.io/projectbluefin/utah"
        base_ref = f"{repo}@{BASE_DIGEST}"
        runner = FakeRunner(
            tags=[
                "stable",
                "testing",
                # Newer day unpromoted build (run 47992058917's bad pick).
                "testing-20261208-f496901",
                # Same day unpromoted builds (both higher and lower hex SHAs than 22ee0fb).
                "testing-20261207-e5bff6c",
                "testing-20261207-2cbfc78",
                "testing-20261207-1374e2f",
                # Same day promoted build, but built AFTER base (lower hex SHA 0000001 < 22ee0fb).
                "testing-20261207-0000001",
                # Baseline itself.
                "testing-20261207-22ee0fb",
                # Previous day: unpromoted + two promoted builds (higher hex fff0000 is EARLIER than b8ed90a).
                "testing-20261206-d608b4e",
                "testing-20261206-fff0000",
                "testing-20261206-b8ed90a",
            ],
            configs={
                base_ref: oci_config("2026-12-07T01:53:08Z", "testing-20261207-22ee0fb"),
                f"{repo}@{NEWER_UNPROMOTED_DIGEST}": oci_config(
                    "2026-12-08T04:32:43Z", "testing-20261208-f496901"
                ),
                f"{repo}@{SAME_DAY_LATER_PROMOTED_DIGEST}": oci_config(
                    "2026-12-07T18:00:00Z", "testing-20261207-0000001"
                ),
                f"{repo}@{PREV_DAY_EARLY_DIGEST}": oci_config(
                    "2026-12-06T04:34:00Z", "testing-20261206-fff0000"
                ),
                f"{repo}@{PREV_DAY_LATE_DIGEST}": oci_config(
                    "2026-12-06T22:35:44.987654321Z", "testing-20261206-b8ed90a"
                ),
            },
            statuses={
                "22ee0fb": promoted_statuses("utah", BASE_DIGEST),
                "0000001": promoted_statuses("utah", SAME_DAY_LATER_PROMOTED_DIGEST),
                "fff0000": promoted_statuses("utah", PREV_DAY_EARLY_DIGEST),
                "b8ed90a": promoted_statuses("utah", PREV_DAY_LATE_DIGEST),
                # Unpromoted commits have no status records.
            },
        )

        got = self.mod.resolve_candidate(base_ref, runner=runner)
        self.assertEqual(got, f"{repo}@{PREV_DAY_LATE_DIGEST}")

        # Newer-date tags (20261208) must never even hit GitHub commit statuses.
        gh_paths = [c[2] for c in runner.calls if c[:2] == ["gh", "api"]]
        self.assertFalse(any("f496901" in p for p in gh_paths), gh_paths)

        # Signature verification ran on the selected candidate.
        verify_calls = [c for c in runner.calls if c[0] == "bash"]
        self.assertEqual(len(verify_calls), 1)
        self.assertEqual(verify_calls[0][2], f"{repo}@{PREV_DAY_LATE_DIGEST}")

    def test_requires_both_post_testing_and_testsuite_statuses_from_actions_bot(self):
        repo = "ghcr.io/projectbluefin/utah-nvidia"
        base_ref = f"{repo}@{BASE_DIGEST}"
        only_post_testing = json.dumps(
            {
                "context": "e2e/post-testing/utah-nvidia",
                "state": "success",
                "description": PREV_DAY_LATE_DIGEST,
                "creator": "github-actions[bot]",
            }
        )
        wrong_creator = promoted_statuses("utah-nvidia", PREV_DAY_LATE_DIGEST, creator="someone-else")
        mismatched_digests = "\n".join(
            [
                json.dumps(
                    {
                        "context": "e2e/post-testing/utah-nvidia",
                        "state": "success",
                        "description": PREV_DAY_LATE_DIGEST,
                        "creator": "github-actions[bot]",
                    }
                ),
                json.dumps(
                    {
                        "context": "e2e/testsuite/utah-nvidia",
                        "state": "success",
                        "description": PREV_DAY_EARLY_DIGEST,
                        "creator": "github-actions[bot]",
                    }
                ),
            ]
        )

        for label, bad_status in (
            ("missing testsuite", only_post_testing),
            ("wrong creator", wrong_creator),
            ("mismatched digests", mismatched_digests),
        ):
            with self.subTest(case=label):
                runner = FakeRunner(
                    tags=["testing-20261206-aaaaaaa", "testing-20261205-bbbbbbb"],
                    configs={
                        base_ref: oci_config("2026-12-07T01:00:00Z", "testing-20261207-22ee0fb"),
                        f"{repo}@{PREV_DAY_LATE_DIGEST}": oci_config(
                            "2026-12-06T12:00:00Z", "testing-20261206-aaaaaaa"
                        ),
                        f"{repo}@{PREV_DAY_EARLY_DIGEST}": oci_config(
                            "2026-12-05T12:00:00Z", "testing-20261205-bbbbbbb"
                        ),
                    },
                    statuses={
                        "aaaaaaa": bad_status,
                        "bbbbbbb": promoted_statuses("utah-nvidia", PREV_DAY_EARLY_DIGEST),
                    },
                )
                self.assertEqual(
                    self.mod.resolve_candidate(base_ref, runner=runner),
                    f"{repo}@{PREV_DAY_EARLY_DIGEST}",
                )

    def test_falls_back_to_next_promoted_candidate_if_manifest_missing_or_unsigned(self):
        repo = "ghcr.io/projectbluefin/utah"
        base_ref = f"{repo}@{BASE_DIGEST}"
        missing_digest = "sha256:" + "9" * 64
        runner = FakeRunner(
            tags=[
                "testing-20261206-9999999",
                "testing-20261206-b8ed90a",
                "testing-20261205-1111111",
            ],
            configs={
                base_ref: oci_config("2026-12-07T01:53:08Z", "testing-20261207-22ee0fb"),
                # 9999999's digest was garbage-collected from GHCR (not in configs).
                f"{repo}@{PREV_DAY_LATE_DIGEST}": oci_config(
                    "2026-12-06T22:35:44Z", "testing-20261206-b8ed90a"
                ),
                f"{repo}@{PREV_DAY_EARLY_DIGEST}": oci_config(
                    "2026-12-05T22:00:00Z", "testing-20261205-1111111"
                ),
            },
            statuses={
                "9999999": promoted_statuses("utah", missing_digest),
                "b8ed90a": promoted_statuses("utah", PREV_DAY_LATE_DIGEST),
                "1111111": promoted_statuses("utah", PREV_DAY_EARLY_DIGEST),
            },
            # b8ed90a fails cosign verification; 1111111 passes.
            verified={base_ref, f"{repo}@{PREV_DAY_EARLY_DIGEST}"},
        )
        self.assertEqual(
            self.mod.resolve_candidate(base_ref, runner=runner),
            f"{repo}@{PREV_DAY_EARLY_DIGEST}",
        )

    def test_skips_404_commit_but_fails_closed_on_github_api_outage(self):
        repo = "ghcr.io/projectbluefin/utah"
        base_ref = f"{repo}@{BASE_DIGEST}"
        configs = {
            base_ref: oci_config("2026-12-07T01:53:08Z", "testing-20261207-22ee0fb"),
            f"{repo}@{PREV_DAY_EARLY_DIGEST}": oci_config(
                "2026-12-05T22:00:00Z", "testing-20261205-1111111"
            ),
        }
        # Rewritten/deleted commit (404/422) is skipped cleanly.
        ok_runner = FakeRunner(
            tags=["testing-20261206-deadbee", "testing-20261205-1111111"],
            configs=configs,
            statuses={
                "deadbee": (1, "gh: No commit found for SHA: deadbee (HTTP 422)"),
                "1111111": promoted_statuses("utah", PREV_DAY_EARLY_DIGEST),
            },
        )
        self.assertEqual(
            self.mod.resolve_candidate(base_ref, runner=ok_runner),
            f"{repo}@{PREV_DAY_EARLY_DIGEST}",
        )

        # Rate limit / auth / 5xx fails closed instead of silently degrading.
        err_runner = FakeRunner(
            tags=["testing-20261206-deadbee", "testing-20261205-1111111"],
            configs=configs,
            statuses={
                "deadbee": (1, "gh: API rate limit exceeded (HTTP 403)"),
                "1111111": promoted_statuses("utah", PREV_DAY_EARLY_DIGEST),
            },
        )
        with self.assertRaisesRegex(self.mod.CandidateError, "HTTP 403"):
            self.mod.resolve_candidate(base_ref, runner=err_runner)

    def test_rejects_invalid_base_ref_or_no_older_promoted_candidate(self):
        for bad in (
            "ghcr.io/projectbluefin/utah:stable",
            "ghcr.io/ublue-os/utah@" + BASE_DIGEST,
            "ghcr.io/projectbluefin/utah@sha256:short",
        ):
            with self.subTest(bad=bad), self.assertRaises(self.mod.CandidateError):
                self.mod.resolve_candidate(bad, runner=lambda *a, **k: None)

        repo = "ghcr.io/projectbluefin/utah"
        base_ref = f"{repo}@{BASE_DIGEST}"
        empty_runner = FakeRunner(
            tags=["testing-20261207-22ee0fb"],
            configs={base_ref: oci_config("2026-12-07T01:53:08Z", "testing-20261207-22ee0fb")},
            statuses={"22ee0fb": promoted_statuses("utah", BASE_DIGEST)},
        )
        with self.assertRaisesRegex(self.mod.CandidateError, "no E2E-promoted"):
            self.mod.resolve_candidate(base_ref, runner=empty_runner)

    def test_ignores_failed_pending_or_non_digest_statuses_for_promotion(self):
        # A failed, pending, or missing-state E2E status, or a description that
        # is not a sha256 digest, is not promotion evidence even when complete.
        repo = "ghcr.io/projectbluefin/utah"
        base_ref = f"{repo}@{BASE_DIGEST}"

        def rows(state, description, *, omit_state=False):
            result = []
            for ctx in ("e2e/post-testing", "e2e/testsuite"):
                row = {
                    "context": f"{ctx}/utah",
                    "description": description,
                    "creator": "github-actions[bot]",
                }
                if not omit_state:
                    row["state"] = state
                result.append(json.dumps(row))
            return "\n".join(result)

        for label, bad_status in (
            ("failure state", rows("failure", PREV_DAY_LATE_DIGEST)),
            ("pending state", rows("pending", PREV_DAY_LATE_DIGEST)),
            ("error state", rows("error", PREV_DAY_LATE_DIGEST)),
            ("missing state", rows(None, PREV_DAY_LATE_DIGEST, omit_state=True)),
            ("non-digest description", rows("success", "E2E passed")),
            ("short digest description", rows("success", "sha256:deadbeef")),
            ("null description", rows("success", None)),
            ("non-string description", rows("success", 123)),
        ):
            with self.subTest(case=label):
                runner = FakeRunner(
                    tags=["testing-20261206-aaaaaaa", "testing-20261205-bbbbbbb"],
                    configs={
                        base_ref: oci_config("2026-12-07T01:00:00Z", "testing-20261207-22ee0fb"),
                        f"{repo}@{PREV_DAY_LATE_DIGEST}": oci_config(
                            "2026-12-06T12:00:00Z", "testing-20261206-aaaaaaa"
                        ),
                        f"{repo}@{PREV_DAY_EARLY_DIGEST}": oci_config(
                            "2026-12-05T12:00:00Z", "testing-20261205-bbbbbbb"
                        ),
                    },
                    statuses={
                        "aaaaaaa": bad_status,
                        "bbbbbbb": promoted_statuses("utah", PREV_DAY_EARLY_DIGEST),
                    },
                )
                self.assertEqual(
                    self.mod.resolve_candidate(base_ref, runner=runner),
                    f"{repo}@{PREV_DAY_EARLY_DIGEST}",
                )

    def test_creator_login_accepts_raw_api_creator_object(self):
        # Raw GitHub status rows carry creator as an object, not a login string.
        statuses = [
            {
                "context": f"{ctx}/utah",
                "state": "success",
                "description": PREV_DAY_LATE_DIGEST,
                "creator": {"login": "github-actions[bot]"},
            }
            for ctx in ("e2e/post-testing", "e2e/testsuite")
        ]
        self.assertEqual(
            self.mod.promoted_digest_for_commit(statuses, "utah"), PREV_DAY_LATE_DIGEST
        )
        for creator in ({"login": "someone-else"}, {"login": None}, {}, None, 42):
            with self.subTest(creator=creator):
                for row in statuses:
                    row["creator"] = creator
                self.assertIsNone(self.mod.promoted_digest_for_commit(statuses, "utah"))

    def test_parse_created_rejects_missing_unparseable_or_naive_timestamps(self):
        for raw, pattern in (
            ("", "missing or invalid"),
            ("   ", "missing or invalid"),
            (None, "missing or invalid"),
            (123, "missing or invalid"),
            ("yesterday", "unparseable"),
            ("2026-12-06T12:00:00", "lacks timezone"),
        ):
            with self.subTest(raw=raw), self.assertRaisesRegex(self.mod.CandidateError, pattern):
                self.mod.parse_created(raw)
        self.assertEqual(
            self.mod.parse_created("2026-12-06T13:00:00+01:00").isoformat(),
            "2026-12-06T12:00:00+00:00",
        )

        repo = "ghcr.io/projectbluefin/utah"
        base_ref = f"{repo}@{BASE_DIGEST}"
        runner = FakeRunner(
            tags=["testing-20261206-b8ed90a"],
            configs={base_ref: json.dumps({"config": {"Labels": {}}})},
            statuses={},
        )
        with self.assertRaisesRegex(self.mod.CandidateError, "missing or invalid"):
            self.mod.resolve_candidate(base_ref, runner=runner)

    def test_fails_closed_on_registry_errors_instead_of_skipping(self):
        repo = "ghcr.io/projectbluefin/utah"
        base_ref = f"{repo}@{BASE_DIGEST}"
        cand_late_ref = f"{repo}@{PREV_DAY_LATE_DIGEST}"
        cand_early_ref = f"{repo}@{PREV_DAY_EARLY_DIGEST}"
        base_cfg = oci_config("2026-12-07T01:00:00Z", "testing-20261207-22ee0fb")
        early_cfg = oci_config("2026-12-05T12:00:00Z", "testing-20261205-bbbbbbb")

        def runner_for(*, inspect_map=None, inspect_default=None, list_tags=None):
            def run(cmd, *, capture_output=True, text=True, check=False):
                cmd = [str(c) for c in cmd]
                if cmd[:2] == ["skopeo", "inspect"]:
                    ref = cmd[-1].removeprefix("docker://")
                    if inspect_map and ref in inspect_map:
                        return subprocess.CompletedProcess(cmd, *inspect_map[ref])
                    if inspect_default is not None:
                        return subprocess.CompletedProcess(cmd, *inspect_default)
                    raise AssertionError(f"unexpected inspect ref: {ref!r}")
                if cmd[:2] == ["skopeo", "list-tags"]:
                    return subprocess.CompletedProcess(cmd, *list_tags)
                if cmd[:2] == ["gh", "api"]:
                    path = cmd[2]
                    sha = path.split("/commits/", 1)[1].split("/statuses", 1)[0]
                    payload = {
                        "aaaaaaa": promoted_statuses("utah", PREV_DAY_LATE_DIGEST),
                        "bbbbbbb": promoted_statuses("utah", PREV_DAY_EARLY_DIGEST),
                    }.get(sha, "")
                    return subprocess.CompletedProcess(cmd, 0, payload, "")
                if cmd[0] == "bash" and cmd[1].endswith("verify-image-signature.sh"):
                    return subprocess.CompletedProcess(cmd, 0, cmd[2] + "\n", "")
                raise AssertionError(f"unexpected command: {cmd!r}")

            return run

        for label, runner, pattern in (
            (
                "baseline absent",
                runner_for(inspect_default=(1, "", "manifest unknown")),
                "baseline manifest not found",
            ),
            (
                "baseline inspect outage",
                runner_for(inspect_default=(1, "", "received unexpected HTTP status: 503")),
                "skopeo inspect --config failed",
            ),
            (
                "candidate inspect outage does not skip to older candidate",
                runner_for(
                    inspect_map={
                        base_ref: (0, base_cfg, ""),
                        cand_late_ref: (1, "", "received unexpected HTTP status: 503"),
                        cand_early_ref: (0, early_cfg, ""),
                    },
                    list_tags=(0, json.dumps({"Tags": ["testing-20261206-aaaaaaa", "testing-20261205-bbbbbbb"]}), ""),
                ),
                "skopeo inspect --config failed",
            ),
            (
                "inspect not JSON",
                runner_for(inspect_default=(0, "<html>", "")),
                "not valid JSON",
            ),
            (
                "inspect not object",
                runner_for(inspect_default=(0, "[]", "")),
                "not an object",
            ),
            (
                "candidate inspect not JSON",
                runner_for(
                    inspect_map={
                        base_ref: (0, base_cfg, ""),
                        cand_late_ref: (0, "<html>", ""),
                    },
                    list_tags=(0, json.dumps({"Tags": ["testing-20261206-aaaaaaa"]}), ""),
                ),
                "not valid JSON",
            ),
            (
                "list-tags outage",
                runner_for(
                    inspect_default=(0, base_cfg, ""),
                    list_tags=(1, "", "unauthorized"),
                ),
                "list-tags failed",
            ),
            (
                "list-tags not JSON",
                runner_for(
                    inspect_default=(0, base_cfg, ""),
                    list_tags=(0, "oops", ""),
                ),
                "not JSON",
            ),
        ):
            with self.subTest(case=label), self.assertRaisesRegex(self.mod.CandidateError, pattern):
                self.mod.resolve_candidate(base_ref, runner=runner)

        # Candidate "name unknown" is treated as absent and skips to older candidate;
        # non-string tag entries in list-tags are ignored cleanly.
        fallback_runner = runner_for(
            inspect_map={
                base_ref: (0, base_cfg, ""),
                cand_late_ref: (1, "", "name unknown"),
                cand_early_ref: (0, early_cfg, ""),
            },
            list_tags=(
                0,
                json.dumps({"Tags": [None, 123, "testing-20261206-aaaaaaa", "testing-20261205-bbbbbbb"]}),
                "",
            ),
        )
        self.assertEqual(
            self.mod.resolve_candidate(base_ref, runner=fallback_runner),
            cand_early_ref,
        )

    def test_skips_blank_or_non_dict_jsonl_lines_and_fails_closed_on_malformed_status_output(self):
        repo = "ghcr.io/projectbluefin/utah"
        base_ref = f"{repo}@{BASE_DIGEST}"
        configs = {
            base_ref: oci_config("2026-12-07T01:00:00Z", "testing-20261207-22ee0fb"),
            f"{repo}@{PREV_DAY_LATE_DIGEST}": oci_config(
                "2026-12-06T12:00:00Z", "testing-20261206-aaaaaaa"
            ),
        }

        ok_runner = FakeRunner(
            tags=["testing-20261206-aaaaaaa"],
            configs=configs,
            statuses={
                "aaaaaaa": "\nnull\n" + promoted_statuses("utah", PREV_DAY_LATE_DIGEST) + "\n\n",
            },
        )
        self.assertEqual(
            self.mod.resolve_candidate(base_ref, runner=ok_runner),
            f"{repo}@{PREV_DAY_LATE_DIGEST}",
        )

        bad_runner = FakeRunner(
            tags=["testing-20261206-aaaaaaa"],
            configs=configs,
            statuses={"aaaaaaa": "\n" + promoted_statuses("utah", PREV_DAY_LATE_DIGEST) + "\nnot json\n"},
        )
        with self.assertRaisesRegex(self.mod.CandidateError, "not JSONL"):
            self.mod.resolve_candidate(base_ref, runner=bad_runner)

    def test_main_returns_1_with_empty_stdout_on_error_and_0_on_success(self):
        stderr = io.StringIO()
        stdout = io.StringIO()
        with contextlib.redirect_stderr(stderr), contextlib.redirect_stdout(stdout):
            rc = self.mod.main(["ghcr.io/projectbluefin/utah:stable"])
        self.assertEqual(rc, 1)
        self.assertEqual(stdout.getvalue(), "")
        self.assertIn("ERROR: base_ref must be", stderr.getvalue())

        repo = "ghcr.io/projectbluefin/utah"
        base_ref = f"{repo}@{BASE_DIGEST}"
        cand_ref = f"{repo}@{PREV_DAY_LATE_DIGEST}"
        runner = FakeRunner(
            tags=["testing-20261206-b8ed90a"],
            configs={
                base_ref: oci_config("2026-12-07T01:53:08Z", "testing-20261207-22ee0fb"),
                cand_ref: oci_config("2026-12-06T22:35:44Z", "testing-20261206-b8ed90a"),
            },
            statuses={"b8ed90a": promoted_statuses("utah", PREV_DAY_LATE_DIGEST)},
        )
        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            mock.patch.dict(self.mod.resolve_candidate.__kwdefaults__, {"runner": runner}),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            rc = self.mod.main([base_ref])
        self.assertEqual(rc, 0, stderr.getvalue())
        self.assertEqual(stdout.getvalue(), cand_ref + "\n")

        proc = subprocess.run(
            [sys.executable, str(SCRIPT), "ghcr.io/projectbluefin/utah:stable"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stdout, "")
        self.assertIn("ERROR: base_ref must be", proc.stderr)

    def test_cli_prints_only_verified_candidate_ref_on_stdout(self):
        repo = "ghcr.io/projectbluefin/utah"
        base_ref = f"{repo}@{BASE_DIGEST}"
        cand_ref = f"{repo}@{PREV_DAY_LATE_DIGEST}"
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            bin_dir = tmp_path / "bin"
            bin_dir.mkdir()

            (bin_dir / "skopeo").write_text(
                "#!/usr/bin/env bash\n"
                'if [[ "$1" == "list-tags" ]]; then\n'
                '  printf \'{"Tags":["testing-20261208-f496901","testing-20261206-b8ed90a"]}\\n\'\n'
                "  exit 0\n"
                "fi\n"
                'case "${*: -1}" in\n'
                f'  *"{BASE_DIGEST}") printf \'%s\\n\' \'{oci_config("2026-12-07T01:53:08Z", "testing-20261207-22ee0fb")}\' ;;\n'
                f'  *"{PREV_DAY_LATE_DIGEST}") printf \'%s\\n\' \'{oci_config("2026-12-06T22:35:44Z", "testing-20261206-b8ed90a")}\' ;;\n'
                "  *) echo 'manifest unknown' >&2; exit 1 ;;\n"
                "esac\n"
            )
            statuses_payload = promoted_statuses("utah", PREV_DAY_LATE_DIGEST)
            (tmp_path / "b8ed90a.jsonl").write_text(statuses_payload + "\n")
            (bin_dir / "gh").write_text(
                "#!/usr/bin/env bash\n"
                f'[[ "$2" == *"/b8ed90a/"* ]] && cat "{tmp_path / "b8ed90a.jsonl"}" || true\n'
            )
            verify = tmp_path / "verify.sh"
            verify.write_text('#!/usr/bin/env bash\necho "==> OK" >&2\necho "$1"\n')
            for tool in (bin_dir / "skopeo", bin_dir / "gh", verify):
                tool.chmod(0o755)

            env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}
            proc = subprocess.run(
                [sys.executable, str(SCRIPT), "--verify-script", str(verify), base_ref],
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout, cand_ref + "\n")


if __name__ == "__main__":
    unittest.main()
