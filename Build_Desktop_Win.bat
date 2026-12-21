@echo off
setlocal EnableExtensions
cd /d "%~dp0"

set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "PROJECT_DIR=%~dp0"
set "VENV_PY=%PROJECT_DIR%.venv\Scripts\python.exe"
set "DESKTOP_DIR=%PROJECT_DIR%desktop"
set "RES_BACKEND_DIR=%DESKTOP_DIR%\src-tauri\resources\backend"
set "PYI_WORK=%PROJECT_DIR%build\pyi-backend"
set "PYI_DIST=%PROJECT_DIR%build\pyi-dist"
set "PACK_VENV="
set "SLIM_WHL="

if not defined GRADEDESK_BUNDLE_OCR set "GRADEDESK_BUNDLE_OCR=0"
if not defined GRADEDESK_SLIM_OPENCV set "GRADEDESK_SLIM_OPENCV=1"
if not defined GRADEDESK_WIN_BUNDLES set "GRADEDESK_WIN_BUNDLES=nsis"

:parse_args
if "%~1"=="" goto args_done
if /i "%~1"=="--bundle-ocr" (
  set "GRADEDESK_BUNDLE_OCR=1"
  shift
  goto parse_args
)
if /i "%~1"=="--stock-opencv" (
  set "GRADEDESK_SLIM_OPENCV=0"
  shift
  goto parse_args
)
if /i "%~1"=="--all-bundles" (
  set "GRADEDESK_WIN_BUNDLES=all"
  shift
  goto parse_args
)
echo [ERROR] Unknown option: %~1 ^(supported: --bundle-ocr / --stock-opencv / --all-bundles^)
exit /b 1

:args_done
if not exist "%VENV_PY%" (
  echo [ERROR] .venv not found. Create Python 3.12 venv and install requirements.txt first.
  exit /b 1
)
if not exist "%DESKTOP_DIR%\src-tauri\icons\icon.ico" (
  echo [ERROR] Missing desktop\src-tauri\icons\icon.ico required for Windows Tauri bundling.
  exit /b 1
)

echo ^>^>^> [1/5] Checking PyInstaller and packaging Python environment...
"%VENV_PY%" -c "import PyInstaller" >nul 2>&1
if errorlevel 1 (
  "%VENV_PY%" -m pip install -q pyinstaller==6.16.0
  if errorlevel 1 goto fail
)

set "PACK_PY=%VENV_PY%"
if not "%GRADEDESK_SLIM_OPENCV%"=="1" goto after_slim_opencv

"%VENV_PY%" "%PROJECT_DIR%scripts\prune_win_backend.py" --find-wheel "%PROJECT_DIR%build\wheels" > "%TEMP%\gd_slim_whl.tmp"
if errorlevel 1 goto fail
set "SLIM_WHL="
set /p SLIM_WHL=<"%TEMP%\gd_slim_whl.tmp"
del /f /q "%TEMP%\gd_slim_whl.tmp" >nul 2>&1
if defined SLIM_WHL goto install_slim_opencv

where cmake >nul 2>&1
if errorlevel 1 (
  echo ^>^>^> Note: CMake not found; using stock OpenCV and pruning unreferenced FFmpeg/Haar files.
  goto after_slim_opencv
)
echo ^>^>^> No cached slim OpenCV wheel found; building FFmpeg-free OpenCV wheel...
powershell -NoProfile -ExecutionPolicy Bypass -File "%PROJECT_DIR%scripts\build_slim_opencv.ps1" -PythonExe "%VENV_PY%"
if errorlevel 1 goto fail

"%VENV_PY%" "%PROJECT_DIR%scripts\prune_win_backend.py" --find-wheel "%PROJECT_DIR%build\wheels" > "%TEMP%\gd_slim_whl.tmp"
if errorlevel 1 goto fail
set "SLIM_WHL="
set /p SLIM_WHL=<"%TEMP%\gd_slim_whl.tmp"
del /f /q "%TEMP%\gd_slim_whl.tmp" >nul 2>&1
if not defined SLIM_WHL (
  echo [ERROR] Slim OpenCV build finished but wheel was not found under %PROJECT_DIR%build\wheels
  goto fail
)

:install_slim_opencv
echo ^>^>^> Preparing isolated packaging venv with slim OpenCV: %SLIM_WHL%
set "PACK_VENV=%TEMP%\gradedesk_pack_venv_%RANDOM%_%RANDOM%"
robocopy "%PROJECT_DIR%.venv" "%PACK_VENV%" /E /NFL /NDL /NJH /NJS /NC /NS /NP >nul
if errorlevel 8 goto fail
set "PACK_PY=%PACK_VENV%\Scripts\python.exe"
"%PACK_PY%" -m pip install --quiet --no-deps --force-reinstall "%SLIM_WHL%"
if errorlevel 1 goto fail
"%PACK_PY%" -c "import cv2; assert hasattr(cv2, 'SIFT_create') and hasattr(cv2, 'QRCodeEncoder_create')"
if errorlevel 1 goto fail

