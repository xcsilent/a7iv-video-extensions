#!/usr/bin/env bash
set -euo pipefail

MODE="debug"
if [ "${1:-}" = "--release" ]; then
    MODE="release"
fi

DEV_ROOT="$HOME/android-dev"
export JAVA_HOME="$DEV_ROOT/jdk-21"
export ANDROID_HOME="$DEV_ROOT/sdk"
export ANDROID_SDK_ROOT="$ANDROID_HOME"
export SQFS_NG_DIR="$DEV_ROOT/squashfs-tools-ng-1.3.2"
export PATH="$JAVA_HOME/bin:$ANDROID_HOME/platform-tools:$PATH"

GRADLE_VER="8.11.1"
GRADLE_DIR="$DEV_ROOT/gradle-$GRADLE_VER"
if [ ! -x "$GRADLE_DIR/bin/gradle" ]; then
    echo ">>> Downloading Gradle $GRADLE_VER..."
    TMP_G="$DEV_ROOT/gradle.zip"
    curl -fL "https://services.gradle.org/distributions/gradle-${GRADLE_VER}-bin.zip" -o "$TMP_G"
    unzip -q "$TMP_G" -d "$DEV_ROOT"
    rm -f "$TMP_G"
fi

PROJ_DIR="$(cd "$(dirname "$0")/.." && pwd)"
echo ">>> Step 1: Building AArch64 camera-side worker..."
bash "$PROJ_DIR/worker/build_worker.sh"

echo ">>> Step 2: Running QEMU-AArch64 camera worker functional tests..."
python3 "$PROJ_DIR/worker/test_worker_qemu.py"

echo ">>> Step 3: Syncing to WSL local mirror for fast Gradle I/O..."
BUILD_MIRROR="$DEV_ROOT/build-mirror/a7iv_android_tool"
mkdir -p "$BUILD_MIRROR"
rsync -a --delete --exclude '.gradle' --exclude 'build' --exclude 'app/build' --exclude 'app/.cxx' \
    "$PROJ_DIR/" "$BUILD_MIRROR/"

cd "$BUILD_MIRROR"

if [ "$MODE" = "release" ]; then
    KEY_DIR="$DEV_ROOT/keys"
    KEYSTORE="$KEY_DIR/a7iv-release.jks"
    PASSFILE="$KEY_DIR/a7iv-release.pass"
    mkdir -p "$KEY_DIR"
    chmod 700 "$KEY_DIR"
    if [ ! -f "$KEYSTORE" ]; then
        echo ">>> Generating persistent Android Release signing keystore at $KEYSTORE..."
        KPASS="$(python3 -c 'import secrets; print(secrets.token_hex(16))')"
        printf '%s' "$KPASS" > "$PASSFILE"
        chmod 600 "$PASSFILE"
        keytool -genkeypair -v \
            -keystore "$KEYSTORE" \
            -storetype PKCS12 \
            -alias a7iv_usb_tool \
            -keyalg RSA -keysize 2048 -validity 10000 \
            -storepass "$KPASS" -keypass "$KPASS" \
            -dname "CN=A7IV USB Tool, OU=Tools, O=A7IV, L=Local, ST=Local, C=CN"
        chmod 600 "$KEYSTORE"
    fi
    export A7IV_KEYSTORE_PATH="$KEYSTORE"
    export A7IV_KEYSTORE_PASS="$(cat "$PASSFILE")"
    export A7IV_KEY_ALIAS="a7iv_usb_tool"
    export A7IV_KEY_PASS="$A7IV_KEYSTORE_PASS"

    echo ">>> Step 4: Building signed & R8-optimized Release APK + running JVM unit tests..."
    "$GRADLE_DIR/bin/gradle" --no-daemon testReleaseUnitTest assembleRelease

    OUT_DIR="$PROJ_DIR/build/outputs/apk/release"
    OUT_APK="$OUT_DIR/A7IV-USB-Tool-v0.21-release.apk"
    mkdir -p "$OUT_DIR"
    cp -f "$BUILD_MIRROR/app/build/outputs/apk/release/app-release.apk" "${OUT_APK}.new"
    mv -f "${OUT_APK}.new" "$OUT_APK"

    echo ">>> Step 5: Verifying Release APK signature with apksigner..."
    "$ANDROID_HOME/build-tools/35.0.0/apksigner" verify --verbose --print-certs "$OUT_APK"
    sha256sum "$OUT_APK"
    ls -lh "$OUT_APK"
    echo ">>> Signed Release APK build & tests COMPLETED!"
else
    echo ">>> Step 4: Building Debug APK + running JVM unit tests..."
    "$GRADLE_DIR/bin/gradle" --no-daemon testDebugUnitTest assembleDebug

    OUT_DIR="$PROJ_DIR/build/outputs/apk/debug"
    OUT_APK="$OUT_DIR/A7IV-USB-Tool-debug.apk"
    mkdir -p "$OUT_DIR"
    cp -f "$BUILD_MIRROR/app/build/outputs/apk/debug/app-debug.apk" "${OUT_APK}.new"
    mv -f "${OUT_APK}.new" "$OUT_APK"
    sha256sum "$OUT_APK"
    ls -lh "$OUT_APK"
    echo ">>> Debug APK build & tests COMPLETED!"
fi
