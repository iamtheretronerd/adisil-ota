# Adisil Combi Oven — Git OTA System & App Publisher

All Adisil Combi Oven panels check [`iamtheretronerd/adisil-ota`](https://github.com/iamtheretronerd/adisil-ota) (`ota-manifest.json` + GitHub Releases) for Over-The-Air updates and display a **Tesla-style Software Update approval sheet** when the oven is idle.

## 1. Publish an App Update

1. Bump `versionCode` and `versionName` in `android/app/build.gradle` (e.g. `versionCode 3`, `versionName "2.1.0"`).
2. Bundle JS and assemble the APK (keep the same `debug.keystore` signing key):
   ```bash
   CI=true npx react-native bundle --platform android --dev false --entry-file index.js \
     --bundle-output android/app/src/main/assets/index.android.bundle \
     --assets-dest android/app/src/main/res
   cd android && ./gradlew assembleDebug -PreactNativeArchitectures=arm64-v8a
   cd ..
   ```
3. Push the OTA release to GitHub in one command:
   ```bash
   python3 tools/ota-publisher/publish_ota.py \
     --app-version 2.1.0 \
     --apk android/app/build/outputs/apk/debug/app-debug.apk \
     --highlight "Improved steam control precision" \
     --highlight "New recipe quick-filter bar" \
     --notes "Tap Install Update when the oven is idle. Updates install silently and restart automatically."
   ```

## 2. Publish an OS / System Update (`adisil-os-update.tar.gz`)

An OS update `.tar.gz` archive can include any combination of:
- `boot.img` — flashes directly to `/dev/block/by-name/boot` (updates kernel, ramdisk, `logo.bmp`, and `logo_kernel.bmp`)
- `bootanimation.zip` — updates the Android boot animation (`/data/local/bootanimation.zip`)
- `system.prop` — `key=value` lines applied via `setprop` (use `persist.*` keys for persistent OS flags)
- `install.sh` — root shell script executed during the update transaction

Package and publish:
```bash
tar czf os-update.tar.gz bootanimation.zip system.prop
python3 tools/ota-publisher/publish_ota.py \
  --os-version 2026.12.2 \
  --system-pkg os-update.tar.gz \
  --reboot \
  --highlight "Updated Adisil OS thermal and display configuration"
```
