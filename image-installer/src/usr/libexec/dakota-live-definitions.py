#!/usr/bin/env python3
import json
import pathlib
import sys


# A read-only medium root (EROFS, compressed) cannot be block-copied into a
# writable system: the installed root is a new btrfs filled with the medium
# root's files, the composefs repository, its deployment and the baked /var.
# /sysroot is where bootc's initramfs mounted that physical root.
FILE_COPY_FSTYPES = {"erofs"}
FILE_COPY_SOURCE = "/sysroot"
# That medium's ESP is only as large as its files (an uncompressed ISO would
# carry every empty byte), so the installed ESP is a new vfat of the size
# bootc gives a fresh install, filled from the medium's ESP, which
# dakota-live-definitions mounts read-only here.
ESP_COPY_SOURCE = "/run/dakota-live/esp"
INSTALLED_ESP_BYTES = 2 * 1024 ** 3


def render_definitions(table, root_node, tpm2=False, bios_type="21686148-6449-6e6f-744e-656564454649",
                       root_fstype=""):
    data = table.get("partitiontable", table)
    esp_type = "c12a7328-f81f-11d2-ba4b-00a0c93ec93b"
    parts = [part for part in data["partitions"] if part["type"].lower() != bios_type]
    roots = [part for part in parts if part["node"] == root_node]
    esps = [part for part in parts if part["type"].lower() == esp_type]
    if len(parts) != 2 or len(roots) != 1 or len(esps) != 1 or roots == esps:
        raise ValueError("expected exactly one source ESP and one distinct root partition")
    sector = data.get("sectorsize", 512)
    definitions = {}
    for index, part in enumerate(parts, start=1):
        ptype = part["type"].lower()
        file_copy = root_fstype in FILE_COPY_FSTYPES
        if part["node"] == root_node and file_copy:
            lines = ["[Partition]", f"Type={ptype}", "Format=btrfs", f"CopyFiles={FILE_COPY_SOURCE}:/"]
        elif file_copy:
            lines = ["[Partition]", f"Type={ptype}", "Format=vfat", f"CopyFiles={ESP_COPY_SOURCE}:/"]
        else:
            lines = ["[Partition]", f"Type={ptype}", f"CopyBlocks=/dev/disk/by-partuuid/{part['uuid'].lower()}"]
        if part.get("name"):
            lines.append(f"Label={part['name']}")
        if part["node"] == root_node:
            lines.append("Encrypt=key-file+tpm2" if tpm2 else "Encrypt=key-file")
            if tpm2:
                lines.append("TPM2PCRs=7")
        else:
            size = INSTALLED_ESP_BYTES if file_copy else part["size"] * sector
            lines += [f"SizeMinBytes={size}", f"SizeMaxBytes={size}"]
        definitions[f"{index:02d}-copy.conf"] = "\n".join(lines) + "\n"
    return definitions


def write_definitions(out_dir, disk_table_json, root_node, tpm2, root_fstype=""):
    table = json.loads(disk_table_json)["partitiontable"]
    out = pathlib.Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    rendered = render_definitions(table, root_node, tpm2, root_fstype=root_fstype)
    for name, content in rendered.items():
        (out / name).write_text(content)


if __name__ == "__main__":
    if len(sys.argv) not in (4, 5):
        raise SystemExit("usage: live-definitions.py <out-dir> <root-node> <tpm2-flag> [<root-fstype>]")
    write_definitions(sys.argv[1], sys.stdin.read(), sys.argv[2], sys.argv[3] == "1",
                      sys.argv[4] if len(sys.argv) == 5 else "")
