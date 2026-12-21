#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "$0")" && pwd)"
VENV_PY="$PROJECT_DIR/.venv/bin/python"
DESKTOP_DIR="$PROJECT_DIR/desktop"
RES_BACKEND_DIR="$DESKTOP_DIR/src-tauri/resources/backend"
PYI_WORK="$PROJECT_DIR/build/pyi-backend"
PYI_DIST="$PROJECT_DIR/build/pyi-dist"
TMP_CLEANUP=()
cleanup_tmp() {
  for p in "${TMP_CLEANUP[@]:-}"; do
    [ -n "$p" ] && rm -rf "$p" 2>/dev/null || true
  done
}
trap cleanup_tmp EXIT

BUNDLE_OCR="${GRADEDESK_BUNDLE_OCR:-0}"
USE_SLIM_OPENCV="${GRADEDESK_SLIM_OPENCV:-1}"
FAST_MODE=0

for arg in "$@"; do
  case "$arg" in
    --fast) FAST_MODE=1 ;;
    --bundle-ocr) BUNDLE_OCR=1 ;;
    --stock-opencv) USE_SLIM_OPENCV=0 ;;
    *)
      echo "未知参数：$arg（支持 --fast / --bundle-ocr / --stock-opencv）" >&2
      exit 1
      ;;
  esac
done

if [ "$FAST_MODE" = "1" ]; then
  echo ">>> 快速模式：构建轻量本地 Tauri .app（复用本机 .venv）..."
  (cd "$DESKTOP_DIR" && pnpm tauri build --bundles app)
  echo "完成：$DESKTOP_DIR/src-tauri/target/release/bundle/macos/GradeDesk.app"
  exit 0
fi

if [ ! -x "$VENV_PY" ]; then
  echo "错误：未找到 $VENV_PY，请先创建 Python 3.12 虚拟环境并安装 requirements.txt。" >&2
  exit 1
fi

echo ">>> [1/5] 检查 PyInstaller 与打包 Python 环境..."
if ! "$VENV_PY" -c "import PyInstaller" >/dev/null 2>&1; then
  if command -v uv >/dev/null 2>&1; then
    uv pip install --python "$VENV_PY" pyinstaller==6.16.0
  else
    "$VENV_PY" -m pip install pyinstaller==6.16.0
  fi
fi

PACK_PY="$VENV_PY"
if [ "$USE_SLIM_OPENCV" = "1" ]; then
  PY_TAG="$("$VENV_PY" -c "import sys; print(f'cp{sys.version_info.major}{sys.version_info.minor}')")"
  SLIM_WHL="$(ls -t "$PROJECT_DIR"/build/wheels/opencv_python_headless-*-"${PY_TAG}"-*.whl 2>/dev/null | head -n 1 || true)"
  if [ -z "$SLIM_WHL" ] && command -v cmake >/dev/null 2>&1 && command -v ninja >/dev/null 2>&1; then
    echo ">>> 未发现缓存的精简版 OpenCV wheel，开始编译无 FFmpeg 精简版..."
    bash "$PROJECT_DIR/scripts/build_slim_opencv.sh" "$VENV_PY"
    SLIM_WHL="$(ls -t "$PROJECT_DIR"/build/wheels/opencv_python_headless-*-"${PY_TAG}"-*.whl 2>/dev/null | head -n 1 || true)"
  fi
  if [ -n "$SLIM_WHL" ] && [ -f "$SLIM_WHL" ]; then
    echo ">>> 准备隔离打包虚拟环境并安装精简 OpenCV：$(basename "$SLIM_WHL")"
    PACK_VENV="$(mktemp -d "${TMPDIR:-/tmp}/gradedesk_pack_venv.XXXXXX")/venv"
    TMP_CLEANUP+=("$(dirname "$PACK_VENV")")
    if ! cp -cR "$PROJECT_DIR/.venv" "$PACK_VENV" 2>/dev/null; then
      cp -a "$PROJECT_DIR/.venv" "$PACK_VENV"
    fi
    PACK_PY="$PACK_VENV/bin/python"
    "$PACK_PY" -m pip install --quiet --no-deps --force-reinstall "$SLIM_WHL"
    "$PACK_PY" -c "import cv2; assert hasattr(cv2, 'SIFT_create') and hasattr(cv2, 'QRCodeEncoder_create')"
  else
    echo ">>> 提示：未启用精简 OpenCV（缺少 cmake/ninja 或 wheel），回退使用 .venv 原版 OpenCV。"
  fi
fi

if [ "$BUNDLE_OCR" = "1" ]; then
  echo ">>> 预下载内置 OCR 模型（--bundle-ocr）..."
  "$PACK_PY" -m core.ocr_setup --bundled