:after_slim_opencv
if "%GRADEDESK_BUNDLE_OCR%"=="1" (
  echo Bundling local OCR models into installer ^(GRADEDESK_BUNDLE_OCR=1^)...
  "%PACK_PY%" -m core.ocr_setup --bundled
  if errorlevel 1 goto fail
) else (
  echo Skipping bundled 30 MB OCR models ^(downloaded on demand to %%LOCALAPPDATA%%\GradeDesk\ocr-models on first offline OCR use^).
)

echo ^>^>^> [2/5] Building standalone Python backend sidecar (gradedesk-backend.exe)...
if exist "%PYI_WORK%" rmdir /s /q "%PYI_WORK%"
if exist "%PYI_DIST%" rmdir /s /q "%PYI_DIST%"
if exist "%RES_BACKEND_DIR%" rmdir /s /q "%RES_BACKEND_DIR%"
if not exist "%DESKTOP_DIR%\src-tauri\resources" mkdir "%DESKTOP_DIR%\src-tauri\resources"

"%PACK_PY%" -m PyInstaller ^
  --noconfirm --clean --onedir --console ^
  --name gradedesk-backend ^
  --workpath "%PYI_WORK%" ^
  --distpath "%PYI_DIST%" ^
  --specpath "%PYI_WORK%" ^
  --paths "%PROJECT_DIR%." ^
  --exclude-module tkinter ^
  --exclude-module _tkinter ^
  --exclude-module customtkinter ^
  --exclude-module darkdetect ^
  --exclude-module matplotlib ^
  --exclude-module scipy ^
  --exclude-module pypinyin ^
  --exclude-module PIL._avif ^
  --exclude-module PIL.AvifImagePlugin ^
  --exclude-module PIL._imagingtk ^
  --exclude-module PIL.ImageTk ^
  --exclude-module setuptools ^
  --exclude-module pkg_resources ^
  --exclude-module pip ^
  --exclude-module pydoc_data ^
  --exclude-module PyInstaller ^
  --exclude-module torch ^
  --exclude-module paddle ^
  --exclude-module openvino ^
  --exclude-module core.app_shell ^
  --exclude-module core.classroom_ui ^
  --exclude-module core.curriculum_ui ^
  --exclude-module core.reference_dialog ^
  --hidden-import uvicorn.logging ^
  --hidden-import uvicorn.loops.auto ^
  --hidden-import uvicorn.protocols.http.auto ^
  --hidden-import uvicorn.protocols.websockets.auto ^
  --hidden-import uvicorn.lifespan.on ^
  --hidden-import server.app ^
  --hidden-import server.session ^
  --hidden-import server.tasks ^
  --hidden-import server.workflow_ops ^
  --hidden-import server.review_print_ops ^
  --hidden-import core.pinyin_lite ^
  --hidden-import core.ocr_setup ^
  --hidden-import core.app_log ^
  --hidden-import core.native_dialog ^
  --hidden-import core.scan_capture ^
  --add-data "%PROJECT_DIR%LICENSE;." ^
  --add-data "%PROJECT_DIR%subjects;subjects" ^
  --add-data "%PROJECT_DIR%assets;assets" ^
  --collect-submodules core ^
  --collect-all rapidocr ^
  --collect-all onnxruntime ^
  --collect-all websockets ^
  server\main.py
if errorlevel 1 goto fail

move "%PYI_DIST%\gradedesk-backend" "%RES_BACKEND_DIR%"
if errorlevel 1 goto fail

echo ^>^>^> [3/5] Pruning verified-unused backend files and running sidecar smoke test...
set "PRUNE_FLAGS=--smoke-test"
if "%GRADEDESK_BUNDLE_OCR%"=="1" set "PRUNE_FLAGS=--bundle-ocr --smoke-test"
"%VENV_PY%" "%PROJECT_DIR%scripts\prune_win_backend.py" "%RES_BACKEND_DIR%" %PRUNE_FLAGS%
if errorlevel 1 goto fail

echo ^>^>^> [4/5] Building standalone Windows Tauri installer ^(bundles=%GRADEDESK_WIN_BUNDLES%^)...
pushd "%DESKTOP_DIR%"
call pnpm install --frozen-lockfile
if errorlevel 1 (popd & goto fail)
call pnpm tauri build --config src-tauri\tauri.standalone.conf.json --bundles %GRADEDESK_WIN_BUNDLES%
if errorlevel 1 (popd & goto fail)
popd

echo ^>^>^> [5/5] Cleaning temporary packaging environment...
if defined PACK_VENV if exist "%PACK_VENV%" rmdir /s /q "%PACK_VENV%"

echo Build complete! Find installers under desktop\src-tauri\target\release\bundle\
exit /b 0

:fail
if defined PACK_VENV if exist "%PACK_VENV%" rmdir /s /q "%PACK_VENV%"
echo Build failed. Please inspect the error output above.
exit /b 1
