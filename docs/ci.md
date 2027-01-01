# CI/CD

How the GitHub Actions workflows build, test, and publish Dakota ISOs.

## ISOs produced

Dakota ISO publishing has moved to [`projectbluefin/dakota`](https://github.com/projectbluefin/dakota)
(weekly `Build ISO` workflow, `projectbluefin/dakota#2191`, publishing
[`bluefin-stable-x86_64.iso`](https://projectbluefin.dev/bluefin-stable-x86_64.iso) and
[`bluefin-testing-x86_64.iso`](https://projectbluefin.dev/bluefin-testing-x86_64.iso); see #493 and #623).
`build-iso.yml` in this repository is **disabled manually on purpose** and no longer refreshes
`dakota-live-latest.iso`. This repository still builds the Utah installer
(`publish-utah-installer.yml` monthly on the 8th, and `build-iso-utah.yml` via `workflow_dispatch` only):

| ISO | Workflow | R2 latest name | Image embedded | Trigger / State |
|---|---|---|---|---|
| Dakota (legacy) | `build-iso.yml` | `dakota-live-latest.iso` | `projectbluefin/dakota-nvidia:stable` or a dispatched `dakota-nvidia@sha256:...` digest | **Disabled manually (#623)** — publishing moved to [`projectbluefin/dakota`](https://github.com/projectbluefin/dakota) (`bluefin-stable-x86_64.iso`). Do not enable or run it. (Workflow file still defines daily 03:00 UTC, `workflow_dispatch`, `repository_dispatch`.) |
| Utah | `build-iso-utah.yml` | `utah-live-latest.iso` | `projectbluefin/utah:stable` | `workflow_dispatch` only (monthly retired — see `publish-utah-installer.yml`) |
| Utah installer (monthly) | `publish-utah-installer.yml` | `utah-installer-latest.raw.xz`, `utah-installer-latest.iso` | `projectbluefin/utah:stable` (signature-verified digest) | Monthly 8th 05:00 UTC, `workflow_dispatch` |

The Bluefin and Bluefin LTS HWE ISOs are **retired** (#228). This repository's
active publisher is Utah: `build-iso-utah.yml` runs on
`workflow_dispatch` only — Utah installs with upstream gnome-setup, not fisherman
(projectbluefin/utah#1569), and `publish-utah-installer.yml` publishes that
medium monthly on the 8th instead.
See [`docs/variants.md`](variants.md) for the full dormancy map and revival steps.

| ISO | Workflow | R2 latest name | State |
|---|---|---|---|
| Dakota (legacy) | `build-iso.yml` | `dakota-live-latest.iso` | disabled manually (#623) — moved to [`projectbluefin/dakota`](https://github.com/projectbluefin/dakota) ([`bluefin-stable-x86_64.iso`](https://projectbluefin.dev/bluefin-stable-x86_64.iso)) |
| Bluefin | `build-iso-utah.yml` | `bluefin-live-latest.iso` | retired (#228) — matrix entry disabled |
| Bluefin LTS HWE | `build-iso-utah.yml` | `bluefin-lts-hwe-live-latest.iso` | retired (#228) — matrix entry disabled |
| Utah | `build-iso-utah.yml` | `utah-live-latest.iso` | dispatch-only (monthly retired; `publish-utah-installer.yml` publishes the monthly medium) |

The legacy Dakota ISO built here is a **unified NVIDIA ISO** — the live environment boots the NVIDIA variant; the offline OCI store lets the installer deploy to non-NVIDIA hardware without a network pull (bootc auto-rebases on first upgrade).

`build-iso.yml` is switched off on purpose (#623). Do not re-enable or trigger it unless a maintainer decides to reverse that decision; current Dakota ISOs are published from [`projectbluefin/dakota`](https://github.com/projectbluefin/dakota).

## Workflows

| Workflow | File | Trigger |
|---|---|---|
| Dakota Build & Publish | `build-iso.yml` | **Disabled manually (#623)** — publishing moved to [`projectbluefin/dakota`](https://github.com/projectbluefin/dakota) (`bluefin-stable-x86_64.iso`); file defines daily 03:00 UTC, `workflow_dispatch`, `repository_dispatch` (`dakota-release`, `client_payload.image_ref`) and reads R2 credentials from `r2-production` |
| Utah Build & Publish | `build-iso-utah.yml` | `workflow_dispatch` only (monthly retired; bluefin entries retired in #228); reads the R2 credentials from the `r2-production` environment |
| Utah Installer Publish | `publish-utah-installer.yml` | Monthly 8th 05:00 UTC, `workflow_dispatch` (`skip_upload`, `iso`) — publishes the gnome-setup medium (raw.xz + hybrid ISO) that replaces the fisherman live ISO; signs `utah-installer-latest.raw.xz` and `.iso` and reads the R2 credentials from the `r2-production` environment |
| LUKS E2E Test | `test-luks-install.yml` | Push to main (docs ignored), weekly Mon 04:00 UTC, `workflow_dispatch` — `dakota` matrix only |
| Plain Install E2E | `test-plain-install.yml` | Push to main (docs ignored), merge queue (stable leg only), PRs (the `Plain E2E gate` check only), weekly Tue 04:00 UTC, `workflow_dispatch` — `dakota` matrix only |
| GUI Installer E2E | `scheduled-gui-installer.yml` | `workflow_dispatch` only (weekly schedule paused, #119) |
| Graduation Check | `graduation-check.yml` | Weekly Mon 07:00 UTC, `workflow_dispatch` — reports which post-install checks are ready to become strict; opens or refreshes an issue |
| Btrfs seed fs-verity qualification | `btrfs-seed-verity.yml` | `workflow_dispatch` only (`image_ref`, default `dakota:testing`) — non-publishing gate 1 of #395 |
| Prototype raw medium boot | `test-raw-installer.yml` | Installer-input PRs to main, `workflow_dispatch` — non-publishing boot smoke; serial log only |
| Experimental gnome-setup EROFS E2E | `test-gnome-setup-erofs.yml` | Installer-input PRs to main, `workflow_dispatch` — non-publishing scripted + GUI install E2E; logs/screenshots only |
| ShellCheck Lint + Pinned fetches + Workflow audit | `lint.yml` | PRs to main, push to main |
| Python Unit Tests | `test.yml` | PRs to main, push to main |
| R2 Download Stats | `r2-download-stats.yml` | Daily 06:00 UTC, `workflow_dispatch` — counts public ISO downloads from R2 Data Access Logs; reads the `CF_OBSERVABILITY_TOKEN` secret from the `r2-observability` environment |
| Re-run E2E infra failures | `rerun-e2e-infra-failures.yml` | `workflow_run` of the four E2E lanes (Dakota build, Utah build, LUKS, Plain); `workflow_dispatch` with `run_id` classifies only |

## Experimental gnome-setup EROFS E2E (non-publishing)

`test-gnome-setup-erofs.yml` qualifies the experimental EROFS/gnome-setup
medium on installer-input pull requests and by manual dispatch. It builds the
medium with `just installer-iso`, runs the scripted install and installed-boot
checks, then repeats the install through gnome-setup's GUI, first boot, login
and a bundled app. It uploads logs and screenshots as diagnostic artifacts
only. It has no schedule, OIDC signing permission, R2 credentials, or release
artifact.

If the bundled app does not open, the test asks GNOME Shell for a reply. When
none comes, the run fails with `the desktop is frozen` and the artifact holds
`e2e-gui/shell-stacks.txt`, which shows where each Shell thread was waiting.

This lane is not Dakota's ISO pipeline. Dakota's ISOs come from
`projectbluefin/dakota` and use its no-restart installer; the EROFS track here
reboots after installation and is experimental.

### Prototype raw medium boot

`test-raw-installer.yml` is the smaller, non-publishing smoke lane for the raw
ext4 medium. `image-installer/test-raw-boot.sh` attaches the unmodified image
as a read-only disk with networking disabled and waits for
`DAKOTA_LIVE_READY` on serial. This is a boot smoke check, not the GUI install,
recovery, or installed-boot gate; only its serial log is uploaded.

On hosted runners, root `PARTTYPE` from `lsblk` may be empty even with blkid
probing enabled. The raw builder fills missing loop partition types from
`sfdisk --json` on the parent disk and leaves bootc's UUID validation in place.
It does not replace reported types or change the installed tools.

### Protected deployment environments for the release tools (2026-11-25)

Five workflows read long-lived Cloudflare credentials, and all five take a
`workflow_dispatch`. Every reader now sits behind a GitHub deployment
environment:

| Workflow | Reader | Environment | Secret it reads |
|---|---|---|---|
| `r2-download-stats.yml` | `count` job | `r2-observability` | `CF_OBSERVABILITY_TOKEN` |
| `promote-release.yml` | `promote` job | `r2-production` | `RCLONE_CONFIG_R2_ACCESS_KEY_ID`, `RCLONE_CONFIG_R2_SECRET_ACCESS_KEY`, `RCLONE_CONFIG_R2_ENDPOINT` |
| `build-iso.yml` | `build-and-publish` job | `r2-production` | the same three |
| `build-iso-utah.yml` | `build-and-publish` job | `r2-production` | the same three |
| `publish-utah-installer.yml` | `publish` job | `r2-production` | the same three |

The reason is the dispatch model. A `workflow_dispatch` needs the workflow file to
exist on the default branch, but the run then executes the copy of the workflow on
the branch you picked. A collaborator with write access could put altered workflow
code on a side branch, dispatch it, and read credentials that live at repository
scope. With the credentials at environment scope and the environment's deployment
branch rule set to `main` only, that dispatch gets no credentials at all. The two
publish lanes carry the environment on their `build-and-publish` job, because
`environment:` is a job-level key: GitHub Actions has no step-level form. The
cost of that is that a dispatch from any other branch is refused the
environment and the whole job does not run — not just the upload step.

Three rules for anyone changing these workflows:

- **`environment:` is job-level only.** GitHub Actions defines it under
  `jobs.<job_id>`, never under a step. A step-level `environment:` is not a
  narrower gate, it is invalid workflow syntax, and GitHub rejects the whole
  workflow file ("Unexpected value 'environment'") — both ISO publish
  workflows stopped running that way (#407). Put the environment on the job
  that reads the credential; `tests/test_workflow_protected_environments.py`
  fails on a step-level key in any workflow.
- **A new job or step that reads a credential needs an environment that gates it.**
  `tests/test_workflow_protected_environments.py` fails when a reader in any of
  these files reads a protected secret without one, and when a workflow outside
  that list reads a protected secret at all.
- **Both gates are required, and the order still matters.** Every job that
  reads a protected credential carries
  `if: github.ref == 'refs/heads/main'` next to its `environment:`. The `if:`
  stops an accidental non-main dispatch of the unmodified reviewed file; it is
  not a security boundary, because the run executes the selected branch's copy
  of the file and that copy can delete the guard. The environment's
  `main`-only branch rule is the gate GitHub enforces, but it gates only the
  environment-scoped copy, so it protects nothing while a repository-scoped
  copy of the same secret exists. Create the environments and restrict them to
  `main`, copy the secrets to environment scope, merge the workflow change, and
  only then delete the repository-scoped copies — those copies are what the
  publish lanes read until the workflow change is merged, and what any
  side-branch workflow that drops the environment still reads. Deleting them
  too early breaks the nightly upload; never deleting them leaves #404 open.
  See [`docs/r2-promotion.md`](r2-promotion.md) for the exact steps.

The scheduled jobs (`r2-download-stats.yml` daily, `publish-utah-installer.yml`
monthly, and `build-iso.yml` while it was enabled) run on the default
branch, so the `main`-only rule does not block them — and neither environment
may require an approving reviewer, because a scheduled run cannot collect one.

### CI alert cancellation handling (2026-11-14)

Push-triggered E2E runs cancel older runs when a newer push arrives. The CI
alert checks all pages of runs for a newer push of the same workflow and branch
before opening or reopening an alert for a cancelled push. Scheduled runs do
not supersede push runs; a cancellation without a newer push still alerts
unless it had no jobs. API lookup failures fail the alert job rather than
silently suppressing an alert.

### Which successful runs close alerts (2026-12-25)

A successful push run closes the alert unless a newer push run of the same
workflow exists; that newer run then decides. Do not compare the run's commit
with the tip of `main` instead: the E2E workflows ignore docs-only pushes, so
`main` can move without a newer run, and the alert stayed open after the tests
recovered (#608). The lookup is the one cancelled pushes use, above.

A scheduled run gets no replacement when `main` moves, so its success closes
the alert regardless (#606). Trade-off: for a workflow that runs on both push
and schedule, push and scheduled runs are not ordered against each other, so a
long success of one kind can close an alert raised by a newer failure of the
other; the next failing run reopens it.

### Infra re-run (2026-11-22)

A GHCR 5xx during an image pull, a Sigstore outage during `cosign verify` or
signing, or a reclaimed runner turns an E2E lane red for a reason nobody here
can fix. `rerun-e2e-infra-failures.yml` fires when one of the four E2E
workflows completes with `failure` on `run_attempt` 1 from a `push`,
`schedule`, `workflow_dispatch` or `repository_dispatch` event (pull request
runs skip the E2E; a failed merge-queue entry is already out of the queue).
`scripts/e2e-infra-rerun.py` (ported from projectbluefin/utah) downloads every
failed, timed-out or cancelled job's log and judges only the step that printed
the first `##[error]`, so a fault an earlier step recovered from cannot excuse a
later product failure. The signatures live in `SIGNATURES` in the script, each
tied to the run that showed it: runner shutdown or lost communication, a job
with no log at all (HTTP 404/410), a registry 5xx, a Sigstore 5xx. Add one only
with a run that shows it and a fixture under `tests/fixtures/e2e-infra/`.
Classified against the 49 failed E2E runs between 2026-10-01 and 11-21, none
would have been re-run: every one was a product failure.

When every failed job matches, the `rerun` job runs `gh run rerun --failed`
once. One unexplained failure leaves the run red, and nothing re-runs an
attempt 2. After the wait the job re-checks that the run is still on attempt 1
and is still the newest run of that workflow on its branch, from any event: a
re-run of an older ISO build after a newer one would publish the older ISO as
latest. A re-run of the Dakota or Utah build repeats the whole single job, so
the R2 upload is still gated on the full E2E.

The delay is the wait timer of the `e2e-infra-retry-wait` environment, not a
`sleep`, so the waiting job holds no runner. Give the environment a 20-minute
wait timer and no required reviewers
(`gh api -X PUT repos/projectbluefin/dakota-iso/environments/e2e-infra-retry-wait -F wait_timer=20`).
Without it, Actions creates the environment with no rules on first use and the
re-run starts at once; the classify job prints a `no re-run delay` warning while
that is so. Dispatch the workflow with a `run_id` to classify any run without
re-running it.

`ci-alert.yml` runs the same classifier on a failed first attempt of those four
workflows and does not open or reopen an alert when the re-run will replace the
run; the re-run's own result then opens or closes the alert. A classifier error
leaves the alert going out as before. If the re-run then declines (a newer run
of the workflow exists) or the `rerun` job fails, no alert is filed for that
run; the next push or schedule run alerts as usual. Lint and Test failures are never re-run,
so their alerts are never held back.

## build-iso.yml

**Status:** **Disabled manually (#623)** — kept switched off on purpose. Dakota ISO downloads moved to [`projectbluefin/dakota`](https://github.com/projectbluefin/dakota) (weekly `Build ISO` workflow, `projectbluefin/dakota#2191`, publishing [`bluefin-stable-x86_64.iso`](https://projectbluefin.dev/bluefin-stable-x86_64.iso) and [`bluefin-testing-x86_64.iso`](https://projectbluefin.dev/bluefin-testing-x86_64.iso)). Do not enable or run `build-iso.yml` without maintainer approval.
**Configured triggers (inactive while disabled):** Daily 03:00 UTC (`0 3 * * *`), `workflow_dispatch`, `repository_dispatch` (`dakota-release`, `client_payload.image_ref`)
**Job:** `build-and-publish` (single job, no matrix)
**Runner:** `ubuntu-26.04`
**Runs as:** root via `sudo`
~~**Path triggers:** `live/**`, `scripts/**`, `.github/workflows/build-iso.yml`~~ — removed; see lessons.

### Pipeline steps

1. **Free disk space** — `ublue-os/remove-unwanted-software` reclaims ~119 GB at `/var/iso-build`
2. **Install deps** — `apt-get install podman skopeo mtools xorriso squashfs-tools dosfstools isomd5sum`
3. **Log in to GHCR** — `sudo podman login ghcr.io`
4. **Install cosign** — `sigstore/cosign-installer` (SHA-pinned)
5. **Verify payload signature** — the image ref defaults to `ghcr.io/projectbluefin/dakota-nvidia:stable`; either dispatch may supply a `ghcr.io/projectbluefin/dakota-nvidia@sha256:<64 lowercase hex>` digest, including the stable-promotion dispatch. Other image names and tags are rejected before verification. The digest form restricts the image name but does not independently prove promotion to stable. `scripts/verify-image-signature.sh` checks the keyless cosign signature against a projectbluefin workflow identity and the owning repository (`projectbluefin/dakota`), and prints the digest-pinned ref; the job fails if verification fails.
6. **Pull payload image** — removes any local `dakota-nvidia:stable` tag, pulls the verified digest, and re-tags it `dakota-nvidia:stable` for the later steps
7. **Build live container** — `podman build --pull=always --no-cache live/ --build-arg TARGET=dakota-nvidia --build-arg BASE_DIGEST=@sha256:…` → `localhost/dakota-nvidia-live:latest`; `BASE_DIGEST` pins both `FROM` lines in `live/Containerfile` to the verified digest
8. **Build live squashfs** — `scripts/build-live-squashfs.sh` with `SUPERISO_COMPRESSION=release` → `<target>.rootfs.sfs` + `<target>-boot.tar` (~4.5 GB dakota, ~6 GB bluefin/lts-hwe)
9. **Assemble ISO** — `live/src/build-iso.sh` → `dakota-live.iso` (unpacked store in the live squashfs, deduped against the live root; no OCI archive blob, no `--store`)
10. **Generate checksum** — latest variant
11. **Plain-install E2E gates** — live boot, strict bound-media preflight at 4 GiB, full offline install, installed boot and btrfs zstd/rootflags verification
12. **Boot verification** — QEMU UEFI smoke boot on the production ISO
13. **Sign checksum** — `cosign sign-blob` (keyless, GitHub OIDC; the job has `id-token: write`) writes `<CHECKSUM>.sigstore.json` (the Sigstore bundle) next to the checksum, and keeps the legacy `<CHECKSUM>.sig` / `<CHECKSUM>.pem` pair beside it for now; runs under the upload's exact conditions and before it, so a signing failure publishes nothing (#360)
14. **Upload to R2 + artifacts** — only after ENOSPC, full install, installed-boot verification, production boot smoke, and signing all succeed

> **Do not add `--store`, a second OCI archive, or an opaque payload blob alongside the store.**
> Composefs media embeds the unpacked store once (`payload_export_store` +
> `payload_bind_store`) and emits a v1 `media-input.json` binding; non-composefs
> media embeds one OCI layout (`payload_embed_oci_archive`). Missing or invalid
> media must fail closed, not pull from the network. See [the actual contract](architecture.md#bound-offline-media).

### ⚠️ installer_channel is locked to `stable` in CI

Do NOT change `installer_channel` to `dev` in the live container build. There is an active
regression in the dev channel (`tuna-os/fisherman#38`) where the overlay storage
code path fails with:
```
open /var/tmp/oci-cache/index.json: no such file or directory
```
Production CI must stay on `installer_channel=stable` until the regression is fixed.

Both channels download from the release tag pinned in `live/src/installer-bundle.lock`
(`releases/download/<tag>/`), verified against the SHA-256 recorded there. Run
`scripts/bump-installer-bundle.sh` to move the pin to the current upstream release.

### Disk layout in CI

The build path is `/var/iso-build` (~119 GB free after disk-space action).
Peak usage ~22 GB (live squashfs ~6 GB + offline store ~6 GB + ISO ~5 GB + intermediate).
No XFS loopback needed in CI.

### Boot verification logic

CI accepts either:
1. `DAKOTA_LIVE_READY` written directly to `/dev/ttyS0` by `live-ready.service`
2. `Finished live-ready.service` in the serial log (systemd journal console fallback)

Some dev channel builds don't write the serial marker but still reach GDM.
If both checks fail after 5 minutes, the job fails with `tail -50 /tmp/serial.log`.

### R2 upload and backup rotation

ISOs are uploaded to the `testing` bucket as latest pointers only — no dated objects.
Before uploading the new latest, the workflow rotates 3 backup slots:

```
backup-2 → backup-3
backup-1 → backup-2
latest   → backup-1
new ISO  → latest
```

If the bucket listing (`rclone lsf`) that drives the rotation fails, the upload
step in `build-iso.yml`, `build-iso-utah.yml` and `publish-utah-installer.yml`
stops before copying anything. Do not add `|| true` to it: an empty list skips
the backups and still overwrites `latest` (#670).

Objects published per build:
- `dakota-live-latest.iso` + `-CHECKSUM` + `-CHECKSUM.sigstore.json` + `-CHECKSUM.sig` + `-CHECKSUM.pem` (always overwritten; the `.sigstore.json` bundle is the primary artifact, `.sig`/`.pem` kept alongside for now)
- `dakota-live-backup-{1,2,3}.iso` + `-CHECKSUM` + `-CHECKSUM.sigstore.json` + `-CHECKSUM.sig` +
  `-CHECKSUM.pem` (rotated unchanged from `latest`; slots beyond 3 are pruned)
- `utah-installer-latest.{raw.xz,iso}` + `-CHECKSUM` + `-CHECKSUM.sigstore.json` and
  `utah-installer-backup-{1,2,3}.{raw.xz,iso}` + `-CHECKSUM` + `-CHECKSUM.sigstore.json`
  (`publish-utah-installer.yml`; rotated via server-side `rclone copyto`, never `rclone moveto`,
  so neither `latest` nor any backup slot returns 404 during upload or mid-rotation interruption; #572)

The Dakota live ISO and its backups are updated only after the ENOSPC gate, full
install, installed-boot verification, and production ISO smoke boot all pass.
Utah installer files are published only after the Utah end-to-end installer test
passes on the resolved image digest. The test boots the raw medium, completes a GUI
install, unlocks the encrypted system and reaches the desktop, then verifies a
bootc switch and rollback.
When the optional hybrid ISO is published, the test also boots a hybrid ISO built
from the same digest as a CD-ROM and as a USB disk. The published files are rebuilt
from that digest without test credentials after the test passes.

### Verifying a downloaded ISO

The checksum and the ISO are uploaded by the same job with the same credentials, so
the checksum on its own only guards against a corrupted download — anyone who can
write the bucket can replace both consistently (#220). The checksum is therefore
signed with keyless cosign; the signature binds it to a GitHub Actions run of this
repository's publish workflow, which a bucket write cannot forge.

```bash
NAME=dakota-live-latest.iso   # or utah-live-latest.iso
for f in "$NAME" "$NAME-CHECKSUM" "$NAME-CHECKSUM.sigstore.json"; do
  curl -fsSLO "https://projectbluefin.dev/$f"
done

# 1. The checksum was produced by build-iso.yml / build-iso-utah.yml on main.
#    Primary: verify the Sigstore bundle cosign v3 publishes. The identity pin is
#    the same as the command below; keep it exact (#259).
cosign verify-blob "$NAME-CHECKSUM" \
  --bundle "$NAME-CHECKSUM.sigstore.json" \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  --certificate-identity-regexp \
    '^https://github\.com/projectbluefin/dakota-iso/\.github/workflows/build-iso(-utah)?\.yml@refs/heads/main$'

#    Alternative: the legacy separate signature + certificate are still published.
#    cosign verify-blob "$NAME-CHECKSUM" \
#      --signature "$NAME-CHECKSUM.sig" \
#      --certificate "$NAME-CHECKSUM.pem" \
#      --certificate-oidc-issuer https://token.actions.githubusercontent.com \
#      --certificate-identity-regexp \
#        '^https://github\.com/projectbluefin/dakota-iso/\.github/workflows/build-iso(-utah)?\.yml@refs/heads/main$'

# 2. The ISO matches the verified checksum.
sha256sum -c "$NAME-CHECKSUM"
```

Both commands must succeed. Pin the identity exactly as above: a regexp that only
anchors on the organisation would accept a signature from any projectbluefin
workflow (the mistake `scripts/verify-image-signature.sh` fixed in #259).

Named releases (`dakota-live-alpha6.iso` etc.) are signed too: `promote-release.yml`
copies the signed `-CHECKSUM` byte-for-byte with its `.sigstore.json` bundle (and
`.sig`/`.pem` when present), so step 1 is identical — set `NAME` to the release file.
The signed checksum still names the `latest` object it was built as, so step 2 must
feed the signed hash in under the downloaded filename instead of running
`sha256sum -c "$NAME-CHECKSUM"` directly:

```bash
NAME=dakota-live-alpha6.iso
# ...download and run step 1 exactly as above, then:
echo "$(awk '{print $1}' "$NAME-CHECKSUM")  $NAME" | sha256sum -c
```

The `$NAME-SHA256SUMS` file published next to a named release carries the same hash
with the promoted filename for convenience, but it is unsigned; only trust it after
checking its hash matches the verified `-CHECKSUM`.

Dakota backup slots (`dakota-live-backup-1.iso` etc.) keep the signature files of the build
they hold, so they are verified the same way as a named release. The `utah-live-backup-*`
slots carry no signature.

### README table auto-refresh

After a successful Dakota upload, `build-iso.yml` auto-commits a README update:
the `| \`dakota\` |` row is rewritten with the current ISO size, publish date, and a
link to the CI run. This requires `contents: write` permission on the job.

⚠️ Direct uploads from the local host hang (routing issue). Always use R2→R2
server-side copies via rclone for local promotion. See `docs/r2-promotion.md`.

## build-iso-utah.yml

**Triggers:** `workflow_dispatch` only. The monthly schedule (8th 04:00 UTC) was
retired: Utah installs with upstream gnome-setup, not fisherman
(projectbluefin/utah#1569), and `publish-utah-installer.yml` publishes that medium
monthly on the 8th at 05:00 UTC instead. Dispatch stays as a fallback for
`utah-live-latest.iso` until the first medium is published.
**Matrix:** `utah` (active); `bluefin` and `bluefin-lts-hwe` retired in #228.
**Runner:** `ubuntu-26.04`

This workflow uses the same bound-media producer and shipped fisherman consumer
as Dakota. A debug-only copy of the exact production squashfs enables SSH via
`scripts/build-debug-iso.sh`; production media and payload bytes remain unchanged.
It requires strict media preflight at 4 GiB, a complete offline install at 8 GiB,
installed-system boot and btrfs compression/rootflags verification, plus the
production ISO smoke boot, before signing or publishing. Bluefin and Bluefin LTS
matrix entries remain retired and commented out.

### Boot verification: use AHCI, not SCSI CD (2026-06)

The smoke boot uses OVMF + QEMU. GitHub Actions runners have no KVM — they run
`-cpu qemu64` (software emulation). Without KVM, the SCSI bus enumeration in OVMF
is too slow: OVMF never discovers the SCSI CD and falls straight through to PXE boot,
failing with `BdsDxe: No bootable option or device was found`.

**Do not use:**
```yaml
-device virtio-scsi-pci,id=scsi0
-device scsi-cd,drive=iso,bus=scsi0.0
```

**Use instead:**
```yaml
-device ich9-ahci,id=ahci0
-device ide-cd,drive=iso,bus=ahci0.1
```

OVMF reliably auto-discovers AHCI optical drives on q35 regardless of CPU speed.
The local `boot-iso-serial` justfile recipe uses SCSI + KVM (`-accel kvm -cpu host`)
which works, but CI cannot use KVM.

### Adding a new live variant to the matrix

When a new image is ready to publish:
1. Add the matrix entry to `build-iso-utah.yml`
2. Commit the variant files in `<variant>/` and `live/src/<variant>/` in the same PR

## test-luks-install.yml

**Matrix:** `installer_channel: [dev, stable]` (fail-fast: false)
**Timeout:** 120 minutes
**Triggers:** push to main (docs ignored), weekly schedule, `workflow_dispatch`

### Pipeline steps

1. Free disk space
2. Install deps (adds `qemu-system-x86 ovmf socat sshpass`)
3. Configure podman storage (`configure_podman_storage.sh`)
4. Build ISO with `debug=1` and the matrix `installer_channel`
5. Boot live ISO in QEMU (daemonized) + wait for ready
6. SSH into live env, write recipe, run `fisherman` LUKS install
7. Patch BLS entries for dual console (`console=tty0 console=ttyS0`)
8. Boot installed disk, send LUKS passphrase via QEMU monitor
9. Verify boot success via serial log
10. Publish screenshots to the `ci-screenshots` branch

### Configure podman storage script

`.github/scripts/configure_podman_storage.sh` — intelligently selects the storage
driver based on the host filesystem:
- Clears existing podman storage to avoid driver mismatch errors
- On BTRFS: uses the native `btrfs` driver
- On ext4/xfs: uses `overlay`
- Falls back to `vfs` for unknown filesystems

### Screenshots

LUKS test screenshots are published to the `ci-screenshots` branch; the job log prints
their URLs. Key screenshots:
- Live boot (after `DAKOTA_LIVE_READY`)
- Plymouth LUKS passphrase prompt
- Final boot (after passphrase unlock)

`.github/scripts/publish_screenshots.sh` keeps that branch at **one parentless
commit** holding only the newest run, under `luks-e2e/<run id>/<variant>/<channel>/`.
Each publish rebuilds the commit from the current tip, keeping only the current
run's directory (so the other matrix leg's screenshots survive) and dropping
older runs, then force-pushes it with `--force-with-lease` on the tip it read.
A leg that loses the race to the other leg re-reads the tip and retries. The
script creates the branch on first use.

Links in older PR comments stop resolving once a later run publishes.

#### Lesson: committing screenshots through the contents API grows the branch forever (2026-11-22)

The workflow used to `PUT /repos/.../contents/<path>` once per screenshot, which
adds one commit per image per run and never removes anything, so every clone
that fetches all refs downloaded every PNG ever taken (#382). Publish a
replaced orphan commit instead; never append to `ci-screenshots`.

## test-plain-install.yml

**Matrix:** `installer_channel: [dev, stable]` (fail-fast: false); in the merge queue, `[stable]` only
**Timeout:** 120 minutes
**Triggers:** push to main, merge queue, PRs to main (gate only), weekly schedule, `workflow_dispatch`

### Merge-queue gate (#347)

Nothing else that is required builds `live/Containerfile`, and Renovate updates
its base images. So the merge queue runs this workflow's **stable** leg, and the
`Plain E2E gate` job reports one stable check name that can be required:

- **Pull request:** the unit tests and the E2E are skipped (`test.yml` already
  runs the unit tests). The gate passes, so the PR can enter the queue.
- **Merge queue:** `Plain E2E dakota (stable)` runs. The gate passes only if it
  ran and passed. A skipped, failed or cancelled leg fails it.
- **Push, schedule, dispatch:** both legs, as before. The gate doesn't run, so a
  cancelled push run gets no extra failed job for `ci-alert.yml` to count.

The dev leg stays out of the queue. It tests the upstream continuous-dev Flatpak,
not this repo, and a break there must not block every merge. A queued group now
waits about 35 minutes for the E2E, well within the queue's 120-minute timeout.
`tests/test_plain_e2e_gate.py` checks the triggers, the matrix expression and
the gate's script.

This workflow builds a debug Dakota ISO and runs the full plain-install QEMU path
(`just ... plain-test-qemu dakota`) to catch unencrypted installer regressions,
including the tight-memory ENOSPC class.

### E2E exit codes and wall-clock deadline (2026-11-22)

Before this, a hung LUKS or plain lane (Plymouth, a stuck SSH) was killed by
GitHub at `timeout-minutes`, which cancels the `if: always()` uploads, so the
serial logs and screenshots were lost on exactly the runs that needed them,
and every failure was a bare `exit 1`.

`plain-test-qemu` and `luks-test-qemu` now source `scripts/e2e-exit.sh`
(ported from projectbluefin/utah `iso/scripts/e2e-exit.sh`):

| Exit | Meaning |
|---|---|
| 11 | live ISO boot |
| 12 | install (fisherman) |
| 13 | installed-disk boot |
| 14 | LUKS unlock (LUKS lane only) |
| 15 | post-install verification |
| 75 | wall-clock deadline reached; screenshot taken, evidence kept |
| 77 | host dependency missing (`qemu-system-x86_64`, `socat`, `sshpass`) |

Each workflow's "Set the job deadline" step exports `E2E_WALL_CLOCK_DEADLINE`
as job start + `TIMEOUT_MINUTES` − 10 min. **Keep `TIMEOUT_MINUTES` equal to
the job's `timeout-minutes`** (and the plain step's `STEP_TIMEOUT_MINUTES`
equal to its step `timeout-minutes`); `tests/test_e2e_exit.py` enforces it.
When the deadline passes, a watcher signals the harness, which screendumps the
running VM and exits 75; if a child is still blocking after 30 s the watcher
terminates it. The job summary maps the exit code to the phase name.

## scheduled-gui-installer.yml

**Matrix:** `dakota × installer_channel: [dev, stable]` (fail-fast: false)
**Timeout:** 120 minutes
**Triggers:** `workflow_dispatch` only (weekly schedule paused, #119)

This acceptance workflow builds a debug ISO for each installer channel and runs
`just gui-e2e dakota`. The recipe drives the desktop's already auto-launched
installer over the live user's AT-SPI bus, patches the installed boot entries
for serial verification, and boots the target disk. It always uploads serial
logs, screenshots, AT-SPI diagnostics, and guest installer logs. Its token has
only `contents: read` and `packages: read` permissions.

## btrfs-seed-verity.yml

**Trigger:** `workflow_dispatch` only. **Timeout:** 60 minutes. **Publishes:** nothing
(the serial log is the only artifact).

Gate 1 of the btrfs seed/migrate installer qualification (#395). It verifies the
`image_ref` cosign signature with `scripts/verify-image-signature.sh`, then runs
`sudo scripts/btrfs-seed-verity-qemu.sh <pinned ref>`: QEMU boots that image's own
kernel with the image as a read-only 9p root and checks fs-verity on a btrfs seed,
its zram sprout, after migration and on the target alone. Root's podman storage is
bind-mounted onto `/mnt` because the image unpacks to ~10 GB. The job summary lists
each stage and the verdict.

A red run on a kernel without Linux `254e15591ee4` is the expected answer ("not
qualified"), not a broken workflow; that is why it has no schedule and is not in
`ci-alert.yml`. Dispatch it when Dakota ships a candidate kernel. The local
equivalent is `just btrfs-seed-verity-qemu [image]`. Details and the latest result:
[`btrfs-seed-qualification.md`](btrfs-seed-qualification.md).

## Adding a new workflow

All workflow files go in `.github/workflows/`. Before adding:
- Run `actionlint`
- Check matrix `fail-fast: false` for variant builds
- Do not use `installer_channel=dev` in release builds. The scheduled GUI
  acceptance workflow is the explicit exception because it detects installer
  regressions before the stable bundle is published.

## lint.yml: ShellCheck, pinned fetches and workflow audit

Runs ShellCheck on every `.sh` file in the repository. Severity threshold is `warning`
(style/info is ignored). Uses `ludeeus/action-shellcheck@2.0.0`.

Any new shell script must pass ShellCheck before merge. For intentional suppression,
add an inline `# shellcheck disable=SCxxxx` comment with a justification.

The `pinned-fetches` job calls the shared
`projectbluefin/actions/.github/workflows/reusable-pinned-fetches.yml` gate, pinned to a
commit SHA (`# v1`) that Renovate keeps current, as in the other projectbluefin repos. It scans
the repository for fetches pinned to a moving target: download URLs on `latest`/branches,
`curl | sh`-style pipes, `git clone` with no commit SHA, container images by tag with no
`@sha256` digest, and `bootc switch`/`ostree rebase` without a signature policy.
Intentional exceptions go in `.github/pinned-fetches-allowlist.txt` — one rule id or
substring per line, `#` comments allowed. Entries are bare substring matches, so keep them
as narrow as possible.

The job runs in `mode: warn` (findings are reported, never blocking) pending the
[#294](https://github.com/projectbluefin/dakota-iso/issues/294) follow-up that flips it
to `mode: fail` once the findings are cleared or allowlisted.

The `zizmor` job (`Audit GitHub Actions`) runs [zizmor](https://docs.zizmor.sh/audits/)
on the repository with `--offline --min-severity=medium --min-confidence=medium`. The job
fails on a finding, but it is not a required check yet
([#650](https://github.com/projectbluefin/dakota-iso/issues/650) tracks that). It catches,
among other things:

- broad token rights: no `permissions:` block at either level, `read-all`, `write-all`, or
  most write rights set at the top of a multi-job workflow and inherited by a job;
- `secrets: inherit` on a reusable workflow call;
- expressions it rates as risky inside a shell command, such as text an outsider controls.

It does not report unused rights listed in a job's own `permissions:` block, so review
those by hand. It also does not report every expression in a shell command (step outputs,
for example, pass). Accept a finding only with an inline `# zizmor: ignore[rule]` and a
comment that says why.

The E2E workflows (`test-luks-install.yml`, `test-plain-install.yml`) do not clone or
pin fisherman. They build a debug ISO for each `installer_channel` matrix leg and run the
fisherman shipped inside it: the installer Flatpak for that channel (`dev` or `stable`)
carries the binary, and `live/src/configure-live.sh` symlinks it to
`/usr/local/bin/fisherman`. A new fisherman therefore reaches E2E through a new installer
Flatpak build, not through a Renovate update in this repository.

Image pins in `justfile` and `image-installer/build-erofs-medium.sh` use a custom
manager. No built-in manager reads those files, so a `regex` manager matches
`<repo>:<tag>@sha256:<digest>` there. It covers `ghcr.io` and
`registry.fedoraproject.org` refs. When you add an image pin to either file, extend
that manager when the registry is new; `tests/test_renovate_image_pins.py` fails when
a pinned image in them is not matched, because an unmatched pin never receives an
update.

## test.yml — Python Unit Tests

Runs `pytest tests/ -v` against Python 3.11.

> ⚠️ **`pytest tests/` passing does NOT mean the application works.**
> These are static-analysis and unit-level checks only. The real functional gates
> are `test-luks-install.yml` (LUKS E2E) and `test-plain-install.yml` (plain install E2E).
> Never claim a change is verified based on `pytest` alone.

Every `tests/test_*.py` file is collected automatically, so this page does not keep a
per-file list (a hand-maintained table here drifted out of date). To see what is covered,
browse [`tests/`](../tests/) — most modules open with a docstring saying what they guard — or run
`pytest tests/ --collect-only -q`.

Some tests skip themselves when optional tooling is missing. For example,
`tests/test_build_iso_assembly.py` needs `xorriso`/`mtools`; CI installs them so the tests
run, and the skip message names the apt packages to install locally.

Run locally with:
```bash
sudo apt-get install -y xorriso dosfstools mtools squashfs-tools
pip install -r .github/requirements-ci.txt
pytest tests/ -v
```

### Lessons

### Publish workflows must gate `latest` on the last real safety check (2026-06-16)

If a workflow updates `*-latest.iso`, the publish step must come **after** the last
release-significant gate for that artifact — not before it. In practice:

- `build-iso.yml` must wait for ENOSPC, full install, installed-boot verification,
  **and** the final production ISO smoke boot before updating `dakota-live-latest.iso`
- `build-iso-utah.yml` requires the same media-preflight/install/installed-boot
  sequence plus production QEMU smoke boot before updating `utah-live-latest.iso`
- Publish workflows define workflow-level `concurrency` so overlapping manual/scheduled
  runs cannot race each other on the `latest` pointers
- Expensive E2E jobs (`plain-e2e`, `luks-e2e`) depend on `unit-tests` so cheap failures
  stop before QEMU burns runner time

### Bound OCI media replaces runtime export (2026-11-06)

Fisherman v0.5.3 makes `media-input.json` mandatory when `live-iso-mode` exists.
The older producer only embedded containers-storage and therefore failed before
installation. Both producers now embed the existing prepared archive as one OCI
layout; the native consumer verifies all SHA-256 blobs on the canonical read-only
squashfs before any disk operation. Do not remove the marker or weaken validation.

`plain-enospc-gate` no longer watches `OCI export complete` (there is no export).
It executes `scripts/check-live-media.sh` using shipped fisherman with a deliberately
nonexistent `/never-a-device` target. Only exit 1 with the exact disk-stat refusal
is accepted, proving strict media preflight completed without a tmpfs export;
EOF, missing receipt, writable media, corruption and every other failure fail.
This is not installation proof: full install and installed boot are separate gates.

Fixture-backed producer and hardware-target tests run in the unit suite. To test
the real pinned consumer without disks before a production build:

```bash
FISHERMAN_TEST_BINARY=/absolute/path/to/verified-v0.5.3/fisherman \
  pytest tests/test_bound_media_consumer.py -v
```

Use the release asset and SHA-256 in `installer-bundle.lock`; `bwrap` with user
namespaces is required. Cases cover valid/missing/corrupt/writable media and
source/target mismatch. Passing this proves receipt preflight, not a full install.
Then run fresh Dakota and Utah install/installed-boot gates (including LUKS for
encryption) locally before dispatching publish workflows. Record actual ISO byte
sizes: compressed OCI blobs no longer deduplicate per-file against the live OS.
The VFS lessons below describe the historical implementation, not today's layout.


### Double-embedded OCI store inflates ISO to 8 GB (2026-06)

The live container (`live/Containerfile`) already bakes the OCI image into the squashfs
as VFS containers-storage via `configure-live.sh` and `install-flatpaks.sh`.
Building a separate `store.squashfs.img` with `scripts/build-offline-store.sh` and
passing `--store store.squashfs.img` to `build-iso.sh` embeds the same ~4 GB OCI
image **twice** in the final ISO — resulting in ~8 GB instead of ~5.3 GB.

**Fix:** Remove the "Build offline image store squashfs" CI step entirely.
Call `build-iso.sh` without `--store`. This is the correct architecture for the
unified VFS-embedded ISO.

### Release compression for production ISOs (2026-06)

`scripts/build-live-squashfs.sh` defaults to zstd level 3 (`SUPERISO_COMPRESSION=fast`).
CI sets `SUPERISO_COMPRESSION=release` (zstd-19, 1M blocks) in the squashfs build step —
this produces ~20% smaller ISOs at ~5× longer squashfs build time. Always use `release`
for ISOs published to R2. Use `fast` only for local testing.

### sudo-rs drops `sudo -E` — ISO recompressed to zstd-3, +0.7 GB (2026-11-19)

**Symptom:** the published `dakota-live-latest.iso` grew 5.6 GB → 6.3 GB on
ubuntu-26.04 runners. The build log shows `mksquashfs ... (zstd-3)` even though
the step still declares `SUPERISO_COMPRESSION: release`.

**Root cause:** Ubuntu 25.10+/26.04 ships **sudo-rs** as its default `sudo`.
sudo-rs always enables `env_reset` and does not implement `-E`/`--preserve-env`
— the flag is accepted but the step environment never reaches
`scripts/build-live-squashfs.sh`. The script fell back to its `fast` default
(zstd-3, 128 KB blocks) instead of `release` (zstd-19, 1 MB), growing the
squashfs 5.5 GB → 6.2 GB and the ISO 5.6 GB → 6.3 GB — still under the ≤6.5 GB
single-copy target, but ~0.7 GB larger than a release build should be.
`SUPERISO_TMPDIR=/var/iso-build` is dropped by the same mechanism, silently
moving ~12 GB of intermediates back to `/var/tmp` (the ENOSPC landmine below).

**Fix:** pass the vars inside the sudo invocation, where sudo cannot strip them:

```bash
sudo env \
  SUPERISO_COMPRESSION=release \
  SUPERISO_TMPDIR=/var/iso-build \
  bash scripts/build-live-squashfs.sh …
```

Hardcode the values — a `"$SUPERISO_COMPRESSION"` self-reference expands to
empty (→ `fast`) if the step `env:` block is ever removed. CI also asserts the
artifact: `unsquashfs -s <sfs> | grep -q 'Block size 1048576'` (release = 1M
blocks, fast = 128K), so any future env-plumbing break fails the build instead
of silently shipping a zstd-3 ISO.

Applied to `build-iso.yml`, `build-iso-utah.yml`, and the `test-plain-install.yml`
squashfs step (which needs no env, so it drops `-E` outright).

**Rule:** on the ubuntu-26.04 runners never rely on `sudo -E` to carry build
config. Use `sudo env VAR=value bash …` — the same convention already used for
`sudo env PATH="$PATH" just …`.

### installer_channel=dev regression: oci-cache/index.json not found (2026-05)

After the continuous-dev release ~2026-05, fisherman's overlay storage path fails
with `open /var/tmp/oci-cache/index.json: no such file or directory` when composefs+btrfs
is the backend. Root cause: fisherman exports the OCI to scratch but bootc inside the
container cannot see it via the bind mount.

Fix: use `installer_channel=stable`. Keep `build-iso.yml` on stable until
`tuna-os/fisherman#38` is resolved.

### DAKOTA_LIVE_READY not seen when live-ready.service uses journal+console (2026-05)

When `StandardOutput=journal+console`, the output goes to `/dev/console` (not `/dev/ttyS0`).
QEMU serial (`-serial file:...`) captures ttyS0 output only.

Fix: `StandardOutput=tty` + `TTYPath=/dev/ttyS0` for direct serial writes.
CI falls back to SSH connectivity check if the marker is absent.

### Offline install failed: VFS containers-storage missing from CI ISOs (2026-06)

**Symptom:** `fisherman: fatal: ... reference "containers-storage:ghcr.io/projectbluefin/dakota-nvidia:stable" does not resolve to an image ID`

**Root cause:** The CI build called `scripts/build-live-squashfs.sh` without `--oci-image`, so
the live squashfs shipped with an empty `/var/lib/containers/storage`.  The live `recipe.json`
has `local_imgref=containers-storage:ghcr.io/projectbluefin/dakota-nvidia:stable`, which
fisherman treats as authoritative.  When the local store is empty, the install fails even if
the user has a working internet connection (fisherman does not fall back to `docker://`).

**Why local builds were unaffected:** `just iso-sd-boot` always did the squash+skopeo step and
baked the OCI into the squashfs.  CI diverged from this path and the gap was undetected
because CI only validated boot, not install.

**Fix:** `scripts/build-live-squashfs.sh` now accepts `--oci-image <ref>`.  When provided it:
1. Squashes the payload to a single layer via `podman build --squash-all`
2. Runs `skopeo copy` inside the live container (for JSON tar-split compatibility)
3. Copies the populated VFS staging dir into the squashfs root with `cp -a` before mksquashfs

`build-iso.yml` now passes `--oci-image ghcr.io/projectbluefin/dakota-nvidia:stable` and
asserts the embedded store is non-empty before uploading the ISO to R2.

**Invariant:** The CI-built squashfs **must** contain a populated VFS store at
`var/lib/containers/storage` with the `dakota-nvidia:stable` image.  The assertion step
catches any regression before upload.

See issue #78.

### VFS store not captured by mksquashfs when using bind-mount into overlayfs (2026-06)

**Symptom:** `build-live-squashfs.sh --oci-image` runs successfully, VFS store logs 9.1G, but
the squashfs is only ~4.2G (no VFS data) and the assertion fails.

**Root cause:** When `SFS_ROOT` is an overlayfs mount (the default on ext4/XFS CI runners),
the overlayfs filesystem has a different `st_dev` than a bind-mounted directory inside it.
`mksquashfs` respects filesystem boundaries (stops when `st_dev` changes) and silently skips
the bind-mounted VFS tree.

**Fix:** Copy the VFS staging dir into the squashfs root with `cp -a` instead of bind-mounting.
Writes to an overlayfs path go into the overlay upper layer; the resulting files inherit the
overlayfs `st_dev` and are included by mksquashfs.

**Rule:** Never use `mount --bind` to inject data into a directory that will be squash-packed with
mksquashfs when the mount point is overlayfs.  Always copy.

### VFS storage paths don't contain image names — assertion must check vfs-images/ (2026-06)

**Symptom:** Assertion `grep -c "ghcr.io"` on `unsquashfs -lc` output returns 0 even when the
OCI store is correctly embedded.

**Root cause:** VFS containers-storage uses content-addressed hashes for all paths.  Image
names like `ghcr.io/projectbluefin/...` are stored in JSON metadata inside the hash-named
directories, not in the directory paths themselves.  `unsquashfs -lc` shows file paths only,
so grepping for `ghcr.io` always returns 0.

**Correct assertion:** Check for `var/lib/containers/storage/vfs-images` — this directory is
created by containers/storage for every imported image.  If it has entries, the VFS store
was populated.

**Note on mksquashfs deduplication:** The VFS layer is a squashed copy of the same OS as the
live rootfs.  mksquashfs deduplicates identical content blocks, so the squashfs size barely
increases despite embedding 9G of VFS data.  Use inode/file counts to confirm inclusion,
not squashfs file size.

### ENOSPC in skopeo OCI export — containers/storage tmpdir not redirected (2026-06)

**Symptom:** Live ISO installs fail with:
```
reading blob sha256:...: write /var/tmp/container_images_XXXXXXXX: no space left on device
```
The installer correctly sets `TMPDIR=/mnt/fisherman-target/.fisherman-scratch` but the
blob staging file still lands at `/var/tmp`.

**Root cause (3 layers):**
1. `configure-live.sh` writes `/etc/containers/storage.conf` with `driver = "vfs"` but **no
   `tmpdir` line**.
2. `containers/storage` defaults `TMPDir` to `/var/tmp` (hardcoded) when the config has no
   `tmpdir` field.  Setting `$TMPDIR` in the subprocess env is not sufficient — containers/storage
   reads the store config first and uses `/var/tmp` as the unconditional fallback.
3. `/var/tmp` on the live ISO is on the dracut overlayfs (~1.4 GiB writable layer) — too small
   for multi-GiB OCI layer blobs.

**Fix:** `skopeoExportOCI` (fisherman) now reads the current effective `storage.conf`, injects
`tmpdir = "<scratchDir>"`, writes the result to a temp file in the disk-backed scratch dir,
and passes it to skopeo via `CONTAINERS_STORAGE_CONF`.  `$TMPDIR` is retained for belt-and-
suspenders coverage of containers/image's copy-side blob staging.

**Why CI didn't catch it:** The LUKS E2E test runs QEMU with 8 GiB RAM; the overlay tmpfs
is ~4 GiB — large enough for individual blobs in most runs.  On 8 GiB user laptops with the
live environment loaded, free tmpfs headroom is much lower and ENOSPC triggers reliably.

**Prevention:** `plain-test-qemu` (new) runs with `qemu-mem=4096` (4 GiB RAM), which gives
only ~2 GiB overlay tmpfs — reliably reproducing this class of bug.  The test is gated
before R2 upload in `build-iso.yml`.

### build-live-squashfs.sh WORK dir must be on large disk (2026-06)

**Symptom:** `Build live squashfs + boot tar` step fails with:
```
write /usr/lib/locale/.../LC_COLLATE: no space left on device
mkdir /vfs-storage/vfs-layers/tmp: no space left on device
```

**Root cause:** `build-live-squashfs.sh` creates `WORK` at `/var/tmp` by default.
The squash-to-1-layer + VFS embedding writes ~12 GB of intermediates (`payload.oci.tar`
~6 GB + VFS staging ~6 GB).  `/var/tmp` on GitHub-hosted Ubuntu runners sits on the
root filesystem which has ~14 GB free after `jlumbroso/free-disk-space` — not enough
if the image grows at all.

**Fix:** `WORK` now uses `${SUPERISO_TMPDIR:-/var/tmp}`.  In CI, `build-iso.yml`
passes `SUPERISO_TMPDIR=/var/iso-build` inside its `sudo env` command so all
intermediates land on the 119 GB disk-backed path.  Locally the default `/var/tmp`
still applies.

**Prevention:** If squashfs build ENOSPC recurs in CI, verify `SUPERISO_TMPDIR`
is passed inside the `sudo env` command of the `Build live squashfs + boot tar`
step. A step `env:` block does not reach the script on ubuntu-26.04.

### E2E plain install test requires sshd — production ISO has it disabled (2026-06)

**Symptom:** `Plain install E2E` step fails with either:
- `kex_exchange_identification: read: Connection reset by peer` (QEMU user-net accepts TCP, no listener inside guest)
- `ERROR: serial marker seen but SSH not ready after 90 s` (sshd never starts)

**Root cause:** sshd is only enabled in the live ISO when the container is built with
`--build-arg DEBUG=1`.  The production build uses `DEBUG=0`, so no sshd.  The E2E test
uses SSH to invoke fisherman; without sshd the test cannot proceed.

**Fix:** After building the production ISO, a CI step patches the production squashfs:
1. `unsquashfs` the production rootfs (includes the embedded VFS store)
2. Add sshd.service symlink to `multi-user.target.wants`
3. Append `PasswordAuthentication yes` / `PermitEmptyPasswords yes` to sshd_config
4. Set `liveuser` password to `live` via `/etc/shadow` patch
5. `mksquashfs` back with zstd-1 (fast, debug-only)
6. Assemble `output/dakota-debug-live.iso` (uses same boot tar as production)

`plain-boot-qemu-live` in the justfile prefers `output/{{target}}-debug-live.iso`
when present, so CI runs against the debug ISO while R2 gets the production ISO.

**Why the VFS store must stay:** `ghcr.io/projectbluefin/dakota-nvidia` is private;
the live env inside QEMU has no GHCR credentials, so fisherman cannot pull from
network.  The VFS store (embedded in the squashfs) is the only install source.

### flatpak-spawn --host does not forward sandbox env to host process (2026-06)

**Symptom:** fisherman sets `TMPDIR=/mnt/fisherman-target/.fisherman-scratch` and prints
`# TMPDIR=<scratch>` before running skopeo, but the blob staging file is still created
at `/var/tmp/container_images_XXXXXXXX` causing ENOSPC.

**Root cause:** The bootc-installer runs inside a Flatpak.  When runner.go calls
`flatpak-spawn --host skopeo copy ...`, `flatpak-spawn --host` spawns the command in
the HOST mount namespace but does **not** automatically forward the Flatpak sandbox
environment to the spawned host process.  skopeo inherits the host's default env
(no `TMPDIR` set) and uses `/var/tmp` for blob staging.

Setting `cmd.Env` for the `flatpak-spawn` subprocess propagates env vars to
`flatpak-spawn` itself, but not to the command it spawns on the host.

**Fix (fisherman):** `runner.HostArgsWithEnv` injects critical env vars via
`--env=KEY=VALUE` flags in the `flatpak-spawn` args:
```
flatpak-spawn --host --env=TMPDIR=/scratch --env=CONTAINERS_STORAGE_CONF=... skopeo copy ...
```
Released in bootc-installer v2.7.1.

**How to identify:** Look for `# TMPDIR=<path>` in fisherman output followed by
`write /var/tmp/container_images_...: no space left on device`.  The TMPDIR debug
print confirms fisherman set the var correctly, but skopeo ignoring it confirms the
flatpak-spawn env forwarding gap.

### E2E test split into 4 named steps with individual timeouts (2026-06)

**Why:** The original single `plain-test-qemu` step had one monolithic timeout (90 min).
When it expired you had no idea which of the four stages (boot-live, install,
boot-installed, verify) was the bottleneck.

**New structure:**

| Step | Timeout | RAM | Purpose |
|---|---|---|---|
| `E2E 1/4 — Boot live ISO (4 GiB)` | 10 min | 4 GiB | Live env boots, sshd responds |
| `E2E 2/4 — ENOSPC gate: OCI export only (4 GiB)` | 10 min | 4 GiB | skopeo copies blob without ENOSPC (tight ~2 GiB overlay tmpfs) |
| `E2E 3/4 — Full install composefs (8 GiB)` | 60 min | 8 GiB | btrfs+composefs install completes |
| `E2E 4/4 — Boot installed + verify Graphical target (8 GiB)` | 20 min | 8 GiB | Installed system reaches systemd Graphical target |

Total worst-case ceiling: **100 min** (vs. 90 min monolithic), with precise attribution.

Gates 1+2 use 4 GiB to keep the overlay tmpfs tight (~2 GiB) for ENOSPC testing.
Gate 3 switches to 8 GiB for realistic btrfs+composefs install performance.

### Build trigger restored to daily + on-demand (2026-07)

The original `build-iso.yml` ran on every push to `live/**`/`scripts/**`.
Push triggers were removed, and the build schedule was restored to run:
- `schedule: cron '0 3 * * *'` — daily at 03:00 UTC
- `workflow_dispatch` — on demand for releases, hotfixes, or manual triggers

This keeps fresh Dakota image updates flowing daily while preserving on-demand
manual runs. For mid-cycle named releases (e.g. a new alpha), use the manual
promotion flow documented in `docs/r2-promotion.md`.

*(Superseded 2026-12-26 / #623: `build-iso.yml` is now disabled manually on purpose; Dakota ISO publishing moved to `projectbluefin/dakota`.)*

### E2E on push to main: cancel superseded runs, skip doc-only pushes (2026-09-22)

When multiple PRs are merged to `main` in close succession, each merge triggers
the heavy E2E workflows (`test-luks-install.yml` and `test-plain-install.yml`),
which run for 45–104 minutes per build.

**Fix:**
- Added workflow-level `concurrency` with `group: e2e-${{ github.workflow }}-${{ github.event_name }}-${{ github.ref }}` and `cancel-in-progress: ${{ github.event_name == 'push' }}` so subsequent merges cancel superseded builder runs without interrupting scheduled or manual dispatches.
- Added `paths-ignore: ['docs/**', '**/*.md']` to avoid building E2E images for documentation-only changes.
- Invariant guarded by `test_e2e_workflows_define_push_concurrency` in `tests/test_live_build_invariants.py`.
### btrfs composefs install — root cause chain and fixes (2026-06)

**Context:** dakota-nvidia:stable uses GNOME OS / freedesktop-sdk. Its initramfs
(built by the freedesktop-sdk pipeline) includes `btrfs.ko`, `erofs.ko`, `exfat.ko`,
and `squashfs.ko` — but **not** `xfs.ko`. Any attempt to install with `filesystem: xfs`
succeeds but produces a system that drops to emergency mode on first boot because the
initramfs cannot load the XFS driver to mount the root partition.

**Fix:** Set `filesystem: btrfs` everywhere — `live/src/etc/bootc-installer/images.json`,
all justfile install recipes (luks, plain, enospc-gate). `btrfs.ko` IS in the initramfs.

---

**Bug 2 — `images.json` overrides the fisherman CLI recipe**

`fisherman <recipe.json>` reads the recipe for `disk` and `image`, but looks up
`filesystem` from `/etc/bootc-installer/images.json` on the host, not from the recipe
JSON. Changing `"filesystem"` in the CLI recipe has no effect. The canonical place to
set the default filesystem is `images.json` baked into the live container.

---

**Bug 3 — bootc UUID auto-detect fails inside nested containers**

`bootc install to-filesystem` uses `findmnt --mountpoint /target --output UUID` to
discover the root filesystem UUID. Inside fisherman's `podman run --privileged` inner
container, `findmnt` cannot read the udev database (`/run/udev` is not mounted), so
the UUID column is always empty and the install fails with:
```
error: Installing to filesystem: No filesystem uuid found in target root
```

**Fix:** Inject `root-mount-spec = 'LABEL=root'` into the bootc install config before
squashing the OCI payload. fisherman always formats root partitions with `-L root`, so
`LABEL=root` is a stable, reliable mount spec that bypasses UUID detection entirely.

**How injection works** (`payload_build` in `scripts/payload-oci.sh`):
```dockerfile
FROM ${PAYLOAD_IMAGE}
COPY bootc-root-mount.toml /usr/lib/bootc/install/00-defaults.toml
```
built with `podman build --pull=never` (plus `--squash-all` for composefs payloads).
Both `scripts/iso-sd-boot.sh` and `scripts/build-live-squashfs.sh` use it.

---

**Bug 4 — `btrfsSubvolumes: true` + `root-mount-spec` config = missing `rootflags=subvol=@`**

When `btrfsSubvolumes: true` is set in the fisherman recipe, fisherman creates `@`,
`@home`, `@snapshots` subvolumes and remounts with `subvol=@,compress=zstd:1`. bootc
installs the OS into the `@` subvolume. When booting, the initramfs needs
`rootflags=subvol=@` in the kernel cmdline to mount the right subvolume.

bootc DOES add `rootflags=subvol=@` automatically — but ONLY when it discovers the UUID
by itself (the `else` branch). When `root-mount-spec` is provided via config file, the
config branch returns `kargs: Vec::new()` (no `rootflags`). The `kargs` config field
in `[install]` section was tested but is not applied in the `to-filesystem` code path.

**Fix:** Remove `btrfsSubvolumes` entirely. Plain btrfs (root at subvolid=5) works
correctly with composefs. The OS is installed at the btrfs root, `root=LABEL=root`
mounts it, no subvolume flags needed.

---

**Bug 5 — fisherman hostname-fix condition missed new error format**

`fisherman-install.sh` detects hostname-write failures and patches the deployed `/etc/hostname`
manually. The original condition required BOTH `"writing hostname"` AND
`"ostree admin --print-current-dir"` in the fisherman log. New fisherman emits:
```
fisherman: fatal: writing hostname: finding composefs deploy etc: reading composefs deploy base
/mnt/fisherman-target/state/deploy: open /mnt/fisherman-target/state/deploy: no such file or directory
```
No `ostree admin` string → condition failed → install errored despite the OS being
fully installed.

**Fix:** `fisherman-install.sh` now matches `"writing hostname"` AND any of:
- `"ostree admin --print-current-dir"` (old fisherman)
- `"composefs deploy"` or `"state/deploy"` or `"no such file or directory"` (new fisherman)

---

### Lesson: nvidia-drm.modeset=1 required in all boot entries (2026-06)

**Symptom:** Black screen on boot on all NVIDIA hardware. Live ISO appears to hang
after BIOS handoff with no display output.

**Root cause:** `nvidia-drm.modeset=1` was never set in any of the boot entry
locations in `live/src/build-iso.sh`. Without KMS
enabled, the NVIDIA proprietary driver cannot take over the framebuffer from the
BIOS, leaving the screen dark even though the system is running fine.

**Fix:** Added `nvidia-drm.modeset=1` to every boot cmdline entry
(BLS entries and loopback GRUB entries; at the time there were four, two of them
in the since-removed multi-arch path).

**Regression test:** `TestBootCmdline::test_live_build_iso_has_nvidia_drm_modeset`
and `test_dakota_build_iso_has_nvidia_drm_modeset` in `tests/test_live_build_invariants.py`
assert every boot entry line with `root=live:/dev/sr0` contains this parameter.

---

### Lesson: root=live:/dev/sr0 breaks USB flash drive boots (2026-06)

**Symptom:** Black screen on boot on all non-NVIDIA real hardware. ISO boots
fine in QEMU but silently hangs on physical machines.

**Root cause:** `ca7f1e4` switched from `root=live:CDLABEL=DAKOTA_LIVE` to
`root=live:/dev/sr0` to fix CDLABEL detection in the Debian-built initramfs
on GnomeOS kernels. `/dev/sr0` is an optical-drive device node — it only
exists when the ISO is presented via a SCSI CD emulation (QEMU virtio-scsi,
physical optical drive). USB flash drive boots present the ISO as `/dev/sdX`.
Dracut waits indefinitely for `/dev/sr0`, which never appears. With `quiet`
suppressing all output, the result is a permanent, silent black screen.

This affected *every* user booting from USB — the majority of real hardware
users — regardless of GPU.

**Fix:** Use `root=live:LABEL=DAKOTA_LIVE` (blkid-based label scan). `LABEL=`
works on any block device (USB `/dev/sdX`, optical `/dev/sr0`, QEMU
virtio-scsi) without requiring the `cdrom_id` udev helper that broke with
the Debian-built initramfs.

**Why not CDLABEL=:** `CDLABEL=` uses the `cdrom_id` udev helper which is
absent or broken in the Debian-built initramfs on GnomeOS native kernels.
`LABEL=` uses `blkid` which is always present.

**Regression test:** `TestBootCmdline::test_{live,dakota}_build_iso_uses_label_not_cdlabel_or_sr0`
asserts `/dev/sr0` and `CDLABEL=` are banned from all boot entries.

**E2E verified:** `just debug=1 plain-e2e dakota` — full install + installed
system boot passed with `LABEL=DAKOTA_LIVE`.

### Lesson: build-live-squashfs.sh missing root-mount-spec injection → installed system emergency mode (2026-06)

**Symptom:** Installed system boots into emergency mode in CI with
`initrd-parse-etc.service: Failed with result 'start-limit-hit'`.
Local builds (`just iso-sd-boot`) succeed; CI builds (`build-iso.yml`) fail.

**Root cause:** `justfile`'s `iso-sd-boot` recipe injects
`root-mount-spec = 'LABEL=root'` into the squashed payload OCI image via
`buildah copy/run` before embedding it into VFS containers-storage.
`scripts/build-live-squashfs.sh` (used by `build-iso.yml`) squashed the
OCI payload but **skipped this injection**. Without it, `bootc install`
falls back to UUID auto-detect, which calls `findmnt` inside a nested
container where the udev database is inaccessible — UUID is always empty.
The installed BLS entry gets `root=UUID=` with an empty UUID, so the
initrd can't find the root partition → `bootc-root-setup.service` fails
→ `initrd-parse-etc.service` crash-loops → emergency mode.

**Fix:** Added the same `buildah copy/run` injection to
`scripts/build-live-squashfs.sh` immediately after `buildah from` and
before `buildah commit --squash`.

**Rule:** Any time `justfile`'s `iso-sd-boot` injects config into the
squashed OCI payload, `scripts/build-live-squashfs.sh` must apply the
same injection. They must stay in sync.

### Non-composefs variants use OCI layout, not VFS squash (2026-06)

Dakota (composefs) embeds the payload as VFS containers-storage inside the squashfs.
This path does not work for Fedora/Silverblue images (bluefin, bluefin-lts-hwe)
because squashing destroys the ostree commit structure bootc requires, producing:
```
Expected commit object, not File
```

Fix: `build-live-squashfs.sh` resolves `composeFsBackend` per variant — in
`--target` mode from `scripts/variant-config.sh` (`variant_composefs`, the single
host-side authority), in positional mode from the `recipe.json` baked into the
live container — and:
- **composefs = true** (dakota): squash → VFS containers-storage (unchanged)
- **composefs = false** (bluefin/*): store OCI layout directly at `/var/lib/containers/oci-store`

`configure-live.sh` writes the recipe accordingly:
- composefs: `"image": "containers-storage:<ref>"`
- non-composefs: `"image": "oci:/var/lib/containers/oci-store"`

fisherman needs the `bootcDirectOCI` code path (originally landed via
projectbluefin/fisherman dev→prod merge, bootc-installer PR #192) to handle `oci:`
source refs.

### fisherman submodule pin can lag behind dev (2026-09)

`projectbluefin/bootc-installer` and `projectbluefin/fisherman` are retired.
`tuna-os/bootc-installer`'s `fisherman` submodule now points at `tuna-os/fisherman`
(bootc-installer#73). `tuna-os/fisherman` has no `main`/`prod` split — `dev` is both
its default and active line — so there's no branch-sync step to run. The remaining gap
is simpler: the submodule is a pinned SHA, so a fix merged to `tuna-os/fisherman`'s
`dev` still needs the submodule pin in `tuna-os/bootc-installer` bumped and a new
Flatpak release cut before it reaches a dakota ISO.

### ENOSPC report must measure each RAM-backed mount on its own (2026-11-18)

**What failed:** A LUKS E2E run on main (dev installer leg) failed with
`write /run/libpod/alive: no space left on device`; `df` showed `/run` and the
live root (`LiveOS_rootfs`) both at 100%. The "largest entries" report from
`scripts/fisherman-install.sh` listed only `/`, `/usr`, `/var/lib`… and nothing
under `/run`, so the run said which mount filled but not what filled it.

**Why:** the report ran one `du -x / /run /tmp …`. `du` counts each inode once
across all its arguments, and `/` is the overlay over the read-only squashfs,
whose files report the inodes of the writable upper layer stored in `/run`. The
`/` pass consumed those inodes first, so `/run` looked empty, and the squashfs
gigabytes pushed everything else out of the top 25.

**Fix:** never measure `/`; run one `du -xah --max-depth=4` per RAM-backed mount
(`/run`, `/tmp`, `/var/tmp`, `/dev/shm`). The overlay upper layer lives under
`/run`, so files written to the live root show up there.

### Workflow matrix must be kept in sync with variant config files (2026-06)

`build-iso-utah.yml` has a `strategy.matrix` that hardcodes `payload_image`,
`live_target`, `registry`, and `tag` per variant. These same values live in the
variant config files (`bluefin-lts-hwe/payload_ref`, `bluefin-lts-hwe/registry`, etc.).

**They can and do drift independently.**

**Rule:** Every change to a variant config file (`payload_ref`, `registry`, `live_target`)
must be accompanied by the matching matrix update in `build-iso-utah.yml` in the same commit.

**Long-term fix (Design Gate — requires human approval):** Remove the duplication by having
the matrix read config values from the variant files at build time instead of hardcoding them.
Until that refactor lands, keep the matrix and config files in sync manually on every change.

### Organization Standards for GitHub Actions (2026-06-25)

**Policy: The standard is the codebase itself. Use what is in production already.**
Whenever a CI task requires a GitHub Action, your first step is to grep the organization's existing workflows to see what is already used in production. For example, Project Bluefin universally uses `ublue-os/remove-unwanted-software` to free disk space. Use the existing production standard to guarantee cross-repo consistency and prevent redundant third-party dependencies. You do not need to ask or look for a separate rules document if the codebase already shows a clear consensus.

### Utah installer E2E switch candidate must be an older, E2E-promoted digest (2026-12-08)

**What failed:** The monthly `publish-utah-installer.yml` run (`47992058917`, #517) failed all three E2E legs (`raw`, `iso cdrom`, `iso usb`) during Stage 4 (`bootc switch`) with `FAIL: after bootc switch: Flatpaks: missing io.github.maniacx.BudsLink`.

**Why:** `.github/workflows/utah-image-installer.yml`'s `resolve` job picked `--candidate` by listing raw `testing-YYYYMMDD-<sha>` tags on `ghcr.io/projectbluefin/utah`, sorting reverse-lexicographically (`sort -r | head -8`), and taking the first digest unequal to the baseline. Every `Build Utah` run pushes a `testing-YYYYMMDD-<sha>` tag *before* `Post-Testing E2E` validates or promotes it, and within a single day the `<sha>` suffix is random hex rather than chronological. When `publish-utah-installer.yml` tested `utah:stable` (`testing-20261207-22ee0fb`), `candidate()` picked `testing-20261208-f496901` — an unpromoted build newer than `utah:stable` that had dropped `/usr/share/flatpak/preinstall.d/io.github.maniacx.BudsLink.preinstall` (`projectbluefin/utah#1951`, `#1955`). On reboot into that newer image, `flatpak-preinstall.service` synchronized `/var/lib/flatpak` against the candidate's `preinstall.d` and uninstalled `io.github.maniacx.BudsLink`, breaking `raw_e2e.py`'s invariant that `--candidate` is an older image and all baseline baked apps (except `--remove-flatpak`) remain installed.

**The fix:** `.github/workflows/utah-image-installer.yml` now verifies the baseline image with `scripts/verify-image-signature.sh` and resolves `--candidate` via `scripts/resolve-utah-candidate.py`. The resolver selects the chronologically newest `testing-YYYYMMDD-<sha>` digest whose OCI `.created` timestamp is strictly older than the baseline, whose commit carries green `e2e/post-testing/<image>` and `e2e/testsuite/<image>` statuses from `github-actions[bot]` on `projectbluefin/utah`, and whose cosign signature verifies via `scripts/verify-image-signature.sh`. Never edit `image-installer/utah/` directly to work around switch-target drift — that directory is a byte-identical mirror of `projectbluefin/utah`.

### Live ISO publish timeout and non-destructive R2 backup rotation (2026-12-17)

**What failed:** Scheduled `build-iso.yml` run `49965106225` (#570) passed every build, E2E, boot-verification, and signing step, then was cancelled at 120 minutes during `Upload ISO to Cloudflare R2` (earlier slow-runner run `46740327554` also hit the 120-minute cap). Because the rotation step used `rclone moveto` (server-side copy + delete), the mid-rotation cancellation deleted `dakota-live-backup-1.iso` before `dakota-live-latest.iso` finished copying into slot 1; a cancellation two minutes later would have left `dakota-live-latest.iso` itself deleted (404) while the new ISO uploaded.

**Why:** After `#489` moved release squashfs compression to `zstd-19`, normal `build-iso.yml` runs take 70–104 minutes (plus ~10 minutes for R2 backup copies and upload), leaving almost no headroom under `timeout-minutes: 120` when a hosted runner has slower disk/CPU I/O. Meanwhile, `rclone moveto` deletes each source slot before the next copy overwrites it.

**The fix:**
1. Raised `build-and-publish` job `timeout-minutes` from `120` to `180` in both `.github/workflows/build-iso.yml` and `.github/workflows/build-iso-utah.yml`.
2. Replaced `rclone moveto` with `rclone copyto` in both workflows' R2 backup rotation (`backup-2 → backup-3`, `backup-1 → backup-2`, `latest → backup-1`, then upload new ISO over `latest`). Each slot is overwritten atomically on R2 without deleting the source first, eliminating the 404 window during upload and keeping all slots intact if a run is ever interrupted.
3. Pinned both invariants in `tests/test_live_build_invariants.py` (`test_publish_workflows_have_timeout_headroom_for_zstd19_and_e2e` and `test_publish_workflows_rotate_r2_backups_with_copyto_not_moveto`).

**Rule:** Keep `build-iso.yml` and `build-iso-utah.yml` job `timeout-minutes` at least 60 minutes above the sum of their step-level timeouts (`>= 180`), and always rotate R2 backup slots with `rclone copyto`, never `rclone moveto`.

### Dakota nightly ISO build switched off — publishing moved to `projectbluefin/dakota` (2027-01-01)

**What happened:** `build-iso.yml` ("Build and Publish Dakota Live ISO") was disabled manually on 2026-12-26 (`state: disabled_manually`), stopping nightly updates to `dakota-live-latest.iso`. Issue #623 confirmed that the workflow stays switched off on purpose.

**Why:** Dakota's installers now come from [`projectbluefin/dakota`](https://github.com/projectbluefin/dakota) (ruling on #493), which runs its own weekly `Build ISO` workflow (`projectbluefin/dakota#2191`) and publishes [`bluefin-stable-x86_64.iso`](https://projectbluefin.dev/bluefin-stable-x86_64.iso) and [`bluefin-testing-x86_64.iso`](https://projectbluefin.dev/bluefin-testing-x86_64.iso). The Bluefin website and [downloads page](https://docs.projectbluefin.io/downloads) link to `bluefin-stable-x86_64.iso`, not `dakota-live-latest.iso`. Re-enabling `build-iso.yml` would refresh a file those pages no longer offer and, after #615, its first run would permanently prune backup slots numbered above 3.

**Rule:** Keep `build-iso.yml` disabled; do not enable or dispatch it without explicit maintainer approval. Check workflow state directly with:
```bash
gh api repos/projectbluefin/dakota-iso/actions/workflows/build-iso.yml --jq '{name,state,updated_at}'
```
Leave the Utah installer workflows (`publish-utah-installer.yml`, `build-iso-utah.yml`) intact — this repository still builds the Utah installer.
