@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
 echo Run Start.bat successfully first.
 pause
 exit /b 1
)
".venv\Scripts\python.exe" -m pip install pyinstaller==6.16.0 pypinyin==0.55.0 customtkinter==5.2.2 websockets==15.0.1
if errorlevel 1 goto fail
".venv\Scripts\python.exe" -c "import openpyxl"
if errorlevel 1 goto fail
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean --windowed --onedir --name GradeDesk --collect-all websockets --collect-all rapidocr --collect-all onnxruntime --collect-all pypinyin --collect-all customtkinter --add-data "使用说明.txt;." --add-data "先读这里.md;." --add-data "subjects;subjects" --add-data "assets;assets" --add-data "LICENSE;." app.py
if errorlevel 1 goto fail
echo Build complete. Copy the ENTIRE dist\GradeDesk folder to another Windows PC.
pause
exit /b 0
:fail
echo Build failed. Save the error text for troubleshooting.
pause
