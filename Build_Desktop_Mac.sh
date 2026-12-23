#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "$0")" && pwd)"
VENV_PY="$PROJECT_DIR/.venv/bin/python"
DESKTOP_DIR="$PROJECT_DIR/desktop"
RES_BACKEND_DIR="$DESKTOP_DIR/src-tauri/resources/backend"
PYI_WORK="$PROJECT_DIR/build/pyi-backend"
PYI_DIST="$PROJECT_DIR/build/pyi-dist"
cd "$PROJECT_DIR"
APP_NAME=GradeDesk
ENTRY=server/main.py
BUILD_ARGS=(--bundles app)
if [ "${1:-}" = "--ca-test" ]; then
  if [ "$(uname -sm)" != "Darwin arm64" ]; then
    echo '证书测试包需要在 Apple 芯片 Mac 上原生构建。' >&2
    exit 1
  fi
  APP_NAME=GradeDesk-CA-Test
  ENTRY=scripts/mac_ca_test_backend.py
  BUILD_ARGS+=(--config src-tauri/tauri.mac-ca-test.conf.json)
  GRADEDESK_MAC_BUNDLES=app,dmg
fi

if [ "${1:-}" = "--fast" ]; then
  echo ">>> 快速模式：构建轻量本地 Tauri .app（复用本机 .venv）..."
  (cd "$DESKTOP_DIR" && pnpm tauri build --bundles app)
  echo "完成：$DESKTOP_DIR/src-tauri/target/release/bundle/macos/GradeDesk.app"
  exit 0
fi

if [ ! -x "$VENV_PY" ]; then
  echo "错误：未找到 $VENV_PY，请先创建 Python 3.12 虚拟环境并安装 requirements.txt。" >&2
  exit 1
fi

echo ">>> [1/4] 检查 PyInstaller 与本地 OCR 模型..."
if ! "$VENV_PY" -c "import PyInstaller" >/dev/null 2>&1; then
  if command -v uv >/dev/null 2>&1; then
    uv pip install --python "$VENV_PY" pyinstaller==6.16.0
  else
    "$VENV_PY" -m pip install pyinstaller==6.16.0
  fi
fi
"$VENV_PY" -m core.ocr_setup
CA_PEM="$("$VENV_PY" -m certifi)"
test -s "$CA_PEM"

echo ">>> [2/4] 打包精简 Python 后端 sidecar (gradedesk-backend)..."
rm -rf "$PYI_WORK" "$PYI_DIST" "$RES_BACKEND_DIR"
mkdir -p "$DESKTOP_DIR/src-tauri/resources"

(
  cd "$PROJECT_DIR"
  "$VENV_PY" -m PyInstaller \
    --noconfirm --clean --onedir --console \
    --name gradedesk-backend \
    --workpath "$PYI_WORK" \
    --distpath "$PYI_DIST" \
    --specpath "$PYI_WORK" \
    --paths "$PROJECT_DIR" \
    --exclude-module tkinter \
    --exclude-module _tkinter \
    --exclude-module customtkinter \
    --exclude-module matplotlib \
    --exclude-module scipy \
    --hidden-import uvicorn.logging \
    --hidden-import uvicorn.loops.auto \
    --hidden-import uvicorn.protocols.http.auto \
    --hidden-import uvicorn.protocols.websockets.auto \
    --hidden-import uvicorn.lifespan.on \
    --hidden-import server.app \
    --hidden-import server.session \
    --hidden-import server.tasks \
    --hidden-import server.workflow_ops \
    --hidden-import server.review_print_ops \
    --add-data "$PROJECT_DIR/LICENSE:." \
    --add-data "$PROJECT_DIR/subjects:subjects" \
    --add-data "$PROJECT_DIR/assets:assets" \
    --add-data "$CA_PEM:certifi" \
    --collect-submodules core \
    --collect-all rapidocr \
    --collect-all onnxruntime \
    --collect-all pypinyin \
    --collect-all websockets \
    "$ENTRY"
)

mv "$PYI_DIST/gradedesk-backend" "$RES_BACKEND_DIR"

