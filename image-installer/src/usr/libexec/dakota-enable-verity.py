#!/usr/bin/env python3
"""Turn on fs-verity for every object of a composefs repository.

usage: dakota-enable-verity.py REPOSITORY

An EROFS medium has no fs-verity, so the live session boots with an optional
composefs digest. The installer copies the repository file by file into a new
btrfs; this enables fs-verity (SHA-512, 4 KiB blocks, as bootc's composefs
backend uses) on each object there, so the installed entry's strict digest
holds. Objects that already have it are left alone. The same ioctl as
projectbluefin/dakota's live installer (files/live-iso/installer/daemon.py).

meta.json gets fs-verity last: composefs-rs takes a repository whose
meta.json has fs-verity as one that requires it on every object (and one
whose meta.json lacks it, as on the ext4 or EROFS medium, as insecure, so
`cfs --require-verity` refuses it).
"""
import fcntl
import os
import struct
import sys

FS_IOC_ENABLE_VERITY = 0x40806685
# struct fsverity_enable_arg: version 1, SHA-512 (2), 4096-byte blocks, no salt or signature.
ENABLE_ARG = struct.pack("IIIIQIIQ88x", 1, 2, 4096, 0, 0, 0, 0, 0)


def enable(repository: str) -> int:
    objects = os.path.join(repository, "objects")
    if not os.path.isdir(objects):
        raise SystemExit(f"{repository} has no objects directory")
    meta = os.path.join(repository, "meta.json")
    if not os.path.isfile(meta):
        raise SystemExit(f"{repository} has no meta.json")
    count = 0
    for directory, _, files in os.walk(objects):
        for name in files:
            path = os.path.join(directory, name)
            if os.path.islink(path) or not os.path.isfile(path):
                continue
            count += enable_one(path)
    count += enable_one(meta)
    return count


def enable_one(path: str) -> int:
    """1 if fs-verity was turned on, 0 if the file already had it."""
    fd = os.open(path, os.O_RDONLY)
    try:
        fcntl.ioctl(fd, FS_IOC_ENABLE_VERITY, ENABLE_ARG)
        return 1
    except FileExistsError:
        return 0
    finally:
        os.close(fd)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    print(f"fs-verity enabled on {enable(sys.argv[1])} files (objects and meta.json)")
