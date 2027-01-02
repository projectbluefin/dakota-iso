"""Regression tests for signature handling in ``promote-release.yml`` (#383).

The build workflows sign ``*-live-latest.iso-CHECKSUM`` with keyless cosign. A
named release must carry that signature and keep the signed checksum
byte-identical, or users cannot verify it. These tests run the real ``run``
blocks against a fake R2 bucket (a directory) through stub ``rclone``/``cosign``.
"""

import hashlib
import os
import subprocess
from pathlib import Path

import pytest
import yaml

WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/promote-release.yml"
SRC = "dakota-live-latest.iso"
DST = "dakota-live-alpha6.iso"
SUM = hashlib.sha256(b"iso").hexdigest()

RCLONE = r"""#!/usr/bin/env bash
set -euo pipefail
B="$BUCKET"; p() { echo "$B/${1#R2:testing/}"; }
args=(); for a in "$@"; do [[ $a == --* || $a == INFO ]] || args+=("$a"); done
case "${args[0]}" in
  lsf) [[ -z "${LSF_FAIL:-}" ]] || exit 1; ls -1 "$B" ;;
  copyto) src="${args[1]}"; [[ $src == R2:* ]] && src="$(p "$src")"; cp "$src" "$(p "${args[2]}")" ;;
  cat) cat "$(p "${args[1]}")" ;;
  size) printf '{"count":1,"bytes":%s}\n' "$(stat -c%s "$(p "${args[1]}")")" ;;
esac
"""


def _steps():
    wf = yaml.safe_load(WORKFLOW.read_text())
    return {s["name"]: s for s in wf["jobs"]["promote"]["steps"]}


def _run(tmp_path, name, bucket, extra_env=None):
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    for tool, body in {
        "rclone": RCLONE,
        "sudo": "#!/bin/sh\nexit 0\n",
        "cosign": '#!/bin/sh\necho "$@" >> "$COSIGN_LOG"\nexit "${COSIGN_EXIT:-0}"\n',
    }.items():
        (bindir / tool).write_text(body)
        (bindir / tool).chmod(0o755)
    env = {
        **os.environ,
        "RUNNER_TEMP": str(tmp_path),
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "BUCKET": str(bucket),
        "SRC": SRC,
        "DST": DST,
        "OVERWRITE": "false",
        "SIGNER_RE": r"build-iso\.yml",
        "COSIGN_LOG": str(tmp_path / "cosign.log"),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"),
        **(extra_env or {}),
    }
    return subprocess.run(["bash", "-c", _steps()[name]["run"]], env=env,
                          capture_output=True, text=True)


def _bucket(tmp_path, with_bundle=True):
    b = tmp_path / "r2"
    b.mkdir()
    (b / SRC).write_bytes(b"iso")
    (b / f"{SRC}-CHECKSUM").write_text(f"{SUM}  dakota-live-20261122-abc1234.iso\n")
    if with_bundle:
        (b / f"{SRC}-CHECKSUM.sigstore.json").write_text("{}")
    (b / f"{SRC}-CHECKSUM.pem").write_text("pem")
    return b


def test_promotion_copies_signature_and_keeps_signed_checksum(tmp_path):
    b = _bucket(tmp_path)
    r = _run(tmp_path, "Promote objects on R2", b)
    assert r.returncode == 0, r.stderr
    r = _run(tmp_path, "Verify promoted pair", b)
    assert r.returncode == 0, r.stderr

    assert (b / f"{DST}-CHECKSUM.sigstore.json").read_text() == "{}"
    assert (b / f"{DST}-CHECKSUM.pem").exists()
    assert not (b / f"{DST}-CHECKSUM.sig").exists()
    assert (b / f"{DST}-CHECKSUM").read_bytes() == (b / f"{SRC}-CHECKSUM").read_bytes()
    assert (b / f"{DST}-SHA256SUMS").read_text() == f"{SUM}  {DST}\n"

    log = (tmp_path / "cosign.log").read_text()
    assert "verify-blob" in log
    assert f"{tmp_path}/promote-release." in log
    assert not list(tmp_path.glob("promote-release.*"))
    assert r"workflows/build-iso\.yml@refs/heads/main$" in log


def test_promotion_refuses_unsigned_source(tmp_path):
    b = _bucket(tmp_path, with_bundle=False)
    r = _run(tmp_path, "Promote objects on R2", b)
    assert r.returncode != 0
    assert "sigstore.json not found" in r.stdout + r.stderr
    assert not (b / DST).exists()


