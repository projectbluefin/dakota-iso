"""Unit tests for scripts/verify-image-signature.sh.

The script is the only gate between a mutable registry tag (``utah:testing``,
``dakota-nvidia:stable``) and the ISO: every caller trusts the digest it
prints. These tests run the real script under ``bash`` with ``cosign`` and
``jq`` replaced by recording stubs and assert the verification contract:

1. The signing repository is pinned per image family with
   ``--certificate-github-workflow-repository`` -- Utah and Bluefin sign via
   the shared ``projectbluefin/actions`` reusable workflow, so the SAN alone
   cannot say which repository produced the image, but the certificate's
   repository extension can.
2. The identity regexp requires a GitHub Actions workflow identity inside the
   organisation and nothing looser.
3. Images with no known producer, and images outside
   ``ghcr.io/projectbluefin/``, are refused before cosign runs.
4. The digest printed is the one cosign returned, and a verify that returns
   no digest fails instead of printing an unpinned reference.
"""

import re
import shutil
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

REPO = Path(__file__).parent.parent
SCRIPT = REPO / "scripts" / "verify-image-signature.sh"

HOST_TOOLS = ("mkdir", "rm", "cat", "head", "sed", "grep", "uname", "mktemp", "chmod", "sha256sum")

DIGEST = "sha256:" + "ab" * 32


