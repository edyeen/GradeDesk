#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "$0")" && pwd)"
APP_NAME="GradeDesk"
DISPLAY_NAME="纸羽 GradeDesk"
BUNDLE_ID="com.gradedesk.app"
LOGO_PNG="$PROJECT_DIR/assets/logo.png"
VENV_PY="$PROJECT_DIR/.venv/bin/python"

build_icns() {
  local out_icns="$1"
  local tmp_dir
  tmp_dir="$(mktemp -d)"
  local iconset="$tmp_dir/AppIcon.iconset"
  mkdir -p "$iconset"

  if [ -f "$LOGO_PNG" ] && command -v sips >/dev/null 2>&1 && command -v iconutil >/dev/null 2>&1; then
    for sz in 16 32 128 256 512; do
      sips -z "$sz" "$sz" "$LOGO_PNG" --out "$iconset/icon_${sz}x${sz}.png" >/dev/null
      local sz2=$((sz * 2))
      sips -z "$sz2" "$sz2" "$LOGO_PNG" --out "$iconset/icon_${sz}x${sz}@2x.png" >/dev/null
    done
    iconutil -c icns "$iconset" -o "$out_icns"
  fi
  rm -rf "$tmp_dir"
}

if [ ! -x "$VENV_PY" ]; then
  echo "未找到 $VENV_PY，请先创建 Python 3.12 虚拟环境并安装 requirements.txt。" >&2
  exit 1
fi

if [ "${1:-}" = "--standalone" ]; then
  echo "正在打包独立版 macOS 应用 (dist/${APP_NAME}.app)..."
  ICNS_TMP="$(mktemp -d)/AppIcon.icns"
  build_icns "$ICNS_TMP"
  "$VENV_PY" -m pip install -q pyinstaller==6.16.0
  "$VENV_PY" -m core.ocr_setup
  ICON_ARG=()
  if [ -f "$ICNS_TMP" ]; then
    ICON_ARG=(--icon "$ICNS_TMP")
  fi
  (
    cd "$PROJECT_DIR"
    "$VENV_PY" -m PyInstaller \
      --noconfirm --clean --windowed --onedir \
      --name "$APP_NAME" \
      --osx-bundle-identifier "$BUNDLE_ID" \
      "${ICON_ARG[@]}" \
      --collect-all websockets \
      --collect-all rapidocr \
      --collect-all onnxruntime \
      --collect-all pypinyin \
      --collect-all customtkinter \
      --add-data "使用说明.txt:." \
      --add-data "先读这里.md:." \
      --add-data "subjects:subjects" \
      --add-data "assets:assets" \
      --add-data "LICENSE:." \
      app.py
  )
  rm -rf "$(dirname "$ICNS_TMP")"
  echo "独立版已生成：$PROJECT_DIR/dist/${APP_NAME}.app"
  exit 0
fi

APP_BUNDLE="$PROJECT_DIR/${APP_NAME}.app"
rm -rf "$APP_BUNDLE"
mkdir -p "$APP_BUNDLE/Contents/MacOS" "$APP_BUNDLE/Contents/Resources"

build_icns "$APP_BUNDLE/Contents/Resources/AppIcon.icns"

cat > "$APP_BUNDLE/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleDevelopmentRegion</key>
  <string>zh_CN</string>
  <key>CFBundleDisplayName</key>
  <string>${DISPLAY_NAME}</string>
  <key>CFBundleExecutable</key>
  <string>${APP_NAME}</string>
  <key>CFBundleIconFile</key>
  <string>AppIcon</string>
  <key>CFBundleIdentifier</key>
  <string>${BUNDLE_ID}</string>
  <key>CFBundleInfoDictionaryVersion</key>
  <string>6.0</string>
  <key>CFBundleName</key>
  <string>${APP_NAME}</string>
  <key>CFBundlePackageType</key>
  <string>APPL</string>
  <key>CFBundleShortVersionString</key>
  <string>2.0.0</string>
  <key>CFBundleVersion</key>
  <string>2.0.0</string>
  <key>LSMinimumSystemVersion</key>
  <string>12.0</string>
  <key>NSHighResolutionCapable</key>
  <true/>
</dict>
</plist>
EOF

cat > "$APP_BUNDLE/Contents/MacOS/${APP_NAME}" <<EOF
#!/usr/bin/env bash
set -euo pipefail

# 优先使用 .app 所在目录，若被拖到桌面或「应用程序」文件夹则回退到项目目录
BUNDLE_DIR="\$(cd "\$(dirname "\$0")/../.." && pwd)"
CANDIDATE_DIR="\$(cd "\$BUNDLE_DIR/.." && pwd)"
FALLBACK_DIR="${PROJECT_DIR}"

if [ -f "\$CANDIDATE_DIR/app.py" ] && [ -x "\$CANDIDATE_DIR/.venv/bin/python" ]; then
  WORK_DIR="\$CANDIDATE_DIR"
elif [ -f "\$FALLBACK_DIR/app.py" ] && [ -x "\$FALLBACK_DIR/.venv/bin/python" ]; then
  WORK_DIR="\$FALLBACK_DIR"
else
  osascript -e 'display dialog "找不到 GradeDesk 项目目录或 .venv 虚拟环境，请先在项目目录重新运行 Build_Mac_App.sh。" buttons {"好"} default button "好" with icon stop with title "纸羽 GradeDesk"' >/dev/null 2>&1 || true
  exit 1
fi

LOG_DIR="\$HOME/.cache/GradeDesk"
mkdir -p "\$LOG_DIR"
LOG_FILE="\$LOG_DIR/launch.log"

export PYTHONUTF8=1
export PATH="/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin:\${PATH:-}"

cd "\$WORK_DIR"
if ! "\$WORK_DIR/.venv/bin/python" "\$WORK_DIR/app.py" >>"\$LOG_FILE" 2>&1; then
  osascript -e "display dialog \"纸羽 GradeDesk 启动失败，请查看日志：\n\$LOG_FILE\" buttons {\"好\"} default button \"好\" with icon stop with title \"纸羽 GradeDesk\"" >/dev/null 2>&1 || true
  exit 1
fi
EOF

chmod +x "$APP_BUNDLE/Contents/MacOS/${APP_NAME}"
# 刷新 Finder 图标缓存与元数据时间戳
touch "$APP_BUNDLE"
echo "已生成可双击启动的应用：$APP_BUNDLE"
echo "提示：也可将其拖到桌面或「应用程序」文件夹使用；如需打包发给其他 Mac，可运行 ./Build_Mac_App.sh --standalone"
