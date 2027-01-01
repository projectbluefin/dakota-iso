# Variants

How the Dakota ISO build target works.

## Scope: dakota and utah

This repo still builds and publishes the Utah installer (`publish-utah-installer.yml` monthly and `build-iso-utah.yml` on demand). Dakota ISO publishing moved to [`projectbluefin/dakota`](https://github.com/projectbluefin/dakota) ([`bluefin-stable-x86_64.iso`](https://projectbluefin.dev/bluefin-stable-x86_64.iso)), and `build-iso.yml` here is switched off on purpose (#623). The `bluefin` and `bluefin-lts-hwe` ISO builds are
retired (#228): their matrix entries in `build-iso-utah.yml` (renamed from `build-iso-bluefin.yml`)
are commented out and they are not promotable. Scripts and `live/src/<variant>/` config are kept so a variant can be revived.

| Surface | State |
|---|---|
| `test-luks-install.yml` matrix | `variant: [dakota]`; `stable` / `lts` kept as a comment |
| `test-plain-install.yml` matrix | `variant: [dakota]`; `stable` / `lts` kept as a comment |
| `build-iso-utah.yml` | **active**, `workflow_dispatch` only (monthly schedule retired — the monthly Utah publish moved to `publish-utah-installer.yml`, 8th 05:00 UTC); matrix builds `utah` — `bluefin` / `bluefin-lts-hwe` entries retired as comments |
| `build-iso.yml` (dakota) | **disabled manually** (#623) — kept off on purpose; Dakota ISO publishing moved to [`projectbluefin/dakota`](https://github.com/projectbluefin/dakota) ([`bluefin-stable-x86_64.iso`](https://projectbluefin.dev/bluefin-stable-x86_64.iso)) |
| Required on `main` (ruleset `main — review policy`) | 1 approving review; status check `ShellCheck` |

Retired bluefin builds stay off because their matrix entries are commented out, not because
the workflow is disabled — `build-iso-utah.yml` is still enabled for on-demand Utah builds
(`workflow_dispatch` only).

### Reviving a variant

1. Uncomment the variant in the `test-luks-install.yml` / `test-plain-install.yml` matrix.
2. For the bluefin ISO build, uncomment the variant's matrix entry in `build-iso-utah.yml`
   and re-add it to the `promote-release.yml` choices.
3. Add the corresponding `LUKS E2E <variant> (<channel>)` contexts to the
   `main — review policy` ruleset.

The `stable` and `lts` legs were red at the time of the change — `sshpass` got
`Permission denied, please try again.` against the live VM (issues #155, #161,
#163). Reviving them means fixing that first.

## Current build

| Variant | Live env image | Payload (offline store) | Bootloader | Composefs | Filesystem | State |
|---|---|---|---|---|---|---|
| `dakota` | `projectbluefin/dakota-nvidia:stable` | same | systemd-boot | yes | btrfs | publishing moved to [`projectbluefin/dakota`](https://github.com/projectbluefin/dakota) (`build-iso.yml` disabled manually, #623; E2E workflows still test this target) |
| `utah` | `projectbluefin/utah:stable` | same | grub2 (live ESP systemd-boot, Secure Boot off) | no | btrfs | active (`workflow_dispatch` only; monthly publish moved to `publish-utah-installer.yml`, 8th 05:00 UTC) |
| `bluefin` | `projectbluefin/bluefin-nvidia:stable` | same | grub2 | no | btrfs | retired |
| `bluefin-lts-hwe` | `projectbluefin/bluefin-lts-hwe-nvidia:stable` | same | grub2 | no | btrfs | retired |

**All variants default to btrfs. XFS is offered as a user-selectable installer option only for the non-composefs variants (`utah`, `bluefin`, `bluefin-lts-hwe`); Dakota uses composefs, which needs fs-verity, so it cannot install to XFS.**

There is one unified ISO: `dakota-live.iso`.

| Build target | `payload_ref` | Live boot | Offline install |
|---|---|---|---|
| `dakota` | `ghcr.io/projectbluefin/dakota-nvidia:stable` | NVIDIA live env | NVIDIA VFS store (auto-rebases to non-NVIDIA on first upgrade) |

CI and local builds both use `just iso-sd-boot dakota`. There is no separate `dakota-nvidia`
build target — the `dakota/live_target` file points to `dakota-nvidia` to select the right
container image.

## How the build target works

The `dakota/` directory contains two files:

```
dakota/
  payload_ref    ← ghcr.io/projectbluefin/dakota-nvidia:stable
  live_target    ← dakota-nvidia
```

The justfile reads `<target>/payload_ref` for the OCI image to embed and `<target>/live_target`
for the container build arg. The live container is built from `live/Containerfile` with
`--build-arg TARGET=<live_target>`:

```makefile
container target:
    podman build \
        --build-arg TARGET={{live_target}} \
        -t {{target}}-installer -f ./live/Containerfile ./live
```

The installer configs inside the ISO (`images.json`, `recipe.json`) are patched at
build time to reference the correct image via `configure-live.sh`.
The same script names the live session after the variant: `TARGET=utah` gives
"Utah Installer" and the hostname `utah-live`. It does not use `distro_name` from
`recipe.json`, because that is "Bluefin" for Dakota.

## Reading variant config: `scripts/variant-config.sh`

Every host-side read of per-variant config goes through one file,
`scripts/variant-config.sh`. Source it and call a function — do not `cat` the
config files inline:

```bash
source scripts/variant-config.sh          # from the repo root

variant_live_target dakota                # → dakota-nvidia
variant_tag dakota                        # → stable
variant_registry dakota                   # → projectbluefin
variant_bootloader_variant dakota         # → dakota   (live_target minus -nvidia/-nvidia-open)
variant_composefs dakota                  # → true     (live/src/<bootloader-variant>/composefs)
variant_bootloader dakota                 # → systemd  (live/src/<bootloader-variant>/bootloader)
variant_bootloader_recipe bluefin         # → grub2    (fisherman's spelling of "grub")
variant_composefs_json bluefin            # → false    (for a recipe.json field)
```

Two things this centralises:

1. **The default set.** `live_target` defaults to the variant name, `tag` to
   `stable`, `registry` to `projectbluefin`, `composefs` to `true`, and
   `bootloader` to `systemd`. Those five defaults are now stated once. They
   were previously restated at each call site, so adding a key or changing a
   default meant finding every copy.

2. **The namespace-B key derivation.** `composefs` and `bootloader` do *not*
   live under `live/src/<variant>/` — they live under `live/src/<live_target
   minus the -nvidia/-nvidia-open suffix>/`, because a variant can build its
   live environment from an NVIDIA image while sharing bootloader config with
   the non-NVIDIA one. That is why `lts` reads `live/src/bluefin-lts-hwe/`.
   Getting this wrong returns defaults rather than an error, so it is worth
   having in exactly one place.

`payload_ref` and `live_title` are deliberately *not* exposed: `payload_ref`
has no default (callers hard-error when it is missing) and `live_title` is
free text that must not be whitespace-stripped.

### Config keys

Each key lives in exactly one place. A file anywhere else is not read.

| Key | Location | Read by | Required | Default when absent |
|---|---|---|---|---|
| `payload_ref` | `<variant>/` | `justfile`, `scripts/*.sh` | yes (hard error) | — |
| `live_target` | `<variant>/` | `variant_live_target` | no | variant name |
| `live_title` | `<variant>/` | `scripts/iso-sd-boot.sh` | no | — |
| `live_label` | `<variant>/` | `scripts/iso-sd-boot.sh`, workflows | no | `DAKOTA_LIVE` |
| `registry` | `<variant>/` | `variant_registry` | no | `projectbluefin` |
| `tag` | `<variant>/` | `variant_tag` | no | `stable` |
| `composefs` | `live/src/<bootloader-variant>/` | `variant_composefs`, `configure-live.sh` | no | `true` |
| `bootloader` | `live/src/<bootloader-variant>/` | `variant_bootloader`, `configure-live.sh` | no | `systemd` |
| `base_imgref` | `live/src/<bootloader-variant>/` | `configure-live.sh` | no | `ghcr.io/projectbluefin/dakota:stable` |
| `nvidia_imgref` | `live/src/<bootloader-variant>/` | `configure-live.sh` | no | `ghcr.io/projectbluefin/dakota-nvidia:stable` |
| `images.json` | `live/src/<bootloader-variant>/` | `configure-live.sh` | no | `live/src/etc/bootc-installer/images.json` |
| `recipe.json` | `live/src/<bootloader-variant>/` | `configure-live.sh` | no | `live/src/etc/bootc-installer/recipe.json` |
| `flatpaks` | `live/src/<bootloader-variant>/` | `install-flatpaks.sh` | no | `live/src/flatpaks` |
| `configure-live.d.sh` | `live/src/<bootloader-variant>/` | `configure-live.sh` | no | no hook |

`dakota` has no `live/src/dakota/` directory: every `live/src` default above is
the Dakota value. `tests/test_live_build_invariants.py` fails if a namespace-A
key (`payload_ref`, `live_target`, `live_title`, `registry`, `tag`) or the
unread `flatpak_var_path` reappears under `live/src/`. The installer reads
`flatpak_var_path` from `images.json`.

## Adding a custom build target

For local testing, create a directory with `payload_ref` and, usually,
`live_target`. Two images are checked before anything is built:

- `payload_ref` is the image the ISO installs. A `ghcr.io/projectbluefin/`
  image must carry a valid project signature.
- The live environment is built from `ghcr.io/<registry>/<live_target>:<tag>`.
  The defaults are registry `projectbluefin`, `live_target` = the directory
  name, and tag `stable`. Its signature is always checked.

`scripts/verify-image-signature.sh` accepts only the image families listed in
its `signing_repository()` function (`utah`, `dakota`, `bluefin-lts`,
`bluefin`, and names that start with one of those followed by `-`). Any other
image is refused with `no known signing repository for image`. To build for a
new image family, add it to `signing_repository()` first.

Example: a target that builds the same images as `dakota/`:

```bash
mkdir my-variant
echo 'ghcr.io/projectbluefin/dakota-nvidia:stable' > my-variant/payload_ref
echo 'dakota-nvidia' > my-variant/live_target
just iso-sd-boot my-variant
```

Output: `output/my-variant-live.iso`

## `images.json` — catalog lock

`live/src/etc/bootc-installer/images.json` locks the installer to show only the
available image choices. Key fields:

```json
{
  "name": "Dakota",
  "imgref": "ghcr.io/projectbluefin/dakota:latest",
  "bootloader": "systemd",
  "filesystem": "btrfs",
  "composefs": true,
  "needs_user_creation": false,
  "flatpak_var_path": "state/os/default/var"
}
```

- `bootloader: "systemd"` — installs systemd-boot, not GRUB
- `composefs: true` — enables composefs backend
- `needs_user_creation: false` — GNOME Initial Setup handles user creation at first boot
- `flatpak_var_path` — where installer places Flatpak data on the installed system

---

## Lessons

### payload_ref must not have trailing whitespace (2026-05)

The justfile strips whitespace with `tr -d '[:space:]'`, but if a script reads
`payload_ref` directly without stripping, trailing newlines cause `podman pull`
to fail with an invalid reference error. Always strip when reading payload_ref:

### Templating a variant for an unpublished image (2026-06)

Create all variant files and commit them, but add the CI matrix entry **commented out**
in `build-iso-utah.yml`. This keeps files reviewable without breaking CI.
When the image is published, enabling it is a single-line uncomment.

### Fedora/Silverblue-based variants: grub2 + no composefs (2026-06)

Bluefin and bluefin-lts-hwe are Fedora Silverblue bootc images. Key differences from Dakota:
- `bootloader: grub2` — fisherman skips `--bootloader` flag (grub2 is the default; only `systemd` needs explicit flag)
- `composefs: false` — ostree-native path; `ostree.final-diffid` annotation must be **removed** after squash (not updated)
- `filesystem: btrfs` for ALL variants (bluefin, bluefin-lts-hwe, dakota)
- `flatpak_var_path: var/lib/flatpak` — Silverblue stores flatpaks at the root, not in a deployment subdir
- `/usr/local` is a dangling symlink on Silverblue at build time — always write installer files to `/usr/share/`, not `/usr/local/`
```bash
cat <variant>/payload_ref | tr -d '[:space:]'
```

### Dead image refs — ublue-os org (2026-06)

`ublue-os` image names are legacy. All active images live under `ghcr.io/projectbluefin/`.
`bluefin-gdx` does not exist in `projectbluefin` — never use it.
`projectbluefin/bluefin-lts` publishes no standalone `-nvidia` image; the nvidia/HWE
variant is `bluefin-lts-hwe-nvidia:stable`. Always verify with:
```bash
skopeo list-tags docker://ghcr.io/projectbluefin/<image>
```
or read `execute-release.yml` in the source repo.

### systemd-boot title is controlled by live_title file (2026-06)

Each variant directory contains a `live_title` file whose contents appear verbatim
as the boot menu entry in systemd-boot and loopback.cfg:

```
bluefin/live_title          → Bluefin Live
bluefin-lts-hwe/live_title  → Bluefin LTS HWE Live
dakota/live_title            → Dakota Live
```

`build-iso.sh` accepts `--title <string>`; the justfile reads `<target>/live_title`
and passes it. To customise the title for a new variant, create a `live_title` file
in the variant directory.

### Non-composefs (ostree) offline storage: overlay additional store vs VFS size explosion (2026-06-24)

When building ISOs for non-composefs (ostree/bootcDirect) targets:
1. **Squashing is prohibited**: Squashing the payload image flattens the filesystem layer and breaks bootc's ostree unencapsulation (corrupts hardlinks, leading to `Expected commit object, not File` and missing `ostree.final-diffid` annotations).
2. **VFS size explosion**: Storing the image unsquashed in a VFS-format containers-storage additional store replicates and inflates all ~120 layers, causing `no space left on device` and OOM errors during build or installation.
3. **The Solution**: Build an unsquashed `oci-archive` payload and import it into an `overlay`-driver additional store (`/usr/lib/containers/storage`) inside the live squashfs root. To boot and run natively on EL10/LTS host kernels (which lack native overlay-on-overlay support), configure the live ISO's `/etc/containers/storage.conf` to use `fuse-overlayfs` as the mount program:
   ```toml
   [storage]
   driver = "overlay"
   additionalimagestores = ["/usr/lib/containers/storage"]

   [storage.options.overlay]
   mount_program = "/usr/bin/fuse-overlayfs"
   ```
4. **Fisherman targetImgref**: Ensure that `targetImgref` is populated in the fisherman recipe JSON. If omitted, fisherman's direct-mode path runs bootc without the `--source-imgref` argument, failing with `Either --source-imgref must be defined or this command must be executed inside a podman container`.

## Utah gnome-setup medium (experimental)

`image-installer/utah/` is a second, non-publishing Utah medium: a raw disk that
installs by block copy through gnome-setup. It shares nothing with the live ISO
build. See [`image-installer/utah/README.md`](../image-installer/utah/README.md)
for what must hold before it replaces the copy in `projectbluefin/utah`.

### The Utah medium is a mirror: resync it, never edit it (2026-11-26)

Every file under `image-installer/utah/` except its README is byte-identical
to `projectbluefin/utah` `main` at the commit the README names. Renovate
bumped digests in the copy (#415, #416, #419, #420) while Utah fixed the live
initramfs (utah#1572) and ported the installed-system checks (utah#1591), so
the copy drifted both ways. Fix: Renovate is off for that directory
(`renovate.json`), and a change reaches it only by a resync from Utah, checked
with the README's command. `raw_e2e.py` reads helpers at Utah-relative paths
(`REPO = iso/raw/../..`): when Utah makes it read a new file, mirror that file
at the same path in the same resync, or the E2E fails on a missing helper.