class VerifyImageSignatureHarness(unittest.TestCase):
    def setUp(self):
        self.sandbox = Path(tempfile.mkdtemp(prefix="verify-image-signature-test-"))
        self.addCleanup(shutil.rmtree, self.sandbox, ignore_errors=True)
        self.calls = self.sandbox / "calls.log"
        self.calls.touch()
        self.bindir = self.sandbox / "bin"
        self.bindir.mkdir()
        for tool in HOST_TOOLS:
            real = shutil.which(tool)
            self.assertIsNotNone(real, f"host has no {tool}")
            (self.bindir / tool).symlink_to(real)
        self._stub("cosign", """
            echo "cosign $*" >>"$STUB_CALLS"
            [[ -n "${STUB_COSIGN_FAIL:-}" ]] && { echo "Error: no matching signatures" >&2; exit 1; }
            [[ -n "${STUB_NO_LEGACY_SIG:-}" && "$*" == *--new-bundle-format=false* ]] && { echo "Error: no signatures found" >&2; exit 1; }
            printf '[{"critical":{"image":{"docker-manifest-digest":"%s"}}}]\\n' "${STUB_DIGEST}"
        """)
        self._stub("curl", 'echo "curl $*" >>"$STUB_CALLS"; exit 1\n')
        # Real jq if present, otherwise a stub that answers the one query the
        # script makes with the digest the cosign stub emitted.
        real_jq = shutil.which("jq")
        if real_jq:
            (self.bindir / "jq").symlink_to(real_jq)
        else:
            self._stub("jq", 'cat >/dev/null; echo "${STUB_DIGEST}"\n')

    def _stub(self, name, body):
        path = self.bindir / name
        path.write_text(f"#!{shutil.which('bash')}\n" + textwrap.dedent(body))
        path.chmod(0o755)

    def run_script(self, ref, **env):
        full_env = {
            "PATH": str(self.bindir),
            "HOME": str(self.sandbox),
            "STUB_CALLS": str(self.calls),
            "STUB_DIGEST": DIGEST,
        }
        full_env.update(env)
        return subprocess.run(
            [shutil.which("bash"), str(SCRIPT), ref],
            env=full_env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    def cosign_calls(self):
        return [ln[len("cosign "):] for ln in self.calls.read_text().splitlines() if ln.startswith("cosign ")]

    def cosign_flag(self, call, name):
        m = re.search(rf"(?:^| ){re.escape(name)}=(\S+)", call)
        self.assertIsNotNone(m, f"{name} not passed in: {call}")
        return m.group(1)


class TestSigningRepositoryPin(VerifyImageSignatureHarness):
    CASES = {
        "ghcr.io/projectbluefin/utah:testing": "projectbluefin/utah",
        "ghcr.io/projectbluefin/utah-nvidia:testing": "projectbluefin/utah",
        "ghcr.io/projectbluefin/dakota:stable": "projectbluefin/dakota",
        "ghcr.io/projectbluefin/dakota-nvidia:stable": "projectbluefin/dakota",
        "ghcr.io/projectbluefin/bluefin:stable": "projectbluefin/bluefin",
        "ghcr.io/projectbluefin/bluefin-nvidia:stable": "projectbluefin/bluefin",
        "ghcr.io/projectbluefin/bluefin-lts-hwe:stable": "projectbluefin/bluefin-lts",
        "ghcr.io/projectbluefin/bluefin-lts-hwe-nvidia:stable": "projectbluefin/bluefin-lts",
        "ghcr.io/projectbluefin/utah@sha256:" + "cd" * 32: "projectbluefin/utah",
    }

    def test_each_image_family_is_pinned_to_its_producing_repository(self):
        for ref, expected_repo in self.CASES.items():
            with self.subTest(ref=ref):
                self.calls.write_text("")
                result = self.run_script(ref)
                self.assertEqual(result.returncode, 0, result.stderr)
                calls = self.cosign_calls()
                self.assertEqual(len(calls), 1, calls)
                self.assertEqual(
                    self.cosign_flag(calls[0], "--certificate-github-workflow-repository"), expected_repo
                )
                self.assertEqual(
                    self.cosign_flag(calls[0], "--certificate-oidc-issuer"),
                    "https://token.actions.githubusercontent.com",
                )
                self.assertTrue(calls[0].startswith(f"verify {ref} "), calls[0])
                # cosign >= 3.1.7 rejects our images' signatures without this.
                self.assertEqual(self.cosign_flag(calls[0], "--new-bundle-format"), "false")

    def test_new_format_only_signature_is_checked_with_the_same_identity(self):
        # Bluefin LTS :stable has no legacy .sig signature.
        result = self.run_script("ghcr.io/projectbluefin/bluefin-lts:stable", STUB_NO_LEGACY_SIG="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        legacy, default = self.cosign_calls()
        self.assertEqual(legacy.replace(" --new-bundle-format=false", ""), default)

    def test_identity_regexp_requires_a_workflow_identity_in_the_organisation(self):
        self.assertEqual(self.run_script("ghcr.io/projectbluefin/utah:testing").returncode, 0)
        regexp = self.cosign_flag(self.cosign_calls()[0], "--certificate-identity-regexp")
        pattern = re.compile(regexp)
        for identity in (
            "https://github.com/projectbluefin/actions/.github/workflows/reusable-build.yml@refs/tags/v1",
            "https://github.com/projectbluefin/actions/.github/workflows/reusable-build.yml@" + "a" * 40,
            "https://github.com/projectbluefin/dakota/.github/workflows/publish.yml@refs/heads/testing",
        ):
            self.assertRegex(identity, pattern)
        for identity in (
            "https://github.com/projectbluefin/",
            "https://github.com/projectbluefin/utah",
            "https://github.com/projectbluefin/utah/not-a-workflow@refs/heads/main",
            "https://github.com/evil/projectbluefin/.github/workflows/x.yml@refs/heads/main",
            "https://github.com/projectbluefin-fork/utah/.github/workflows/build.yml@refs/heads/main",
            "http://github.com/projectbluefin/utah/.github/workflows/build.yml@refs/heads/main",
        ):
            self.assertNotRegex(identity, pattern)


class TestRefusals(VerifyImageSignatureHarness):
    def test_unknown_image_family_is_refused_before_cosign_runs(self):
        result = self.run_script("ghcr.io/projectbluefin/experimental-thing:latest")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no known signing repository for image 'experimental-thing'", result.stderr)
        self.assertEqual(self.cosign_calls(), [])
        self.assertEqual(result.stdout, "")

    def test_images_outside_the_project_registry_are_refused(self):
        for ref in (
            "quay.io/projectbluefin/utah:testing",
            "ghcr.io/someone-else/utah:testing",
            "localhost/utah:testing",
            "ghcr.io/projectbluefinx/utah:testing",
        ):
            with self.subTest(ref=ref):
                self.calls.write_text("")
                result = self.run_script(ref)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("refusing to verify non-project image", result.stderr)
                self.assertEqual(self.cosign_calls(), [])

    def test_wrong_argument_count_is_a_usage_error(self):
        result = subprocess.run(
            [shutil.which("bash"), str(SCRIPT)],
            env={"PATH": str(self.bindir)},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("usage:", result.stderr)


class TestDigestContract(VerifyImageSignatureHarness):
    def test_prints_the_digest_pinned_reference_cosign_verified(self):
        result = self.run_script("ghcr.io/projectbluefin/dakota-nvidia:stable")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), f"ghcr.io/projectbluefin/dakota-nvidia@{DIGEST}")
        self.assertIn("signed by projectbluefin/dakota CI", result.stderr)
    def test_verifies_digest_pinned_reference_directly(self):
        explicit_ref = f"ghcr.io/projectbluefin/dakota-nvidia@{DIGEST}"
        result = self.run_script(explicit_ref)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), explicit_ref)
        self.assertIn("signed by projectbluefin/dakota CI", result.stderr)
        self.assertEqual(len(self.cosign_calls()), 1)
        self.assertIn(explicit_ref, self.cosign_calls()[0])
        result = self.run_script("ghcr.io/projectbluefin/utah:testing", STUB_COSIGN_FAIL="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")

    def test_verify_without_a_digest_fails_instead_of_printing_an_unpinned_ref(self):
        result = self.run_script("ghcr.io/projectbluefin/utah:testing", STUB_DIGEST="null")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("returned no manifest digest", result.stderr)
        self.assertEqual(result.stdout, "")


