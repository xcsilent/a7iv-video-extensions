#!/usr/bin/env bash
set -euo pipefail

# Build SRAW Studio.app on macOS (Apple Silicon arm64 or Intel x86_64)
# Bundles both the native Metal GUI (sraw_studio) and the prebuilt/local srawfs DNG mounter.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
ARCH="$(uname -m)"

cd "${ROOT_DIR}"
echo "=== Building SRAW Studio (macOS ${ARCH}) ==="
cargo build --release

APP_DIR="${ROOT_DIR}/SRAW Studio.app"
rm -rf "${APP_DIR}"
mkdir -p "${APP_DIR}/Contents/MacOS" "${APP_DIR}/Contents/Resources"

cp "target/release/sraw_studio" "${APP_DIR}/Contents/MacOS/sraw_studio"
chmod +x "${APP_DIR}/Contents/MacOS/sraw_studio"

# Bundle matching srawfs binary if present
if [[ "${ARCH}" == "arm64" ]]; then
  SRAWFS_CANDIDATE="${ROOT_DIR}/../srawfs/dist/macos-arm64/srawfs"
else
  SRAWFS_CANDIDATE="${ROOT_DIR}/../srawfs/dist/macos-x64/srawfs"
fi
if [[ -f "${SRAWFS_CANDIDATE}" ]]; then
  cp "${SRAWFS_CANDIDATE}" "${APP_DIR}/Contents/MacOS/srawfs"
  chmod +x "${APP_DIR}/Contents/MacOS/srawfs"
  echo "Bundled srawfs from ${SRAWFS_CANDIDATE}"
fi

cat > "${APP_DIR}/Contents/Info.plist" << 'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key>
  <string>SRAW Studio</string>
  <key>CFBundleDisplayName</key>
  <string>SRAW Studio</string>
  <key>CFBundleIdentifier</key>
  <string>com.a7iv.srawstudio</string>
  <key>CFBundleVersion</key>
  <string>0.11.0</string>
  <key>CFBundleShortVersionString</key>
  <string>0.11.0</string>
  <key>CFBundleExecutable</key>
  <string>sraw_studio</string>
  <key>CFBundlePackageType</key>
  <string>APPL</string>
  <key>NSHighResolutionCapable</key>
  <true/>
</dict>
</plist>
EOF

echo "=== Built ${APP_DIR} ==="