echo ">>> [3/4] 验证独立后端 sidecar 握手与 /api/health..."
"$VENV_PY" scripts/check_mac_ca.py "$RES_BACKEND_DIR" "$APP_NAME"

echo ">>> [4/4] 构建独立版 macOS Tauri .app 与 .dmg..."
BUNDLES="${GRADEDESK_MAC_BUNDLES:-app,dmg}"
MACOS_BUNDLE_DIR="$DESKTOP_DIR/src-tauri/target/release/bundle/macos"
DMG_BUNDLE_DIR="$DESKTOP_DIR/src-tauri/target/release/bundle/dmg"
rm -f "$MACOS_BUNDLE_DIR"/rw.*.GradeDesk_*.dmg 2>/dev/null || true

if [[ "$BUNDLES" == *"dmg"* ]]; then
  (
    cd "$DESKTOP_DIR"
    pnpm tauri build "${BUILD_ARGS[@]}"
  )
  # Preserve PyInstaller framework symlinks and executable bits.
  APP="$MACOS_BUNDLE_DIR/$APP_NAME.app"
  test -d "$APP"
  ditto "$RES_BACKEND_DIR" "$APP/Contents/Resources/backend"
  codesign --force --deep --sign - "$APP"
  codesign --verify --deep --strict "$APP"
  "$VENV_PY" scripts/check_mac_ca.py "$APP/Contents/Resources/backend" "$APP_NAME"
  ARCH_TAG="$(uname -m)"
  [ "$ARCH_TAG" = "arm64" ] && ARCH_TAG="aarch64"
  APP_VERSION="$("$VENV_PY" -c "from core.version import APP_VERSION; print(APP_VERSION)")"
  DMG_OUT="$DMG_BUNDLE_DIR/${APP_NAME}_${APP_VERSION}_${ARCH_TAG}.dmg"
  mkdir -p "$DMG_BUNDLE_DIR"
  STAGE_DMG="$(mktemp -d "${TMPDIR:-/tmp}/gradedesk_dmg.XXXXXX")"
  trap 'rm -rf "$STAGE_DMG"' EXIT
  ditto "$APP" "$STAGE_DMG/$APP_NAME.app"
  if [ "$APP_NAME" = "GradeDesk-CA-Test" ]; then
    test "$(plutil -extract CFBundleIdentifier raw "$APP/Contents/Info.plist")" = com.gradedesk.desktop.catest
    EXECUTABLE="$(plutil -extract CFBundleExecutable raw "$APP/Contents/Info.plist")"
    lipo "$APP/Contents/MacOS/$EXECUTABLE" -verify_arch arm64
    lipo "$APP/Contents/Resources/backend/gradedesk-backend" -verify_arch arm64
    cp "$PROJECT_DIR/desktop/MAC_CA_TEST.md" "$STAGE_DMG/测试说明.md"
    "$VENV_PY" scripts/mac_ca_samples.py "$STAGE_DMG/匿名样题"
  else
    ln -s /Applications "$STAGE_DMG/Applications"
  fi
  rm -f "$DMG_OUT"
  hdiutil create -volname "$APP_NAME" -srcfolder "$STAGE_DMG" -ov -format UDZO "$DMG_OUT"
  hdiutil verify "$DMG_OUT"
  shasum -a 256 "$DMG_OUT"
  rm -rf "$STAGE_DMG"
  trap - EXIT
else
  (
    cd "$DESKTOP_DIR"
    pnpm tauri build --config src-tauri/tauri.standalone.conf.json --bundles "$BUNDLES"
  )
  if [ -d "$MACOS_BUNDLE_DIR/GradeDesk.app" ]; then
    codesign --force --deep --sign - "$MACOS_BUNDLE_DIR/GradeDesk.app"
    codesign --verify --deep --strict "$MACOS_BUNDLE_DIR/GradeDesk.app"
  fi
fi

echo ">>> 独立版 macOS 分发包构建完成："
ls -lh "$DESKTOP_DIR/src-tauri/target/release/bundle/macos/" 2>/dev/null || true
ls -lh "$DESKTOP_DIR/src-tauri/target/release/bundle/dmg/" 2>/dev/null || true