def test_promotion_rejects_iso_that_differs_from_signed_checksum(tmp_path):
    b = _bucket(tmp_path)
    r = _run(tmp_path, "Promote objects on R2", b)
    assert r.returncode == 0, r.stderr
    (b / DST).write_bytes(b"old")  # same size, different bytes
    r = _run(tmp_path, "Verify promoted pair", b)
    assert r.returncode != 0
    assert "does not match its signed checksum" in r.stdout + r.stderr
    assert not (b / f"{DST}-SHA256SUMS").exists()


def _validate(tmp_path, name, variant="dakota"):
    out = tmp_path / "github_output"
    out.touch()
    r = _run(tmp_path, "Validate release name", tmp_path, {
        "VARIANT": variant, "RELEASE_NAME": name, "GITHUB_OUTPUT": str(out)})
    return r, out.read_text()


@pytest.mark.parametrize("name", ["latest", "backup-1", "backup-12"])
def test_release_name_refuses_ci_managed_pointers(tmp_path, name):
    r, out = _validate(tmp_path, name)
    assert r.returncode != 0
    assert "CI-managed pointer" in r.stdout
    assert out == ""


@pytest.mark.parametrize("name", ["", "Alpha6", "../alpha6", "alpha 6", "alpha6-", "-alpha6"])
def test_release_name_refuses_malformed_names(tmp_path, name):
    r, out = _validate(tmp_path, name)
    assert r.returncode != 0
    assert "must be lowercase alphanumeric" in r.stdout
    assert out == ""


@pytest.mark.parametrize("variant, signer", [
    ("dakota", r"build-iso\.yml"),
    ("utah", r"build-iso-utah\.yml"),
])
def test_release_name_maps_variant_to_objects_and_signer(tmp_path, variant, signer):
    r, out = _validate(tmp_path, "alpha6", variant)
    assert r.returncode == 0, r.stderr
    assert out.splitlines() == [
        f"src={variant}-live-latest.iso",
        f"dst={variant}-live-alpha6.iso",
        f"signer_re={signer}",
    ]


def test_release_name_refuses_variant_without_a_known_signer(tmp_path):
    r, _ = _validate(tmp_path, "alpha6", "bluefin")
    assert r.returncode != 0
    assert "no signing workflow known" in r.stdout


@pytest.mark.parametrize("suffix", ["", "-CHECKSUM"])
def test_promotion_refuses_incomplete_source(tmp_path, suffix):
    b = _bucket(tmp_path)
    (b / f"{SRC}{suffix}").unlink()
    r = _run(tmp_path, "Promote objects on R2", b)
    assert r.returncode != 0
    assert f"{SRC}{suffix} not found" in r.stdout
    assert not list(b.glob(f"{DST}*"))


def test_promotion_keeps_existing_release_unless_overwrite_is_set(tmp_path):
    b = _bucket(tmp_path)
    (b / DST).write_bytes(b"published")

    r = _run(tmp_path, "Promote objects on R2", b)
    assert r.returncode != 0
    assert "already exists" in r.stdout
    assert (b / DST).read_bytes() == b"published"
    assert not (b / f"{DST}-CHECKSUM").exists()

    r = _run(tmp_path, "Promote objects on R2", b, {"OVERWRITE": "true"})
    assert r.returncode == 0, r.stderr
    assert (b / DST).read_bytes() == b"iso"


def test_promotion_stops_when_the_bucket_cannot_be_listed(tmp_path):
    b = _bucket(tmp_path)
    (b / DST).write_bytes(b"published")
    r = _run(tmp_path, "Promote objects on R2", b, {"LSF_FAIL": "1"})
    assert r.returncode != 0
    # The listing failure itself must stop the step, not a later "not found".
    assert "::error::" not in r.stdout
    assert (b / DST).read_bytes() == b"published"


def test_promotion_rejects_checksum_with_bad_signature(tmp_path):
    b = _bucket(tmp_path)
    r = _run(tmp_path, "Promote objects on R2", b)
    assert r.returncode == 0, r.stderr
    r = _run(tmp_path, "Verify promoted pair", b, {"COSIGN_EXIT": "1"})
    assert r.returncode != 0
    assert "verify-blob" in (tmp_path / "cosign.log").read_text()
    assert not (b / f"{DST}-SHA256SUMS").exists()


def test_promotion_rejects_size_mismatch_before_trusting_the_checksum(tmp_path):
    b = _bucket(tmp_path)
    r = _run(tmp_path, "Promote objects on R2", b)
    assert r.returncode == 0, r.stderr
    (b / DST).write_bytes(b"truncated or replaced")
    r = _run(tmp_path, "Verify promoted pair", b)
    assert r.returncode != 0
    assert "size mismatch" in r.stdout
    assert not (b / f"{DST}-SHA256SUMS").exists()
