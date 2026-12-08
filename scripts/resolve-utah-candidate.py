#!/usr/bin/env python3
"""Resolve the E2E-promoted, signature-verified `bootc switch` candidate for Utah.

`utah-image-installer.yml` (called by `publish-utah-installer.yml` on the
signature-verified `utah:stable` digest, and run directly on pull requests and
dispatches) drives `image-installer/utah/iso/raw/raw_e2e.py`, which installs the
baseline image, runs `bootc switch` to `--candidate`, and then `bootc rollback`.

`raw_e2e.py` assumes `--candidate` is an older image than the baseline ("an
older image cannot meet this checkout's rules"), while `flatpak-preinstall.service`
on the switched boot removes any preinstalled Flatpak whose `.preinstall` file
was dropped in a newer image. Picking the newest raw `testing-YYYYMMDD-<sha>`
tag on GHCR (#517, run 47992058917) violated both invariants: it selected an
unpromoted build newer than `utah:stable` where `BudsLink.preinstall` had been
removed (projectbluefin/utah#1951, #1955), causing `flatpak-preinstall.service`
to uninstall `io.github.maniacx.BudsLink` during `bootc switch` and fail all
three E2E legs.

This script selects the chronologically newest `testing-YYYYMMDD-<sha>` digest
that:
  1. differs from the baseline digest;
  2. carries green `e2e/post-testing/<image>` and `e2e/testsuite/<image>` commit
     statuses recorded by `github-actions[bot]` on `projectbluefin/utah` for
     that exact digest (Utah's promotion ratchet evidence);
  3. has an OCI `.created` timestamp strictly older than the baseline image; and
  4. passes `scripts/verify-image-signature.sh`.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_VERIFY_SCRIPT = REPO_ROOT / "scripts" / "verify-image-signature.sh"
DEFAULT_UTAH_REPO = "projectbluefin/utah"

BASE_REF_RE = re.compile(
    r"^(?P<repo>ghcr\.io/projectbluefin/(?P<image>[a-z0-9-]+))@(?P<digest>sha256:[0-9a-f]{64})$"
)
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
VERSION_TAG_RE = re.compile(r"^testing-(?P<date>\d{8})-(?P<sha>[0-9a-f]{7,40})$")
VERSION_LABEL = "org.opencontainers.image.version"
POST_TESTING_CONTEXT = "e2e/post-testing"
TESTSUITE_CONTEXT = "e2e/testsuite"
ACTIONS_BOT = "github-actions[bot]"


class CandidateError(Exception):
    """Raised when no valid, promoted, older switch candidate can be resolved."""


def parse_created(raw: str) -> datetime:
    """Parse an OCI RFC3339 `.created` timestamp into a UTC-aware datetime."""
    if not isinstance(raw, str) or not raw.strip():
        raise CandidateError(f"missing or invalid OCI created timestamp: {raw!r}")
    try:
        dt = datetime.fromisoformat(raw.strip())
    except ValueError as exc:
        raise CandidateError(f"unparseable OCI created timestamp {raw!r}: {exc}") from exc
    if dt.tzinfo is None:
        raise CandidateError(f"OCI created timestamp lacks timezone: {raw!r}")
    return dt.astimezone(timezone.utc)


def _creator_login(creator: object) -> str:
    if isinstance(creator, str):
        return creator
    if isinstance(creator, dict):
        login = creator.get("login")
        return login if isinstance(login, str) else ""
    return ""


def promoted_digest_for_commit(statuses: list[dict], image: str) -> str | None:
    """Return the digest promoted by Utah's E2E gate on this commit, or None."""
    post_context = f"{POST_TESTING_CONTEXT}/{image}"
    suite_context = f"{TESTSUITE_CONTEXT}/{image}"
    post_digests: list[str] = []
    suite_digests: set[str] = set()

    for status in statuses:
        if status.get("state") != "success":
            continue
        if _creator_login(status.get("creator")) != ACTIONS_BOT:
            continue
        desc = status.get("description") or ""
        if not isinstance(desc, str) or not DIGEST_RE.fullmatch(desc):
            continue
        ctx = status.get("context")
        if ctx == post_context and desc not in post_digests:
            post_digests.append(desc)
        elif ctx == suite_context:
            suite_digests.add(desc)

    for digest in post_digests:
        if digest in suite_digests:
            return digest
    return None


