#!/usr/bin/python3 -I
"""Opens a USB stick for HeatCut, read-only: usb_stick.py add|remove DEVICE (for example sdb1).

Run as root by heatcut-usb@DEVICE.service, which udev starts when a stick is plugged in and
systemd stops when it is pulled out. HeatCut reads the results (src/heatcut/app/usb.py):

  /run/heatcut-usb/DEVICE.json  its name, or why it cannot be used
  /run/heatcut-usb/DEVICE/      its files

Installed to /opt/heatcut/bin. Uses only Python's standard library.
"""

import json
import re
import subprocess
import sys
from pathlib import Path

FOLDER = Path("/run/heatcut-usb")  # made by the service, readable for HeatCut only
COMMON = "ro,nosuid,nodev,noexec,umask=0022"
KINDS = {
    "vfat": ("vfat", COMMON + ",utf8,shortname=mixed"),
    "exfat": ("exfat", COMMON + ",iocharset=utf8"),
    "ntfs": ("ntfs-3g", COMMON),
}
NAMES = {
    "apfs": "APFS (Mac)",
    "hfsplus": "Mac OS Extended",
    "BitLocker": "BitLocker (encrypted)",
    "iso9660": "a CD image",
}


def disks():
    """All disks with their partitions."""
    columns = "NAME,TYPE,LABEL,FSTYPE,VENDOR,MODEL,MOUNTPOINTS"
    command = ["lsblk", "--json", "--output", columns]
    output = subprocess.run(command, check=True, capture_output=True, text=True).stdout
    return json.loads(output)["blockdevices"]


def everything_on(disk):
    yield disk
    for child in disk.get("children", []):
        yield from everything_on(child)


def write(device, content):
    new = FOLDER / f"{device}.new"
    new.write_text(json.dumps(content))
    new.chmod(0o644)
    new.replace(FOLDER / f"{device}.json")


def add(device):
    disk = next(d for d in disks() if any(p["name"] == device for p in everything_on(d)))
    parts = list(everything_on(disk))
    ours = str(FOLDER) + "/"
    if any(m and not m.startswith(ours) for p in parts for m in p["mountpoints"]):
        print(f"{disk['name']} is in use by this computer itself, so it is left alone.")
        return
    part = next(p for p in parts if p["name"] == device)
    model = " ".join(f"{disk['vendor'] or ''} {disk['model'] or ''}".split())
    about = {"id": device, "name": part["label"] or model or "USB stick"}
    kind = part["fstype"]
    if kind not in KINDS:
        name = NAMES.get(kind, kind)
        problem = f"It is formatted as {name}. Use a stick with FAT32, exFAT or NTFS."
        write(device, {**about, "problem": problem})
        return
    folder = FOLDER / device
    folder.mkdir(exist_ok=True)
    program, options = KINDS[kind]
    command = ["mount", "-t", program, "-o", options, f"/dev/{device}", str(folder)]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode:
        print(result.stderr, file=sys.stderr)
        write(device, {**about, "problem": "It could not be opened. Check it on another computer."})
    else:
        write(device, about)


def remove(device):
    (FOLDER / f"{device}.json").unlink(missing_ok=True)
    folder = FOLDER / device
    # Lazy, because the stick may be gone already.
    while folder.is_mount():
        subprocess.run(["umount", "--lazy", str(folder)], check=True)
    if folder.is_dir():
        folder.rmdir()


if __name__ == "__main__":
    action, name = sys.argv[1:]
    if not re.fullmatch(r"[a-z]+[a-z0-9]*", name):
        sys.exit("This is not the name of a disk.")
    {"add": add, "remove": remove}[action](name)
