#!/usr/bin/env python3
"""
Adisil Combi Oven — Git-Backed OTA System & App Update Publisher.

Publishes an App update (APK), an OS-level System update (tar.gz containing
boot.img / bootanimation.zip / system.prop / install.sh), or both (plus an
optional rebuilt factory .img for manufacturing) to:
  https://github.com/iamtheretronerd/adisil-ota

Examples:
  # 1. App-only OTA update (95% of releases — no .img rebuild needed):
  python3 tools/publish_ota.py \
      --app-version 2.1.0 \
      --apk /path/to/app-release.apk \
      --highlight "Faster pre-heat temperature ramp" \
      --notes "Recommended software update for all Adisil Combi Oven panels."

  # 2. OS / Firmware-only OTA update (built with tools/build_os_patch.py):
  python3 tools/publish_ota.py \
      --os-version 2026.12.2 \
      --system-pkg os-patch.tar.gz \
      --reboot \
      --highlight "Updated boot graphics & display settings"

  # 3. Combined App + OS System Update (plus optional factory .img upload):
  python3 tools/publish_ota.py \
      --app-version 2.1.0 --apk /path/to/app-release.apk \
      --os-version 2026.12.2 --system-pkg os-patch.tar.gz --reboot \
      --factory-img Adisil_CombiOven_v2.1.0.img \
      --highlight "Full software & OS update"
"""

import argparse
import base64
import datetime
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile

