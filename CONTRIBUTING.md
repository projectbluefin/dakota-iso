# CONTRIBUTING

Thanks for helping out!

`dakota-iso` builds the bootable live ISO for [Dakota](https://github.com/projectbluefin/dakota), including the live environment and installer wiring. Changes here affect the bootable installer path — test locally before pushing.

## Before you start

Read `AGENTS.md` and the relevant skill file in `docs/` before making changes.
The docs are the source of truth for build quirks, disk space requirements, and CI constraints.

## Prerequisites

- `podman` (rootless)
- `xorriso` (via brew: `brew install xorriso`, or distro package)
- `mtools` (via brew or distro)
- `cosign` and `jq` — `just container` / `just iso` verify the cosign signature of the live base image before building (a pinned cosign is fetched automatically if missing)
- ~25 GB free disk space on `/var` (not `/tmp` — tmpfs is too small)
- See [`docs/build.md`](docs/build.md) for full setup details

## Local build workflow

```bash
git clone https://github.com/projectbluefin/dakota-iso
cd dakota-iso
just iso-sd-boot dakota         # full ISO build
just boot-iso-serial dakota     # boot + smoke test in QEMU
```

## PR workflow

All PRs target `main`. PRs require:
- A description of what changed and why
- Evidence that the ISO built and booted (or explicit statement it's a docs/ci-only change)
- Both AI attribution trailers if AI-assisted (see `AGENTS.md`)

```bash
gh pr create --repo projectbluefin/dakota-iso --base main
```

## CI

These workflows run on PRs:
- `lint.yml`: ShellCheck, the pinned-fetches check and the workflow audit (zizmor)
- `test.yml` — Python unit tests (`pytest tests/`)
- `smoke-test.yml` — minimal smoke test
- `test-plain-install.yml` — reports the `Plain E2E gate` check; the plain install E2E itself runs in the merge queue
- `utah-image-installer.yml` — only for PRs that change `image-installer/utah/`, that workflow, or `tests/test_utah_image_installer.py`

The legacy Dakota publish workflow (`build-iso.yml`) is switched off on purpose (#623): Dakota ISO downloads have moved to [`projectbluefin/dakota`](https://github.com/projectbluefin/dakota) ([`bluefin-stable-x86_64.iso`](https://projectbluefin.dev/bluefin-stable-x86_64.iso)). This repository still publishes the Utah installer (`publish-utah-installer.yml` monthly, `build-iso-utah.yml` on demand). The LUKS and plain install E2E tests run on push to `main` (docs-only changes are skipped) and weekly. See [`docs/ci.md`](docs/ci.md).

## Related repos

- [`projectbluefin/dakota`](https://github.com/projectbluefin/dakota) — source images this repo packages into ISOs
- [`projectbluefin/common`](https://github.com/projectbluefin/common) — shared OCI layer, org-level factory docs
- [`tuna-os/bootc-installer`](https://github.com/tuna-os/bootc-installer) — the Flatpak installer bundled in the live ISO

Useful validation steps:
```bash
just container dakota
just boot-iso-serial dakota
```
`just boot-iso-serial <target>` is the quickest local smoke test for a bootable ISO.

## Repo notes
- Key scripts: `live/src/build-iso.sh` and `live/src/configure-live.sh`
- The `justfile` is the canonical interface for local work
- Prefer small, surgical changes: this repo feeds the Dakota installer media

## Pull requests
- Open PRs against `main`
- Use Conventional Commits (`docs:`, `fix:`, `feat:`, etc.)
- In the PR description, say what you built locally and how you verified boot/install behavior
- If you touch build logic or installer behavior, test the resulting ISO before pushing

Use the shared [label workflow](https://github.com/projectbluefin/common/blob/main/docs/skills/label-workflow.md)
and Prow commands: humans triage with `/triage accepted`, review with `/lgtm`,
and approve with `/approve`. Never write to `ublue-os/*`.
