#!/usr/bin/env python3
"""Turn on fs-verity for every object of a composefs repository.

usage: dakota-enable-verity.py REPOSITORY

An EROFS medium has no fs-verity, so the live session boots with an optional
composefs digest. The installer copies the repository file by file into a new
btrfs; this enables fs-verity (SHA-512, 4 KiB blocks, as bootc's composefs
backend uses) on each object there, so the installed entry's strict digest
holds. Objects that already have it are left alone. The same ioctl as
projectbluefin/dakota's live installer (files/live-iso/installer/daemon.py).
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
    count = 0
    for directory, _, files in os.walk(objects):
        for name in files:
            path = os.path.join(directory, name)
            if os.path.islink(path) or not os.path.isfile(path):
                continue
            fd = os.open(path, os.O_RDONLY)
            try:
                fcntl.ioctl(fd, FS_IOC_ENABLE_VERITY, ENABLE_ARG)
                count += 1
            except FileExistsError:
                pass
            finally:
                os.close(fd)
    return count


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    print(f"fs-verity enabled on {enable(sys.argv[1])} objects")