REPO = "iamtheretronerd/adisil-ota"
MANIFEST_PATH = "ota-manifest.json"


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(8 * 1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def run_gh(args, check=True):
    p = subprocess.run(["gh"] + args, capture_output=True, text=True)
    if check and p.returncode != 0:
        sys.stderr.write(f"gh {' '.join(args)} failed:\n{p.stderr or p.stdout}\n")
        sys.exit(1)
    return p


def fetch_existing_manifest(repo):
    p = run_gh(["api", f"repos/{repo}/contents/{MANIFEST_PATH}"], check=False)
    if p.returncode != 0:
        return {}, None
    payload = json.loads(p.stdout)
    raw = base64.b64decode(payload["content"]).decode("utf-8")
    return json.loads(raw), payload["sha"]


def put_repo_file(repo, path, content_bytes, message, prev_sha=None):
    b64 = base64.b64encode(content_bytes).decode("ascii")
    body = {"message": message, "content": b64, "branch": "main"}
    if prev_sha:
        body["sha"] = prev_sha
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tf:
        json.dump(body, tf)
        fn = tf.name
    try:
        run_gh(["api", "--method", "PUT", f"repos/{repo}/contents/{path}", "--input", fn])
    finally:
        os.unlink(fn)


def main():
    ap = argparse.ArgumentParser(description="Publish an Adisil OTA System/App update to GitHub.")
    ap.add_argument("--repo", default=REPO, help=f"GitHub repo (default: {REPO})")
    ap.add_argument("--tag", help="Release tag (default: v<app-version> or os-<os-version>)")
    ap.add_argument("--app-version", help="App versionName, e.g. 2.1.0")
    ap.add_argument("--apk", help="Path to signed APK file")
    ap.add_argument("--os-version", help="Adisil OS version, e.g. 2026.12.2")
    ap.add_argument("--system-pkg", help="Path to OS system patch .tar.gz")
    ap.add_argument("--factory-img", help="Optional full flashable Rockchip .img to archive on the GitHub Release")
    ap.add_argument("--reboot", action="store_true", help="Reboot panel after OS patch applies")
    ap.add_argument("--title", help="Update banner title")
    ap.add_argument("--highlight", action="append", default=[], help="Bullet highlight (repeatable)")
    ap.add_argument("--notes", default="", help="Detailed release notes paragraph")
    ap.add_argument("--channel", default="stable", help="Release channel (default: stable)")
    ap.add_argument(
        "--emergency",
        action="store_true",
        help="Mark as emergency OS hotfix (independent OS watchdog installs without waiting for UI approval)",
    )
    args = ap.parse_args()

    if not any([args.apk, args.system_pkg, args.app_version, args.os_version, args.factory_img]):
        ap.error("Provide --apk / --app-version and/or --system-pkg / --os-version")

    prev_manifest, prev_sha = fetch_existing_manifest(args.repo)

    tag = args.tag
    if not tag:
        if args.app_version:
            tag = f"v{args.app_version.lstrip('v')}"
        elif args.os_version:
            tag = f"os-{args.os_version}"
        else:
            tag = prev_manifest.get("tag") or datetime.datetime.now().strftime("rel-%Y%m%d-%H%M")

    assets_to_upload = []
    staged_dir = tempfile.mkdtemp(prefix="adisil_ota_")

    try:
        app_block = prev_manifest.get("app", {
            "version": "2.0",
            "url": "",
            "sha256": "",
            "size_bytes": 0,
        })
        if args.apk:
            if not os.path.isfile(args.apk):
                sys.exit(f"APK not found: {args.apk}")
            if not args.app_version:
                sys.exit("--app-version is required when --apk is provided")
            apk_dest = os.path.join(staged_dir, "update-aco.apk")
            shutil.copyfile(args.apk, apk_dest)
            apk_sha = sha256_file(apk_dest)
            apk_sz = os.path.getsize(apk_dest)
            assets_to_upload.append(apk_dest)
            app_block = {
                "version": args.app_version.lstrip("v"),
                "url": f"https://github.com/{args.repo}/releases/download/{tag}/update-aco.apk",
                "sha256": apk_sha,
                "size_bytes": apk_sz,
            }
        elif args.app_version:
            app_block["version"] = args.app_version.lstrip("v")

        # OS updates are published under "system2". Apps before 3.7 read "system"
        # but cannot install OS updates (their installer fails staging the
        # package, and then skips the app update too), so "system" is always
        # written empty and only 3.7+ (which read "system2") see OS updates.
        empty_sys = {
            "version": "2026.12.1",
            "url": "",
            "sha256": "",
            "size_bytes": 0,
            "requires_reboot": False,
        }
        sys_block = dict(prev_manifest.get("system2") or empty_sys)
        if args.system_pkg:
            if not os.path.isfile(args.system_pkg):
                sys.exit(f"System package not found: {args.system_pkg}")
            if not args.os_version:
                sys.exit("--os-version is required when --system-pkg is provided")
            sys_dest = os.path.join(staged_dir, "adisil-os-update.tar.gz")
            shutil.copyfile(args.system_pkg, sys_dest)
            sys_sha = sha256_file(sys_dest)
            sys_sz = os.path.getsize(sys_dest)
            assets_to_upload.append(sys_dest)
            sys_block = {
                "version": args.os_version,
                "url": f"https://github.com/{args.repo}/releases/download/{tag}/adisil-os-update.tar.gz",
                "sha256": sys_sha,
                "size_bytes": sys_sz,
                "requires_reboot": bool(args.reboot),
            }
        elif args.os_version:
            sys_block["version"] = args.os_version

        if args.factory_img:
            if not os.path.isfile(args.factory_img):
                sys.exit(f"Factory image not found: {args.factory_img}")
            assets_to_upload.append(os.path.abspath(args.factory_img))

        title = args.title or f"Adisil Software {app_block.get('version', '')} · OS {sys_block.get('version', '')}".strip(" ·")
        now_iso = datetime.datetime.now(datetime.timezone.utc).astimezone().isoformat(timespec="seconds")

        manifest = {
            "channel": args.channel,
            "tag": tag,
            "published_at": now_iso,
            "title": title,
            "emergency_recover": bool(args.emergency),
            "app": app_block,
            "system": empty_sys,
            "system2": sys_block,
            "highlights": args.highlight or prev_manifest.get("highlights", []),
            "notes": args.notes or prev_manifest.get("notes", ""),
        }

        if assets_to_upload:
            print(f"1. Publishing GitHub Release {tag} on {args.repo} ...")
            rel_notes = f"## {title}\n\n"
            for h in manifest["highlights"]:
                rel_notes += f"- {h}\n"
            if manifest["notes"]:
                rel_notes += f"\n{manifest['notes']}\n"
            chk = run_gh(["release", "view", tag, "--repo", args.repo], check=False)
            if chk.returncode == 0:
                subprocess.run(["gh", "release", "upload", tag, "--clobber", "--repo", args.repo] + assets_to_upload, check=True)
            else:
                subprocess.run(["gh", "release", "create", tag, "--repo", args.repo, "--title", title, "--notes", rel_notes] + assets_to_upload, check=True)

        print(f"2. Updating {MANIFEST_PATH} on {args.repo}@main ...")
        manifest_bytes = (json.dumps(manifest, indent=2) + "\n").encode("utf-8")
        put_repo_file(args.repo, MANIFEST_PATH, manifest_bytes, f"ota: publish {tag} ({title})", prev_sha)
        print(f"✔ Published OTA release {tag} to https://github.com/{args.repo}")
    finally:
        shutil.rmtree(staged_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