class TestCosignFallback(VerifyImageSignatureHarness):
    def _without_cosign(self, arch):
        (self.bindir / "cosign").unlink()
        (self.bindir / "uname").unlink()
        self._stub("uname", f'echo "{arch}"\n')

    def test_fallback_fetches_pinned_version_and_refuses_tampered_binary(self):
        text = SCRIPT.read_text(encoding="utf-8")
        m = re.search(r'^COSIGN_VERSION="([^"]+)"$', text, re.M)
        self.assertIsNotNone(m, "COSIGN_VERSION not found")
        version = m.group(1)

        for uname_arch, cosign_arch in (("x86_64", "amd64"), ("aarch64", "arm64")):
            with self.subTest(arch=uname_arch):
                self.calls.write_text("")
                if (self.bindir / "cosign").exists():
                    (self.bindir / "cosign").unlink()
                (self.bindir / "uname").unlink()
                self._stub("uname", f'echo "{uname_arch}"\n')
                self._stub("curl", """
                    echo "curl $*" >>"$STUB_CALLS"
                    out=""
                    while [[ $# -gt 0 ]]; do
                        if [[ "$1" == "-o" ]]; then
                            out="$2"
                            shift 2
                        else
                            shift
                        fi
                    done
                    printf 'tampered-binary' >"$out"
                """)
                result = self.run_script("ghcr.io/projectbluefin/dakota-nvidia:stable")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("download failed checksum verification", result.stderr)
                self.assertNotIn("ghcr.io/", result.stdout)
                curl_calls = [
                    ln[len("curl "):]
                    for ln in self.calls.read_text().splitlines()
                    if ln.startswith("curl ")
                ]
                self.assertEqual(len(curl_calls), 1, curl_calls)
                self.assertIn(
                    f"https://github.com/sigstore/cosign/releases/download/{version}/cosign-linux-{cosign_arch}",
                    curl_calls[0],
                )

    def test_fallback_refuses_unsupported_architecture(self):
        self._without_cosign("s390x")
        result = self.run_script("ghcr.io/projectbluefin/dakota-nvidia:stable")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no pinned fallback for arch 's390x'", result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertEqual(self.calls.read_text().strip(), "")


class TestScriptInvariants(unittest.TestCase):
    def test_identity_regexp_is_not_the_bare_organisation_prefix(self):
        """Regression guard: '^https://github\\.com/projectbluefin/' alone matched every
        workflow in every repository of the organisation."""
        text = SCRIPT.read_text(encoding="utf-8")
        m = re.search(r"^IDENTITY_REGEXP='([^']+)'$", text, re.M)
        self.assertIsNotNone(m, "IDENTITY_REGEXP not found")
        self.assertIn(r"\.github/workflows/", m.group(1))
        self.assertIn("--certificate-github-workflow-repository=", text)

    def test_cosign_fallback_is_pinned_to_v3_with_sha256_checksums(self):
        """Regression guard for #438: fallback stays on cosign v3 with pinned
        amd64/arm64 SHA-256 digests and does not claim to mirror the workflow
        installer's moving default."""
        text = SCRIPT.read_text(encoding="utf-8")
        m = re.search(r'^COSIGN_VERSION="([^"]+)"$', text, re.M)
        self.assertIsNotNone(m, "COSIGN_VERSION not found")
        version_match = re.fullmatch(r"v(3)\.(\d+)\.(\d+)", m.group(1))
        self.assertIsNotNone(version_match, f"expected cosign v3.x.y, got {m.group(1)!r}")
        version_tuple = tuple(int(part) for part in version_match.groups())
        # v3.1.7 clears GO-2026-6974, GO-2026-6865, and GO-2026-6225 (#653).
        self.assertGreaterEqual(version_tuple, (3, 1, 7), f"cosign fallback {m.group(1)} is older than v3.1.7")
        self.assertNotIn("matches the installer's", text)

        shas = {}
        for uname_arch, cosign_arch in (("x86_64", "amd64"), ("aarch64", "arm64")):
            arm = re.search(
                rf"^\s*{uname_arch}\)\s+cosign_arch={cosign_arch};\s+cosign_sha=([0-9a-f]{{64}})\s+;;$",
                text,
                re.M,
            )
            self.assertIsNotNone(arm, f"missing 64-hex sha256 pin for {uname_arch}/{cosign_arch}")
            shas[cosign_arch] = arm.group(1)
        self.assertNotEqual(shas["amd64"], shas["arm64"])


if __name__ == "__main__":
    unittest.main()
