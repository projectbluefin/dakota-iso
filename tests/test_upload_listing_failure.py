"""A failed bucket listing must stop the R2 upload before latest is touched (#670).

Each test runs the real upload ``run`` block against a fake R2 bucket (a
directory) through stub ``rclone``/``sudo``.
"""

import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github/workflows"

# Fails the first ``lsf`` only, so a step that swallows the error carries on.
RCLONE = r"""#!/usr/bin/env bash
set -euo pipefail
p() { if [[ $1 == R2:testing/* ]]; then echo "$BUCKET/${1#R2:testing/}"; else echo "$1"; fi; }
args=(); for a in "$@"; do [[ $a == --* || $a == INFO ]] || args+=("$a"); done
case "${args[0]}" in
  lsf)
    if [[ $FAIL_FIRST_LSF == true && ! -e $LSF_SEEN ]]; then
      touch "$LSF_SEEN"
      echo "listing failed" >&2
      exit 1
    fi
    ls -1 "$BUCKET" ;;
  copyto) cp "$(p "${args[1]}")" "$(p "${args[2]}")" ;;
  deletefile) rm "$(p "${args[1]}")" ;;
  *) echo "unexpected rclone call: $*" >&2; exit 2 ;;
esac
"""

# workflow file, job, upload step, latest object, first backup of it
CASES = [
    ("build-iso.yml", "build-and-publish", "Upload ISO to Cloudflare R2",
     "dakota-live-latest.iso", "dakota-live-backup-1.iso"),
    ("build-iso-utah.yml", "build-and-publish", "Upload ISO to Cloudflare R2",
     "utah-live-latest.iso", "utah-live-backup-1.iso"),
    ("publish-utah-installer.yml", "publish", "Upload to Cloudflare R2",
     "utah-installer-latest.raw.xz", "utah-installer-backup-1.raw.xz"),
]


def _upload(tmp_path, workflow, job, step_name, latest, fail_listing):
    """Run the upload step the way Actions does; return the result and bucket."""
    wf = yaml.safe_load((WORKFLOWS / workflow).read_text())
    step = next(s for s in wf["jobs"][job]["steps"] if s.get("name") == step_name)
    # With no shell configured, Actions runs the block as ``bash -e <file>``.
    for scope in (wf, wf["jobs"][job]):
        assert "shell" not in scope.get("defaults", {}).get("run", {})
    assert "shell" not in step

    work = tmp_path / "work"
    work.mkdir()
    bucket = tmp_path / "r2"
    bucket.mkdir()
    (bucket / latest).write_bytes(b"old")
    checksum = f"{latest}-CHECKSUM"
    for name in (latest, checksum, f"{checksum}.sigstore.json",
                 f"{checksum}.sig", f"{checksum}.pem",
                 "utah-installer-latest.iso", "utah-installer-latest.iso-CHECKSUM",
                 "utah-installer-latest.iso-CHECKSUM.sigstore.json"):
        (work / name).write_bytes(b"new")

    expressions = {
        "steps.iso.outputs.path": str(work / latest),
        "steps.iso.outputs.latest_name": latest,
        "steps.checksum.outputs.latest_path": str(work / checksum),
        "matrix.iso_name": "utah-live",
    }
    script = tmp_path / "step.sh"
    script.write_text(re.sub(r"\$\{\{\s*(.*?)\s*\}\}",
                             lambda m: expressions[m.group(1)], step["run"]))

    bindir = tmp_path / "bin"
    bindir.mkdir()
    for tool, body in {"rclone": RCLONE, "sudo": "#!/bin/sh\nexit 0\n"}.items():
        (bindir / tool).write_text(body)
        (bindir / tool).chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "BUCKET": str(bucket),
        "FAIL_FIRST_LSF": "true" if fail_listing else "false",
        "LSF_SEEN": str(tmp_path / "lsf-seen"),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"),
        # Job-level env of publish-utah-installer.yml.
        "WORK": str(work),
        "LATEST_NAME": "utah-installer-latest.raw.xz",
        "ISO_NAME": "utah-installer-latest.iso",
        "ISO": "true",
        "BASE": "utah-installer",
    }
    result = subprocess.run(["bash", "-e", str(script)], cwd=work, env=env,
                            capture_output=True, text=True, timeout=30)
    return result, bucket


@pytest.mark.parametrize("workflow,job,step_name,latest,backup", CASES)
def test_failed_listing_stops_before_latest_is_overwritten(
        tmp_path, workflow, job, step_name, latest, backup):
    r, bucket = _upload(tmp_path, workflow, job, step_name, latest, fail_listing=True)
    assert "listing failed" in r.stderr
    assert r.returncode != 0, r.stdout + r.stderr
    assert (bucket / latest).read_bytes() == b"old"
    assert [p.name for p in bucket.iterdir()] == [latest]


@pytest.mark.parametrize("workflow,job,step_name,latest,backup", CASES)
def test_working_listing_backs_up_then_updates_latest(
        tmp_path, workflow, job, step_name, latest, backup):
    r, bucket = _upload(tmp_path, workflow, job, step_name, latest, fail_listing=False)
    assert r.returncode == 0, r.stdout + r.stderr
    assert (bucket / backup).read_bytes() == b"old"
    assert (bucket / latest).read_bytes() == b"new"
