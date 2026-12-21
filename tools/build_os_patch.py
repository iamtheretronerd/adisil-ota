#!/usr/bin/env python3
"""
Adisil Combi Oven — OS Patch (.tar.gz) Builder for Over-The-Air System Updates.

Creates an `adisil-os-update.tar.gz` bundle ready to pass to `tools/publish_ota.py --system-pkg`.
When approved on the oven's Tesla-style Software Update screen, `/system/bin/adisil_sysupdate.sh`
unpacks and applies any of the following components as root:
  - `boot.img`          : Flashes `/dev/block/by-name/boot` (kernel, ramdisk, hardware boot logos)
  - `bootanimation.zip` : Installs new Android boot animation (`/data/local/bootanimation.zip`)
  - `system.prop`       : Applies `key=value` OS properties (`persist.*` survive reboots)
  - `install.sh`        : Executes custom root shell commands (can even remount `/system` rw)

Examples:
  # Build an OS patch updating the boot animation from a new PNG logo + setting a property:
  python3 tools/build_os_patch.py \
      --logo assets/adisil_logo.png \
      --prop persist.sys.screen_brightness=255 \
      --out os-patch.tar.gz

  # Build an OS patch with a custom root install.sh script:
  python3 tools/build_os_patch.py \
      --script my_os_fix.sh \
      --out os-patch.tar.gz
"""

import argparse
import os
import shutil
import sys
import tarfile
import tempfile
import zipfile


def make_bootanimation_from_logo(logo_path, out_zip):
    try:
        from PIL import Image
    except ImportError:
        sys.exit("Pillow is required for --logo (`pip install pillow` or `uv run --with pillow python3 ...`)")

    logo = Image.open(logo_path).convert("RGBA")
    # Fit inside 289px wide if larger, keeping crisp aspect ratio on 600x1024 vertical screen
    if logo.width > 420:
        new_h = int(round(logo.height * (320 / logo.width)))
        logo = logo.resize((320, new_h), Image.Resampling.LANCZOS)

    canvas = Image.new("RGB", (600, 1024), (0, 0, 0))
    canvas.paste(logo, ((600 - logo.width) // 2, (1024 - logo.height) // 2), logo)

    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
        frame_png = tf.name
    try:
        canvas.save(frame_png, format="PNG", optimize=True)
        # Android bootanimation requires uncompressed ZIP_STORED!
        with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_STORED) as zf:
            zf.writestr("desc.txt", "600 1024 15\nc 0 0 part0\n")
            zf.write(frame_png, "part0/0000.png")
            zf.write(frame_png, "part0/0001.png")
    finally:
        if os.path.exists(frame_png):
            os.unlink(frame_png)


def main():
    ap = argparse.ArgumentParser(description="Build an Adisil OS OTA update (.tar.gz) package.")
    ap.add_argument("--logo", help="PNG logo to generate a vertical 600x1024 black bootanimation.zip")
    ap.add_argument("--bootanim", help="Explicit bootanimation.zip to include")
    ap.add_argument("--boot-img", help="Explicit Rockchip boot.img to flash to /dev/block/by-name/boot")
    ap.add_argument("--prop", action="append", default=[], help="KEY=VALUE line to add to system.prop (repeatable)")
    ap.add_argument("--script", help="Root shell script to run as install.sh during OS update")
    ap.add_argument("--out", required=True, help="Output .tar.gz path, e.g. os-patch.tar.gz")
    args = ap.parse_args()

    if not any([args.logo, args.bootanim, args.boot_img, args.prop, args.script]):
        ap.error("Specify at least one of --logo, --bootanim, --boot-img, --prop, or --script")

    work = tempfile.mkdtemp(prefix="adisil_ospatch_")
    try:
        included = []
        if args.boot_img:
            shutil.copyfile(args.boot_img, os.path.join(work, "boot.img"))
            included.append("boot.img")

        if args.bootanim:
            shutil.copyfile(args.bootanim, os.path.join(work, "bootanimation.zip"))
            included.append("bootanimation.zip")
        elif args.logo:
            make_bootanimation_from_logo(args.logo, os.path.join(work, "bootanimation.zip"))
            included.append("bootanimation.zip")

        if args.prop:
            with open(os.path.join(work, "system.prop"), "w") as pf:
                for p in args.prop:
                    if "=" not in p:
                        sys.exit(f"Invalid --prop '{p}' (expected KEY=VALUE)")
                    pf.write(p.strip() + "\n")
            included.append("system.prop")

        if args.script:
            dst_sh = os.path.join(work, "install.sh")
            shutil.copyfile(args.script, dst_sh)
            os.chmod(dst_sh, 0o755)
            included.append("install.sh")

        with tarfile.open(args.out, "w:gz") as tf:
            for name in included:
                tf.add(os.path.join(work, name), arcname=name)

        sz = os.path.getsize(args.out)
        print(f"✔ Built {args.out} ({sz/1024:.1f} KB) containing: {', '.join(included)}")
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