else
  echo ">>> 默认不内置 30 MB OCR 模型（首次使用离线 OCR 时自动下载到用户缓存目录）。"
fi

echo ">>> [2/5] 打包精简 Python 后端 sidecar (gradedesk-backend)..."
rm -rf "$PYI_WORK" "$PYI_DIST" "$RES_BACKEND_DIR"
mkdir -p "$DESKTOP_DIR/src-tauri/resources" "$PROJECT_DIR/build"

if [ -f "$PROJECT_DIR/tools/mac_scanner_probe.swift" ]; then
  echo ">>> 编译 macOS ImageCaptureCore 扫描 helper..."
  swiftc -O "$PROJECT_DIR/tools/mac_scanner_probe.swift" -o "$PROJECT_DIR/build/mac_scanner_helper"
  chmod +x "$PROJECT_DIR/build/mac_scanner_helper"
  codesign --force --sign - "$PROJECT_DIR/build/mac_scanner_helper" >/dev/null 2>&1 || true
fi

(
  cd "$PROJECT_DIR"
  "$PACK_PY" -m PyInstaller \
    --noconfirm --clean --onedir --console \
    --name gradedesk-backend \
    --workpath "$PYI_WORK" \
    --distpath "$PYI_DIST" \
    --specpath "$PYI_WORK" \
    --paths "$PROJECT_DIR" \
    --exclude-module tkinter \
    --exclude-module _tkinter \
    --exclude-module customtkinter \
    --exclude-module darkdetect \
    --exclude-module matplotlib \
    --exclude-module scipy \
    --exclude-module pypinyin \
    --exclude-module PIL._avif \
    --exclude-module PIL.AvifImagePlugin \
    --exclude-module PIL._imagingtk \
    --exclude-module PIL.ImageTk \
    --exclude-module setuptools \
    --exclude-module pkg_resources \
    --exclude-module pip \
    --exclude-module pydoc_data \
    --exclude-module PyInstaller \
    --exclude-module torch \
    --exclude-module paddle \
    --exclude-module openvino \
    --exclude-module core.app_shell \
    --exclude-module core.classroom_ui \
    --exclude-module core.curriculum_ui \
    --exclude-module core.reference_dialog \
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
    --hidden-import core.pinyin_lite \
    --hidden-import core.ocr_setup \
    --hidden-import core.app_log \
    --hidden-import core.native_dialog \
    --hidden-import core.scan_capture \
    --add-data "$PROJECT_DIR/LICENSE:." \
    --add-data "$PROJECT_DIR/subjects:subjects" \
    --add-data "$PROJECT_DIR/assets:assets" \
    --collect-submodules core \
    --collect-all rapidocr \
    --collect-all onnxruntime \
    --collect-all websockets \
    server/main.py
)

mv "$PYI_DIST/gradedesk-backend" "$RES_BACKEND_DIR"

if [ -x "$PROJECT_DIR/build/mac_scanner_helper" ]; then
  cp "$PROJECT_DIR/build/mac_scanner_helper" "$RES_BACKEND_DIR/mac_scanner_helper"
  chmod +x "$RES_BACKEND_DIR/mac_scanner_helper"
  codesign --force --sign - "$RES_BACKEND_DIR/mac_scanner_helper" >/dev/null 2>&1 || true
fi

echo ">>> [3/5] 裁剪后端冗余文件、剥离调试符号并重签名..."
INTERNAL_DIR="$RES_BACKEND_DIR/_internal"

# 1. Remove bundled OCR models unless explicitly requested (--bundle-ocr)
if [ "$BUNDLE_OCR" != "1" ]; then
  rm -rf "$INTERNAL_DIR/rapidocr/models"
fi

# 2. Remove unused onnxruntime tooling/training helpers & dead libonnxruntime dylib
rm -rf \
  "$INTERNAL_DIR/onnxruntime/transformers" \
  "$INTERNAL_DIR/onnxruntime/quantization" \
  "$INTERNAL_DIR/onnxruntime/tools" \
  "$INTERNAL_DIR/onnxruntime/datasets" \
  "$INTERNAL_DIR/onnxruntime/backend" \
  "$INTERNAL_DIR/onnxruntime/ThirdPartyNotices.txt" \
  "$INTERNAL_DIR/onnxruntime/Privacy.md"

ORT_PYBIND="$INTERNAL_DIR/onnxruntime/capi/onnxruntime_pybind11_state.so"
if [ -f "$ORT_PYBIND" ] && ! otool -L "$ORT_PYBIND" | grep -q "libonnxruntime"; then
  rm -f "$INTERNAL_DIR"/onnxruntime/capi/libonnxruntime*.dylib
  rm -f "$INTERNAL_DIR"/libonnxruntime*.dylib
