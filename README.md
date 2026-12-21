# Adisil Combi Oven — OS Firmware & OTA Update Hub

This repository (`iamtheretronerd/adisil-ota`) is the **single source of truth** for:
1. **Live Over-The-Air (OTA) System & App Updates** polled by every Adisil Combi Oven panel (`ota-manifest.json` + GitHub Releases).
2. **The Base Flashable Rockchip OS Image (`Adisil_CombiOven_DMG10600C101_32WTC.img`, 1.71 GB)** stored in [GitHub Releases (`v2.0`)](https://github.com/iamtheretronerd/adisil-ota/releases/tag/v2.0) for factory USB flashing or future `.img` rebuilds.
3. **Self-Contained CLI Tools (`tools/`)** so you can clone this repo on any laptop and immediately publish App updates, push OS/firmware patches, or rebuild a new USB factory `.img`.

---

## Quick Start (Clone & Go on Any Computer)

```bash
git clone https://github.com/iamtheretronerd/adisil-ota.git
cd adisil-ota

# Make sure GitHub CLI is authenticated as iamtheretronerd:
gh auth status
```

*(Optional — only needed if you want to download or rebuild the 1.71 GB USB factory `.img` locally:)*
```bash
python3 tools/update_firmware_img.py --download-only
# Downloads Adisil_CombiOven_DMG10600C101_32WTC.img from GitHub Releases into this folder
```

---

## How Updates Work (`app.version` vs `system.version`)

`ota-manifest.json` tracks **two independent version numbers**:
- **`app.version`** (baseline `2.0`) — the React Native / Kotlin Adisil Combi Oven interface (`com.aco`).
- **`system.version`** (baseline `2026.12.1`) — the underlying Adisil Android 11 appliance OS (`rk3566_r` / `DMG10600C101_32WTC`, 600×1024 vertical portrait `R270`).

Every online oven checks `ota-manifest.json` at startup, every 15 minutes in the background, and from **Settings → About Device → Check Updates**:

| What You Changed | Rebuild the 1.7 GB `.img`? | Command You Run | What the Oven Does |
| :--- | :--- | :--- | :--- |
| **1. Changed App APK only** *(95% of updates: UI, recipes, Bluetooth protocol, timers)* | **No** | `python3 tools/publish_ota.py --app-version 2.1.0 --apk /path/to/app-release.apk ...` | Shows Tesla-style approval sheet when idle → verifies SHA-256 → silently installs ~64 MB APK as Device Owner & relaunches (`system.version` untouched). |
| **2. Changed OS / Firmware files only** *(boot logo/animation, `boot.img`, `system.prop`, root `install.sh`)* | **No** | `python3 tools/build_os_patch.py ... --out os-patch.tar.gz` then `python3 tools/publish_ota.py --os-version 2026.12.2 --system-pkg os-patch.tar.gz --reboot` | Shows Tesla-style approval sheet when idle → verifies SHA-256 → applies ~1–35 MB OS patch as `root` via `/system/bin/adisil_sysupdate.sh` & reboots (`app.version` untouched). |
| **3. Changed BOTH App + OS files** | **No** | Pass both `--app-version` / `--apk` **and** `--os-version` / `--system-pkg` in one `publish_ota.py` call | Downloads & SHA-256 verifies both, applies OS patch first, silently installs APK second, and reboots cleanly once. |
| **4. Manufacturing a new batch of boards** *(USB factory flash)* | **Optional** *(only if you want new boards pre-loaded offline)* | `python3 tools/update_firmware_img.py --apk /path/to/app-release.apk --out Adisil_v2.1.img` | Produces a fresh 1.71 GB Rockchip `.img` for `RKDevTool` USB **Restore** flashing. |

---

## Step-by-Step Maintenance Workflows

### Workflow 1: Push an App-Only Update (Most Common)

1. In your `aco` app repository, bump `versionCode` (must increase by ≥1) and `versionName` in `android/app/build.gradle`:
   ```gradle
   versionCode 4
   versionName "2.2"
   ```
2. Build the **release** APK (signed with `android/app/debug.keystore`, which `build.gradle` already uses for release, so existing ovens accept the silent update; never run `npm install` in `aco`):
   ```bash
   cd /path/to/aco/android
   ./gradlew assembleRelease -x :react-native-bluetooth-serial:verifyReleaseResources
   # output: android/app/build/outputs/apk/release/app-release.apk
   ```
   > ⚠️ **Never ship `assembleDebug` / `app-debug.apk`.** Debug builds include Flipper, whose `libflipper.so`
   > cannot load when the app runs from `/system/app` (it resolves the system BoringSSL `libcrypto.so`
   > and crashes with `BN_set_flags` not found). The app then crash-loops and the panel looks stuck on the
   > Adisil logo — this is exactly what broke v2.0.
   >
   > If `hermesc` is killed (exit 137) on macOS, clear Gatekeeper quarantine once:
   > `xattr -d com.apple.quarantine node_modules/react-native/sdks/hermesc/osx-bin/hermesc`

3. From this `adisil-ota` repo, publish the update to GitHub:
   ```bash
   python3 tools/publish_ota.py \
     --app-version 2.2 \
     --apk /path/to/aco/android/app/build/outputs/apk/release/app-release.apk \
     --highlight "Improved steam control precision" \
     --highlight "Faster recipe search" \
     --notes "Tap Install Now when the oven is idle."
   ```

---

### Workflow 2: Push an OS / Firmware Update Over-The-Air (`os-patch.tar.gz`)

Use `tools/build_os_patch.py` to bundle OS-level changes without shipping a 1.71 GB image. Supported payloads inside `os-patch.tar.gz` (handled by `/system/bin/adisil_sysupdate.sh` as `root`):
- `--logo <png>`: Generates a new vertical `600×1024` pure-black `bootanimation.zip`
- `--boot-img <boot.img>`: Flashes `/dev/block/by-name/boot` (updates Linux kernel, ramdisk, and U-Boot/Kernel power-on `logo.bmp`)
- `--prop KEY=VALUE`: Sets Android system properties (use `persist.*` keys so they persist across reboots)
- `--script <install.sh>`: Runs custom `root` shell commands (since `vbmeta` verification is disabled with `flags=3` on `ext4`, `install.sh` can even run `mount -o remount,rw /` to permanently add/edit files inside `/system` or `/vendor`)

```bash
# 1. Build the OS patch archive:
python3 tools/build_os_patch.py \
  --logo assets/adisil_logo.png \
  --prop persist.sys.timezone=Asia/Kolkata \
  --out os-patch.tar.gz

# 2. Publish the OS update to GitHub:
python3 tools/publish_ota.py \
  --os-version 2026.12.2 \
  --system-pkg os-patch.tar.gz \
  --reboot \
  --highlight "Updated Adisil OS boot animation & default timezone"
```

---

### Workflow 3: Emergency Self-Healing Recovery Push (`--emergency`)

Every Adisil OS panel runs an independent root watchdog (`/system/framework/adisil-ota-daemon.jar` + `/system/bin/adisil_ota_watchdog.sh`) started by Android `init` (`service adisil_ota_wd`), completely independent of the React Native app:
- **Automatic Crash Recovery:** If a bad app update ever crashes repeatedly on boot, the OS watchdog automatically pulls the current release from `iamtheretronerd/adisil-ota`, verifies SHA-256, runs `pm install -r -d` (even supporting version rollback), and revives the screen.
- **Forced Remote Hotfix:** Pass `--emergency` to `publish_ota.py` to set `"emergency_recover": true` in `ota-manifest.json`, instructing the OS watchdog to install the hotfix without waiting for someone to tap the touchscreen:
  ```bash
  python3 tools/publish_ota.py \
    --app-version 2.1.1 \
    --apk /path/to/hotfix.apk \
    --emergency \
    --highlight "Critical hotfix"
  ```

---

### Workflow 4: Rebuild the 1.71 GB USB Factory `.img` (For Manufacturing)

If you want to produce a fresh `.img` file for USB flashing brand-new DWIN `DMG10600C101_32WTC` boards on the factory line (with a newer APK or updated boot logo pre-installed offline):

```bash
# Ensure dependencies are installed:
#   macOS: brew install e2fsprogs gh && pip install pillow
#   Linux: sudo apt install e2fsprogs clang gh python3-pil

# Automatically downloads the latest release .img from GitHub Releases (if not already local)
# and builds a new verified Rockchip RKFW .img:
python3 tools/update_firmware_img.py \
  --apk /path/to/aco/android/app/build/outputs/apk/release/app-release.apk \
  --logo assets/adisil_logo.png \
  --os-version 2026.12.2 \
  --out Adisil_CombiOven_v2.1.0.img
```

*(To archive your new factory `.img` onto the GitHub Release as well, pass `--factory-img Adisil_CombiOven_v2.1.0.img` to `tools/publish_ota.py`.)*

---

## What Is Inside the Base `Adisil_CombiOven_DMG10600C101_32WTC.img`

- **Target Hardware:** DWIN `DMG10600C101_32WTC` (Rockchip `rk3566_r` / `RK3568`, Android 11, 1024×600 LVDS capacitive panel mounted **90° clockwise** vertically → `600×1024` portrait at `160 dpi`).
- **De-Bloated Infotainment OS:** 101 consumer, carrier, print, and factory-test packages/overlays removed; stock `Launcher3QuickStep` deleted so `com.aco/.MainActivity` is the **sole** Home app on the OS.
- **Always-On Kiosk Hardening:** Top status bar (`persist.sys.statusbar.enable=0`), bottom nav bar (`persist.sys.navigationbar.enable=0`), top swipe-down notification shade (`persist.sys.explan.enable=0`), swipe lockscreen (`ro.lockscreen.disable.default=true`), USB drive popups, and screen sleep timeout are all disabled out of the box.
- **Zero-Touch First Boot (`/system/bin/kiosk_init.sh`):** Automatically writes `R270` (`ORIENTATION_270`), sets `com.aco/.kiosk.AdminReceiver` as **Device Owner**, pre-grants USB recipe drive access (`MANAGE_EXTERNAL_STORAGE`), and enables `auto_time` on first boot (no laptop/ADB provisioning step needed).
- **Seamless 4-Stage Boot:** Pre-rotated U-Boot `logo.bmp` → Kernel `logo_kernel.bmp` → `600×1024` `bootanimation.zip` → App `launch_screen.png` all render the centered Adisil logo on pure `#000000` black.
- **Flashing Note:** In Rockchip `RKDevTool` / `AndroidTool`, load the `.img` under **Firmware** and click **Restore** (not *Upgrade*) so old `userdata`/cache from factory DWIN firmware is cleanly formatted.
