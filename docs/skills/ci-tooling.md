---
id: ci-tooling
name: CI Tooling
one_line_purpose: Maintain GitHub Actions workflows, matrix builds, and R2 backup rotation.
entry_point: docs/skills/ci-tooling.md
category: ci-ops
status: active
tags:
  - ci
  - github-actions
  - r2
description: Workflow definitions, runner environment, caching, and release automation for dakota-iso.
version: "1.6"
last_updated: "2026-10-25"
metadata:
  type: reference
---

# CI Tooling — ISO Publish Workflows

## When to Use

Load this skill when:
- Editing `.github/workflows/build-iso.yml` or `build-iso-utah.yml`
- Adding or removing a variant from the build matrix
- Changing R2 upload logic, backup rotation, or publish policy
- Debugging missing backup slots or unexpected bucket clutter
- Updating the README download table

## When NOT to Use

- E2E test debugging → `docs/skills/e2e-ci.md`
- R2 credential rotation → `docs/r2-promotion.md`
- Named release promotion (alpha, stable) → `docs/r2-promotion.md`

## Core Process

### Publish policy

Every CI build publishes **latest-only** — no dated `YYYYMMDD-SHA` objects.
Each variant has exactly three backup slots that rotate on every build.

### Backup rotation order

Before uploading the new ISO, the workflow copies slots server-side with `rclone copyto` (never `rclone moveto`, so neither `latest` nor any backup slot is deleted during upload or on mid-rotation cancellation) in this exact order:

```
backup-2 → backup-3      # preserve slot 2 in slot 3
backup-1 → backup-2      # preserve slot 1 in slot 2
latest   → backup-1      # preserve current latest without deleting it
new ISO  → latest        # atomically overwrite latest with new build
```

