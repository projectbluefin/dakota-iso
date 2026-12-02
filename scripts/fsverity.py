#!/usr/bin/env python3
"""Enable and measure fs-verity through the kernel ioctls (a subset of fsverity-utils).

Dakota ships no `fsverity` binary, so btrfs-verity-probe.sh and
btrfs-seed-verity-check.sh fall back to this on a Dakota guest:

    fsverity.py enable [--hash-alg=sha256|sha512] FILE
    fsverity.py measure FILE...    # "<alg>:<hex digest> FILE", as fsverity-utils prints

Merkle tree blocks are 4096 bytes and no salt is used, the fsverity-utils
defaults; bootc's composefs objects use sha512.
"""

import argparse
import fcntl
import os
import struct
import sys

# include/uapi/linux/fsverity.h
FS_IOC_ENABLE_VERITY = 0x40806685  # _IOW('f', 133, struct fsverity_enable_arg)
FS_IOC_MEASURE_VERITY = 0xC0046686  # _IOWR('f', 134, struct fsverity_digest)
HASH_ALGS = {"sha256": 1, "sha512": 2}
BLOCK_SIZE = 4096
MAX_DIGEST_SIZE = 64
# struct fsverity_enable_arg: version, hash_algorithm, block_size, salt_size,
# salt_ptr, sig_size, __reserved1, sig_ptr, __reserved2[11] (128 bytes).
ENABLE_ARG = struct.Struct("=IIIIQIIQ11Q")
# struct fsverity_digest: digest_algorithm, digest_size, then the digest.
DIGEST_HEADER = struct.Struct("=HH")


def enable_arg(hash_alg):
    return ENABLE_ARG.pack(1, HASH_ALGS[hash_alg], BLOCK_SIZE, 0, 0, 0, 0, 0, *([0] * 11))


def enable(path, hash_alg):
    # The kernel refuses a file that is open for writing anywhere.
    fd = os.open(path, os.O_RDONLY)
    try:
        fcntl.ioctl(fd, FS_IOC_ENABLE_VERITY, enable_arg(hash_alg))
    finally:
        os.close(fd)


def measure(path):
    buf = bytearray(DIGEST_HEADER.pack(0, MAX_DIGEST_SIZE) + bytes(MAX_DIGEST_SIZE))
    fd = os.open(path, os.O_RDONLY)
    try:
        fcntl.ioctl(fd, FS_IOC_MEASURE_VERITY, buf, True)
    finally:
        os.close(fd)
    alg, size = DIGEST_HEADER.unpack_from(buf)
    names = {v: k for k, v in HASH_ALGS.items()}
    return f"{names.get(alg, f'alg{alg}')}:{buf[DIGEST_HEADER.size:DIGEST_HEADER.size + size].hex()}"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    en = sub.add_parser("enable", help="enable fs-verity on FILE")
    en.add_argument("--hash-alg", default="sha256", choices=sorted(HASH_ALGS))
    en.add_argument("file")
    me = sub.add_parser("measure", help="print the fs-verity digest of each FILE")
    me.add_argument("files", nargs="+")
    args = ap.parse_args(argv)
    try:
        if args.command == "enable":
            enable(args.file, args.hash_alg)
        else:
            for path in args.files:
                print(f"{measure(path)} {path}")
    except OSError as e:
        print(f"fsverity.py: {args.command}: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