def _inspect_config(ref: str, runner) -> dict | None:
    """Return parsed OCI config JSON for `ref`, or None if absent from registry."""
    res = runner(
        [
            "skopeo",
            "inspect",
            "--config",
            "--override-os",
            "linux",
            "--override-arch",
            "amd64",
            f"docker://{ref}",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode == 0:
        try:
            data = json.loads(res.stdout)
        except ValueError as exc:
            raise CandidateError(f"{ref}: OCI config is not valid JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise CandidateError(f"{ref}: OCI config JSON is not an object")
        return data
    stderr = (res.stderr or "").lower()
    if "manifest unknown" in stderr or "name unknown" in stderr:
        return None
    raise CandidateError(f"{ref}: skopeo inspect --config failed: {(res.stderr or '').strip()}")


def _commit_statuses(utah_repo: str, sha_prefix: str, runner) -> list[dict] | None:
    """Return status dicts for `sha_prefix`, or None if commit is not found (404/422)."""
    res = runner(
        [
            "gh",
            "api",
            f"repos/{utah_repo}/commits/{sha_prefix}/statuses",
            "--paginate",
            "--jq",
            ".[] | {context, state, description, creator: .creator.login}",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        combined = f"{res.stdout or ''} {res.stderr or ''}".lower()
        if (
            "http 404" in combined
            or "http 422" in combined
            or "no commit found" in combined
            or "not found" in combined
        ):
            print(
                f"note: skipping commit {sha_prefix} ({(res.stderr or '').strip()})",
                file=sys.stderr,
            )
            return None
        raise CandidateError(
            f"gh api statuses for {utah_repo}@{sha_prefix} failed: {(res.stderr or '').strip()}"
        )
    rows: list[dict] = []
    for line in (res.stdout or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line)
        except ValueError as exc:
            raise CandidateError(
                f"statuses for {utah_repo}@{sha_prefix} are not JSONL: {exc}"
            ) from exc
        if isinstance(parsed, dict):
            rows.append(parsed)
    return rows


def resolve_candidate(
    base_ref: str,
    *,
    runner=subprocess.run,
    utah_repo: str = DEFAULT_UTAH_REPO,
    verify_script: Path = DEFAULT_VERIFY_SCRIPT,
) -> str:
    """Resolve an E2E-promoted, cosign-verified digest strictly older than `base_ref`."""
    match = BASE_REF_RE.fullmatch(base_ref.strip())
    if not match:
        raise CandidateError(
            f"base_ref must be ghcr.io/projectbluefin/<image>@sha256:<64-hex>, got {base_ref!r}"
        )
    repo = match.group("repo")
    image = match.group("image")
    base_digest = match.group("digest")

    base_cfg = _inspect_config(f"{repo}@{base_digest}", runner)
    if base_cfg is None:
        raise CandidateError(f"{base_ref}: baseline manifest not found in registry")
    base_created = parse_created(base_cfg.get("created", ""))
    labels = (base_cfg.get("config") or {}).get("Labels") or {}
    version = labels.get(VERSION_LABEL, "") if isinstance(labels, dict) else ""
    created_date = base_created.strftime("%Y%m%d")
    ver_match = VERSION_TAG_RE.fullmatch(version)
    max_date = max(ver_match.group("date"), created_date) if ver_match else created_date

    list_res = runner(
        ["skopeo", "list-tags", f"docker://{repo}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if list_res.returncode != 0:
        raise CandidateError(
            f"{repo}: skopeo list-tags failed: {(list_res.stderr or '').strip()}"
        )
    try:
        tags = (json.loads(list_res.stdout) or {}).get("Tags") or []
    except ValueError as exc:
        raise CandidateError(f"{repo}: skopeo list-tags output is not JSON: {exc}") from exc

    by_date: dict[str, list[tuple[str, str]]] = {}
    for tag in tags:
        if not isinstance(tag, str):
            continue
        tag_match = VERSION_TAG_RE.fullmatch(tag)
        if not tag_match:
            continue
        tag_date = tag_match.group("date")
        if tag_date > max_date:
            continue
        by_date.setdefault(tag_date, []).append((tag, tag_match.group("sha")))

    seen_digests: set[str] = {base_digest}
    for tag_date in sorted(by_date, reverse=True):
        day_candidates: list[tuple[datetime, str, str]] = []
        for tag, sha_prefix in by_date[tag_date]:
            statuses = _commit_statuses(utah_repo, sha_prefix, runner)
            if not statuses:
                continue
            cand_digest = promoted_digest_for_commit(statuses, image)
            if not cand_digest or cand_digest in seen_digests:
                continue
            seen_digests.add(cand_digest)

            cand_ref = f"{repo}@{cand_digest}"
            cand_cfg = _inspect_config(cand_ref, runner)
            if cand_cfg is None:
                print(
                    f"note: skipping promoted {tag} ({cand_digest}): manifest absent on GHCR",
                    file=sys.stderr,
                )
                continue
            cand_created = parse_created(cand_cfg.get("created", ""))
            if cand_created >= base_created:
                continue
            day_candidates.append((cand_created, tag, cand_digest))

        day_candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
        for cand_created, tag, cand_digest in day_candidates:
            cand_ref = f"{repo}@{cand_digest}"
            verify_res = runner(
                ["bash", str(verify_script), cand_ref],
                capture_output=True,
                text=True,
                check=False,
            )
            if verify_res.returncode == 0 and (verify_res.stdout or "").strip() == cand_ref:
                print(
                    f"==> Selected candidate {tag} ({cand_ref}, created {cand_created.isoformat()}) "
                    f"older than baseline ({base_created.isoformat()})",
                    file=sys.stderr,
                )
                return cand_ref
            print(
                f"note: skipping promoted {tag} ({cand_ref}): signature verification failed: "
                f"{(verify_res.stderr or '').strip()}",
                file=sys.stderr,
            )

    raise CandidateError(
        f"no E2E-promoted, signature-verified candidate digest older than {base_ref}"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "base_ref",
        help="Digest-pinned baseline image reference (ghcr.io/projectbluefin/<image>@sha256:...)",
    )
    parser.add_argument(
        "--utah-repo",
        default=DEFAULT_UTAH_REPO,
        help=f"GitHub owner/repo carrying Utah E2E commit statuses (default: {DEFAULT_UTAH_REPO})",
    )
    parser.add_argument(
        "--verify-script",
        type=Path,
        default=DEFAULT_VERIFY_SCRIPT,
        help="Path to verify-image-signature.sh",
    )
    args = parser.parse_args(argv)
    try:
        candidate = resolve_candidate(
            args.base_ref,
            utah_repo=args.utah_repo,
            verify_script=args.verify_script,
        )
    except CandidateError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    print(candidate)
    return 0


if __name__ == "__main__":
    sys.exit(main())