**Order is critical.** Reversing any step overwrites a source before the copy completes. Using `copyto` instead of `moveto` eliminates the 404 window on `latest` while the new ISO uploads and prevents missing backup slots if the job is interrupted (#570).

In `build-iso.yml` each copy moves the ISO together with its `-CHECKSUM` and the checksum's signature files, byte-for-byte. A backup that loses its signature cannot be verified.

Slots beyond 3 are pruned by the `Delete backup slots beyond 3` step.

### Current variants

| Workflow | Variants (matrix iso_name) |
|---|---|
| `build-iso.yml` | `dakota` (single job, no matrix — **disabled manually, #623**; Dakota ISO publishing moved to [`projectbluefin/dakota`](https://github.com/projectbluefin/dakota) / `bluefin-stable-x86_64.iso`) |
| `build-iso-utah.yml` | `utah-live` |

**`stable-live` and `lts-live` do not exist.** They were removed in June 2026.
**`bluefin-live` and `bluefin-lts-hwe-live` are retired (#228)** — their matrix entries are commented out.

### Adding a new live variant

1. Create `<variant>/payload_ref`, `<variant>/live_target`, `<variant>/live_title` files
2. Add matrix entry to `build-iso-utah.yml` with `iso_name: <variant>-live`
3. Add `live/src/<variant>/` config files (`images.json`, `recipe.json`)
4. Commit variant files and matrix update in the same PR
5. Build with `just debug=1 iso-sd-boot <variant>` locally before CI

### README auto-refresh (dakota only — legacy, workflow disabled)

> `build-iso.yml` is disabled manually on purpose (#623) and `README.md` no longer advertises `dakota-live-latest.iso` as the current download (it points to [`bluefin-stable-x86_64.iso`](https://projectbluefin.dev/bluefin-stable-x86_64.iso) from [`projectbluefin/dakota`](https://github.com/projectbluefin/dakota)). The notes below document the existing step in `.github/workflows/build-iso.yml` as long as that workflow file remains in the repo.

`build-iso.yml` includes a "Refresh README dakota table" step that rewrites the
`| \`dakota\` |` row with current ISO size, publish date, and CI run link. It then
git-commits and pushes to `main`. This step requires `contents: write` permission on the job.

**Warning: switching the workflow back on would damage the Variants table.** The only
`| \`dakota\` |` row in `README.md` is now in the five-column Variants table
(Variant, Base image, Bootloader, Composefs, State). The step replaces that row with a
seven-column download row. The table would then show the ISO download link under Base image,
the checksum under Bootloader, the ISO size under Composefs and the publish date under State.
The run link and backup links would not be displayed. This happens after a run that uploads
and passes its tests, if the push to `main` is accepted. Fix or remove the step before
the workflow is enabled again.

**Branch Protection Note (July 2026):** The README refresh is advisory because
`main` may reject direct pushes from the workflow with `protected branch hook declined`.
The step emits a warning and remains non-blocking, so **the ISO stays successfully
built, tested, and published to R2**. A repository admin can manually update the
row in `README.md` when needed.

Bluefin variants do not auto-refresh the README — update their rows manually after a build.

### AHCI vs SCSI CD for smoke boot (bluefin CI)

GitHub Actions runners have no KVM. Without KVM, SCSI bus enumeration in OVMF is too
slow and the VM falls through to PXE. Always use AHCI for CI smoke boots:

```yaml
# ✅ Use this in CI:
-device ich9-ahci,id=ahci0
-device ide-cd,drive=iso,bus=ahci0.1

# ❌ Never use in CI (works locally with KVM, fails in CI):
-device virtio-scsi-pci,id=scsi0
-device scsi-cd,drive=iso,bus=scsi0.0
```

## Common Rationalizations

| Rationalization | Reality |
|---|---|
| "I'll add dated objects back for archival." | Policy is latest-only. Backup slots provide the 3-build history. Dated objects cause bucket clutter. |
| "stable and lts are useful aliases." | They duplicate bluefin/bluefin-lts-hwe and diverged silently. Removed in June 2026. |
| "I can reverse the backup rotation order." | No — reversing overwrites source before copy. The order is backup-2→3, backup-1→2, latest→1. |
| "SCSI CD works locally so it works in CI." | Local uses KVM (`-cpu host`). CI uses software emulation (`-cpu qemu64`). SCSI fails without KVM. |

## Red Flags

- `stable-live-*` or `lts-live-*` objects appear in the R2 bucket → old workflow was re-triggered; delete them
- `backup-4.iso` or higher appears → prune step is missing or broken
- Dated `YYYYMMDD-SHA` objects appear → an old workflow branch was re-run; delete them
- README dakota row has `—` for size/date after a build → README refresh step failed; check `contents: write` permission
- `build-iso-utah.yml` matrix lists a variant with no `<variant>/` directory → stale matrix entry

## Verification

Before submitting CI workflow changes:

- [ ] Backup rotation order: backup-2→3, backup-1→2, latest→backup-1, then upload
- [ ] `Delete backup slots beyond 3` step present for the affected workflow
- [ ] No `stable` or `lts` entries in `build-iso-utah.yml` matrix
- [ ] AHCI (`ich9-ahci`) used for smoke boot in `build-iso-utah.yml` (not SCSI)
- [ ] `contents: write` permission present in `build-iso.yml` job (required for README push)
- [ ] Tests pass: `python -m pytest tests/test_live_build_invariants.py -q`
- [ ] `rclone lsf R2:testing --files-only | sort` shows only `*-latest.iso`, `*-backup-{1,2,3}.iso`, and named alphas

---

## A wrong action SHA silently kills both E2E gates (2026-08-01)

`test-plain-install.yml` and `test-luks-install.yml` both pinned

```yaml
uses: actions/setup-go@f111f37a573bc6312437e3d1d36d22ef1492b453 # v5.3.0
```

That SHA does not exist. The real `actions/setup-go` v5.3.0 commit is
`f111f3307d8850f501ac008e886eec1fd1932a34` — same `f111f3` prefix, then divergent.
It is exactly the shape of a fabricated or mis-copied pin, and the trailing
`# v5.3.0` comment made it look reviewed.

**Why it is dangerous:** the job dies in *Set up job* with

```
##[error]Unable to resolve action `actions/setup-go@f111f37…`, unable to find version
```

Nothing in the workflow ever runs, so there is no install log, no QEMU output, and no
hint that a gate was skipped. The PR simply shows a red E2E check that looks like a
flake. Both mandatory functional gates in this repo were dead this way, which is how
an ENOSPC install regression reached a user's machine
([`install-failures.md`](install-failures.md) Failure 5).

**Rule:** a red check whose failure is in *Set up job* is never a flake and never a
product bug — it is a broken workflow definition. Read the first error before
re-running.

**Sweep for bad pins** (all 8 pins in this repo resolve as of 2026-08-01):

```bash
grep -rhoP 'uses:\s*\K[\w.-]+/[\w.-]+(?:/[\w.-]+)*@[0-9a-f]{40}' .github/workflows/ | sort -u |
while read -r pin; do
  repo="${pin%@*}"; sha="${pin#*@}"
  gh api "repos/$(echo "$repo" | cut -d/ -f1,2)/commits/$sha" -q .sha >/dev/null 2>&1 ||
    echo "UNRESOLVABLE: $pin"
done
```

Resolve the intended tag before pinning — never hand-write a SHA. Dereference to the
**commit** SHA; `git/ref/tags/<tag>` returns the tag object SHA for annotated tags,
which runners reject with `HTTP 422 — no such commit` (see
[Annotated tags vs commit SHAs in GitHub Action pins](#annotated-tags-vs-commit-shas-in-github-action-pins-2026-10-01)):

```bash
gh api repos/actions/setup-go/commits/v5.3.0 -q .sha
```

**Automated since 2026-08-01:** `TestActionPinsResolve` in
`tests/test_live_build_invariants.py` runs that sweep on every PR — it resolves each
pinned SHA against the GitHub API, fails with the offending file name when one does
not exist, and skips cleanly when offline or unauthenticated. `test.yml` passes
`GITHUB_TOKEN` to pytest; without it the shared runner IP is rate limited and the
check would silently skip.
## The E2E gates were testing a six-week-old installer (2026-08-01)

`test-plain-install.yml` and `test-luks-install.yml` build the fisherman binary they
test with from a clone made in the *Clone patched fisherman* step. That step pinned

```yaml
git clone https://github.com/projectbluefin/fisherman.git \
  --branch fix/overlay-driver-for-ostree-bootc-install \
  --depth 1 /tmp/fisherman
```

whose last commit was **2026-06-17**. A feature branch is a fossil the moment it stops
moving, and nothing in CI notices — the gate stays green-looking while it validates an
installer nobody ships. Every fisherman fix merged after mid-June was invisible to E2E,
including the scratch-cache ENOSPC fix the gate should have caught
([`install-failures.md`](install-failures.md) Failure 5).

**Fixed:** both workflows clone a long-lived branch and log the resolved commit, so the
job output records exactly which installer was tested.

**Guarded:** `TestE2EFishermanRef` in `tests/test_live_build_invariants.py` fails the
build if either workflow clones anything other than a long-lived branch (`main`/`dev`).

**Branch note (2026-09):** `projectbluefin/fisherman` is retired; both workflows now
clone `tuna-os/fisherman`, the sole upstream. Unlike the old fork, it has no
`main`/`prod` split — `dev` is both its default and active line, so that's what the
clone step targets.

---

## Rolling installer release tags are impossible now (2026-08-01)

`live/src/install-flatpaks.sh` fetches the installer Flatpak from a
`tuna-os/bootc-installer` **release asset**, not from a branch. Both channels
use the release tag pinned in `live/src/installer-bundle.lock` and differ only in
filename; the downloaded bundle must match the SHA-256 in the lock:

| channel | URL |
|---|---|
| stable | `releases/download/<tag>/org.bootcinstaller.Installer.flatpak` |
| dev | `releases/download/<tag>/org.bootcinstaller.Installer.Devel.flatpak` |

`scripts/bump-installer-bundle.sh [<tag>]` rewrites the lock for a new release.

The dev channel used to track a rolling tag (`latest-dev`). That model is dead under
GitHub's immutable-release ruleset, which enforces two things at once:

- a published release accepts no new or changed assets —
  `HTTP 422: Cannot upload assets to an immutable release`
- deleting a release to start over **permanently burns the tag name** —
  `HTTP 422: Cannot create ref due to creations being restricted`

So a tag can never be kept current, and the delete-then-recreate workaround is a
one-way door. `latest-dev` was destroyed this way, and its replacement `dev-rolling`
was then created empty and immediately became unwritable. Both are gone for good.
The only pattern immutability permits is **create a new release together with its
assets**, which is exactly what versioned `v*` releases do — and every one of them
carries both bundles.

**Why this needs a test:** the failure is silent. `install-flatpaks.sh` falls back to
the upstream `tuna-os` bundle on a 404, so a broken channel does not fail the ISO
build — it ships *a different project's installer*. `TestInstallerChannelURLs` fails
the build if either URL names a known-dead tag, and requires both channels to use the
versioned-release redirect.

**Cutting a release:** push a `v*` tag; the Flatpak workflow builds both bundles and
creates the release with them attached. Do not pre-create the release — an empty
published release is immutable and can never receive its assets. Note that a version
number whose release was once deleted is banned forever: `v3.0.15` could not be
created, so the ENOSPC fix shipped as `v3.0.16`.

---

## The README download table cannot self-refresh (2026-08-01)

*(Superseded 2027-01-01 / #623: `build-iso.yml` is disabled manually on purpose and the stale `dakota-live-latest.iso` download table was removed from `README.md` in favor of linking to [`bluefin-stable-x86_64.iso`](https://projectbluefin.dev/bluefin-stable-x86_64.iso) from [`projectbluefin/dakota`](https://github.com/projectbluefin/dakota).)*

`build-iso.yml`'s *Refresh README dakota table* step ends with

```bash
if ! git push origin HEAD:main; then
  echo "::warning::README refresh could not push to protected main; R2 publication already completed."
fi
```

`main` is protected, so that push always fails:

```
remote: error: GH006: Protected branch update failed for refs/heads/main.
```

The step still reports **success**, so nothing draws attention to it. The row had been
frozen on the 2026-07-01 build while the ISO behind the link kept changing — meaning
the README advertised a **checksum that does not match the file it links to**. Anyone
verifying their download against the README would conclude the ISO was corrupt.

**Until the step can open a PR instead of pushing, the README row is stale by default.**
Treat `https://projectbluefin.dev/dakota-live-latest.iso-CHECKSUM` as the only
authoritative checksum, and refresh the row by hand after a publish:

```bash
curl -sL https://projectbluefin.dev/dakota-live-latest.iso-CHECKSUM
curl -sIL https://projectbluefin.dev/dakota-live-latest.iso | grep -i content-length
```

Since #270 the `latest` checksum is also signed (`-CHECKSUM.sigstore.json`, the keyless
cosign Sigstore bundle from the publish workflow, with `-CHECKSUM.sig` / `-CHECKSUM.pem`
published alongside for now). When quoting a checksum anywhere, verify the signature first
— the full procedure is in
[docs/ci.md → Verifying a downloaded ISO](../ci.md#verifying-a-downloaded-iso).

Note the same protected-branch rule is why every PR needs `gh pr merge --admin`: the
required contexts `LUKS E2E (dev)` / `LUKS E2E (stable)` no longer match any job name
since the E2E matrix gained a variant dimension, so they never report.

---

## Live ISO build requirements for minimal/non-standard bases (2026-09-23)

When building live ISOs on minimal Fedora/CentOS/Hummingbird bases (e.g. Utah):

1. **`dbus-daemon` required for Flatpak pre-installation:**
   `live/src/install-flatpaks.sh` starts `dbus-daemon --system --fork`. Modern Fedora/Hummingbird
   defaults to `dbus-broker` instead of `dbus-daemon`. `dbus-daemon` must be installed via DNF
   in `live/Containerfile` during the live environment setup stage.

2. **Build cache synchronization without `rsync`:**
   Minimal base images may not ship `rsync` in their standard repositories. `install-flatpaks.sh`
   uses `cp -a` fallbacks when `rsync` is absent to ensure flatpak cache seeding and updating
   does not abort the build.

3. **`systemd` presets override build-time enablement:**
   On distributions where `systemctl preset-all` runs on early boot, units without an explicit
   preset in `/etc/systemd/system-preset/` may be disabled or masked. Services critical for CI
   boot signaling (like `live-ready.service`) must be registered in a preset file
   (`/etc/systemd/system-preset/90-live.preset`).  This file ships in every build; the
   DEBUG-only `90-live-debug.preset` is deliberately not used for it.

---

## E2E on push to main: cancel superseded runs, skip doc-only pushes (2026-09-22)

**What happened:** When multiple PRs merged in rapid succession (e.g. 7+ merges within 7 minutes), each merge triggered both `test-luks-install.yml` and `test-plain-install.yml`. Because each run takes 45–104 minutes and runs without concurrency cancellation on push, runners were spammed with dozens of redundant, superseded builder legs. Furthermore, documentation-only merges started full E2E builders unnecessarily.

**The fix:**
1. Added workflow-level concurrency to both E2E workflows with event-scoped keys and push-only cancellation:
   ```yaml
   concurrency:
     group: e2e-${{ github.workflow }}-${{ github.event_name }}-${{ github.ref }}
     cancel-in-progress: ${{ github.event_name == 'push' }}
   ```
   Scoping by `github.event_name` ensures that post-merge pushes cancel superseded push runs without cancelling active `workflow_dispatch` or scheduled runs.
2. Added `paths-ignore: ['docs/**', '**/*.md']` to the `push:` trigger to eliminate builder spam on doc-only merges.
3. Regression tested via `test_e2e_workflows_define_push_concurrency` in `tests/test_live_build_invariants.py`.

---

## Annotated tags vs commit SHAs in GitHub Action pins (2026-10-01)

When resolving SHAs for Action pinning, querying `git/ref/tags/<tag>` returns the SHA of the **tag object** for annotated tags (e.g. `sigstore/cosign-installer@v3.8.1`), not the commit SHA. GitHub Actions runners fail in *Set up job* with `HTTP 422 — no such commit` if a tag object SHA is pinned in `uses:`.

Always dereference the commit SHA directly:
```bash
gh api repos/<owner>/<repo>/commits/<tag> -q .sha
```

---

## `sudo just` drops runner PATH for user-installed binaries (2026-10-01)

Action installers (such as `sigstore/cosign-installer`) install tools under `$HOME` (e.g. `$HOME/.cosign`) and append to `$GITHUB_PATH`. When CI steps invoke recipes with `sudo just ...` (like `iso-sd-boot`), `sudo` resets `PATH` according to `secure_path`, making the tool unavailable (`command not found`).

Always symlink user-installed binaries into `/usr/local/bin` before running `sudo just`:
```yaml
- name: Symlink Cosign for sudo access
  run: sudo ln -sf "$(command -v cosign)" /usr/local/bin/cosign
```

---

## Building one-off public test ISOs from PR images (2026-10-05)

When building an experimental one-off ISO for community testing (e.g. testing an alternative kernel or package from a PR in `projectbluefin/dakota`):

### 1. Invariant tests require a separate workflow file
`tests/test_live_build_invariants.py` enforces production release safety invariants specifically keyed to `.github/workflows/build-iso.yml` (e.g. stable payload refs, 3-slot backup rotation, README updates).
- **Do not edit `build-iso.yml`** on a branch: `just check` will fail release invariant assertions.
- **Create a dedicated throwaway workflow** (e.g. `.github/workflows/oneoff-iso-pr<N>.yml`) copied from `build-iso.yml` with:
  - Target image / tag pointing to the PR images. The `dakota` variant needs **both** PR images: `ghcr.io/projectbluefin/dakota:pr-<N>` (what installed systems track) and `ghcr.io/projectbluefin/dakota-nvidia:pr-<N>` (live env + offline store payload).
  - The hardcoded `ghcr.io/projectbluefin/dakota-nvidia:stable` refs in `build-iso.yml` replaced with `dakota-nvidia:pr-<N>` in **every** place:
    - The `Verify payload image signature` step (`verify-image-signature.sh ...:stable` → `verify-image-signature.sh ghcr.io/projectbluefin/dakota-nvidia:pr-<N>`). Note: `verify-image-signature.sh` verifies signatures against the `projectbluefin` GitHub Actions OIDC identity, so PR images built by project CI verify cleanly; keep this step and keep `BASE_DIGEST="${{ steps.payload.outputs.digest }}"` wired to the live container build so the live environment and initramfs stages pin to the verified PR payload digest instead of falling back to mutable `:stable`.
    - The `IMAGE=` and the `podman tag` target in the `Pull offline payload images` step (tagging the verified digest as `ghcr.io/projectbluefin/dakota-nvidia:pr-<N>` if needed, or keeping local references aligned). Replacing only `IMAGE=` is not enough: it is overwritten by `steps.payload.outputs.pinned`, so the verified step's input ref determines what is actually pulled and pinned.
    - The `--oci-image` passed to `scripts/build-live-squashfs.sh` in the squashfs/embed step (`--oci-image ghcr.io/projectbluefin/dakota-nvidia:pr-<N>`). Otherwise the VFS store embeds stock `:stable` and the recipe's `local_imgref` (§2) points at an image that is not in the store.
  - Backup rotation removed (to avoid evicting production rollback backups).
  - README refresh step removed.
  - Triggered via `on: push: branches: [oneoff/<name>]` because `workflow_dispatch` only resolves workflows present on the repository's default branch.

### 2. Override variant image references
The installer reads `recipe.json` and `images.json` derived from `live/src/<variant>/` during live container configuration (`live/src/configure-live.sh`):
- If `live/src/dakota/` does not exist, defaults fallback to `ghcr.io/projectbluefin/dakota:stable` and `ghcr.io/projectbluefin/dakota-nvidia:stable`.
- For the `dakota` variant the "nvidia" slots are the offline-store payload, not an nvidia-only option: `configure-live.sh` writes `NVIDIA_IMGREF` into the recipe's `image`/`local_imgref` (`containers-storage:<ref>`), and `dakota/payload_ref` is `dakota-nvidia:stable` at head. Keep the nvidia/non-nvidia split when overriding:
  - `live/src/dakota/base_imgref` → `ghcr.io/projectbluefin/dakota:pr-<N>` (recipe `imgref`/`targetImgref`).
  - `live/src/dakota/nvidia_imgref` → `ghcr.io/projectbluefin/dakota-nvidia:pr-<N>` (must match the image embedded in the offline store, see §1).
  - `live/src/dakota/images.json`: point `default_image`/`imgref` at `dakota:pr-<N>` and `nvidia_imgref` at `dakota-nvidia:pr-<N>`.
  - `dakota/payload_ref` → `ghcr.io/projectbluefin/dakota-nvidia:pr-<N>` so QEMU E2E test recipes (`plain-enospc-gate`, `plain-install-qemu`) test against the PR payload instead of stock.
- The live environment image is **not** taken from `payload_ref`. Locally, `just container` builds it from `dakota/live_target` (`dakota-nvidia`) + `dakota/tag` (`stable`) via `scripts/variant-config.sh` — set `dakota/tag` to `pr-<N>`. The CI workflow calls `podman build ./live` directly with `TARGET=dakota-nvidia` and the Containerfile default `TAG=stable`, so the throwaway workflow must also pass `--build-arg TAG=pr-<N>` to the live container build step. Both require the `dakota-nvidia:pr-<N>` image to exist.
- Never put the non-nvidia `dakota:pr-<N>` ref in an nvidia slot — nvidia hardware would install without drivers and the store lookup would miss.

### 3. Cleanup
After the build finishes and artifacts are verified at `https://projectbluefin.dev/<name>.iso`, delete the throwaway branch.

---

## Utah installer E2E switch candidate must be an older, E2E-promoted digest (2026-12-08)

`publish-utah-installer.yml` resolves `ghcr.io/projectbluefin/utah:stable` and calls `.github/workflows/utah-image-installer.yml`, which runs `image-installer/utah/iso/raw/raw_e2e.py` through `bootc switch --candidate` and `bootc rollback`.

- **What failed (#517):** `utah-image-installer.yml` picked `--candidate` from `skopeo list-tags` (`grep '^testing-[0-9]{8}-' | sort -r | head -8`). Because `Build Utah` pushes `testing-YYYYMMDD-<sha>` tags before `Post-Testing E2E` runs (and `<sha>` is non-chronological hex within a day), testing `utah:stable` selected a newer, unpromoted `testing-20261208-*` build where `BudsLink.preinstall` had been removed (`projectbluefin/utah#1951`, `#1955`). On `bootc switch`, `flatpak-preinstall.service` uninstalled `io.github.maniacx.BudsLink`, failing `raw_e2e.py`'s `after bootc switch` Flatpak check.
- **Rule:** Always resolve `--candidate` through `scripts/resolve-utah-candidate.py`, which filters to digests with green `e2e/post-testing/<image>` and `e2e/testsuite/<image>` commit statuses on `projectbluefin/utah`, enforces OCI `.created < baseline_created`, and verifies cosign signatures with `scripts/verify-image-signature.sh`. Do not modify files under `image-installer/utah/` outside a mirror resync from `projectbluefin/utah`.

### Scheduled reports need explicit alert coverage (2026-12-31)

The CI alert workflow subscribes to completed runs by workflow name. The daily
download count and weekly install-check report were missing from that list, so
a failed scheduled run could pass without an alert. When adding or renaming a
scheduled report that needs failure alerts, update the subscription in
`.github/workflows/ci-alert.yml` and the coverage in
`tests/test_ci_alert_publishers.py`. A successful scheduled run on `main`
closes the existing alert.

### Pin the Cosign release separately from the action (2026-12-31)

The SHA for `sigstore/cosign-installer` v4.1.4 pins the action, which defaults
to Cosign v3.1.5. The image verification script only downloads its fallback
when Cosign is absent. Set `with.cosign-release` to `v3.1.7` on every installer
step so CI uses the intended version for verification and signing. When
updating the release, check the script's separate pin and update the expected
version in `tests/test_cosign_workflows.py`.

`scripts/verify-image-signature.sh` runs `cosign verify` with
`--new-bundle-format=false` first, then without it. Dakota, Utah and Bluefin
carry a legacy `.sig` signature that v3.1.7 reads only with the flag. Bluefin
LTS `:stable` carries only a new-format signature, which the flag hides. The
unit tests stub out cosign, so check a new release against live images from
every family before changing the pin. Drop the first attempt once all image
repositories publish new-format signatures.