fi

# 3. Remove unused PIL AVIF native library if _avif extension was excluded
if ! ls "$INTERNAL_DIR"/PIL/_avif*.so >/dev/null 2>&1; then
  rm -f "$INTERNAL_DIR"/PIL/.dylibs/libavif*.dylib
  rm -f "$INTERNAL_DIR"/libavif*.dylib
fi

# 4. Remove typing stubs and any dangling symlinks left after pruning
find "$INTERNAL_DIR" -name '*.pyi' -delete 2>/dev/null || true
find "$INTERNAL_DIR" -type l ! -exec test -e {} \; -delete 2>/dev/null || true

# 5. Strip local symbols from native shared libraries, then re-sign for Apple Silicon execution
while IFS= read -r binfile; do
  chmod u+w "$binfile" 2>/dev/null || true
  strip -x "$binfile" 2>/dev/null || true
  codesign --force --sign - "$binfile" >/dev/null 2>&1 || true
done < <(find "$INTERNAL_DIR" -type f \( -name '*.so' -o -name '*.dylib' \))
codesign --force --sign - "$RES_BACKEND_DIR/gradedesk-backend" >/dev/null 2>&1 || true

echo ">>> 瘦身后后端体积：$(du -sh "$RES_BACKEND_DIR" | awk '{print $1}')"

echo ">>> [4/5] 隔离验证独立后端握手、桌面来源与工作目录..."
"$VENV_PY" "$PROJECT_DIR/scripts/desktop_smoke.py" "$RES_BACKEND_DIR/gradedesk-backend"

echo ">>> [5/5] 构建独立版 macOS Tauri .app 与 .dmg..."
BUNDLES="${GRADEDESK_MAC_BUNDLES:-app,dmg}"
MACOS_BUNDLE_DIR="$DESKTOP_DIR/src-tauri/target/release/bundle/macos"
DMG_BUNDLE_DIR="$DESKTOP_DIR/src-tauri/target/release/bundle/dmg"
rm -f "$MACOS_BUNDLE_DIR"/rw.*.GradeDesk_*.dmg 2>/dev/null || true

(
  cd "$DESKTOP_DIR"
  pnpm tauri build --bundles app
)
# Always copy backend via ditto (preserving PyInstaller symlinks instead of Tauri dereferencing them).
rm -rf "$MACOS_BUNDLE_DIR/GradeDesk.app/Contents/Resources/backend"
ditto --norsrc "$RES_BACKEND_DIR" "$MACOS_BUNDLE_DIR/GradeDesk.app/Contents/Resources/backend"
find "$MACOS_BUNDLE_DIR/GradeDesk.app" -name '.DS_Store' -delete 2>/dev/null || true
xattr -cr "$MACOS_BUNDLE_DIR/GradeDesk.app" 2>/dev/null || true
codesign --force --deep --sign - "$MACOS_BUNDLE_DIR/GradeDesk.app"
codesign --verify --deep --strict "$MACOS_BUNDLE_DIR/GradeDesk.app"

if [[ "$BUNDLES" == *"dmg"* ]]; then
  ARCH_TAG="$(uname -m)"
  [ "$ARCH_TAG" = "arm64" ] && ARCH_TAG="aarch64"
  APP_VERSION="$("$VENV_PY" -c "from core.version import APP_VERSION; print(APP_VERSION)")"
  DMG_OUT="$DMG_BUNDLE_DIR/GradeDesk_${APP_VERSION}_${ARCH_TAG}.dmg"
  mkdir -p "$DMG_BUNDLE_DIR"
  STAGE_DMG="$(mktemp -d "${TMPDIR:-/tmp}/gradedesk_dmg.XXXXXX")"
  TMP_CLEANUP+=("$STAGE_DMG")
  ditto --norsrc "$MACOS_BUNDLE_DIR/GradeDesk.app" "$STAGE_DMG/GradeDesk.app"
  ln -s /Applications "$STAGE_DMG/Applications"
  rm -f "$DMG_OUT"
  # ULMO (LZMA) requires macOS 10.15+, matching LSMinimumSystemVersion 12.0, and shrinks DMG ~25-35% vs UDZO.
  hdiutil create -volname "GradeDesk" -srcfolder "$STAGE_DMG" -ov -format ULMO "$DMG_OUT"
  rm -rf "$STAGE_DMG"
fi

echo ">>> 独立版 macOS 分发包构建完成："
du -sh "$MACOS_BUNDLE_DIR/GradeDesk.app" 2>/dev/null || true
ls -lh "$DMG_BUNDLE_DIR/" 2>/dev/null || true
