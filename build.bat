@echo off
rem Builds dist\Fountainhead.exe, then dist\FountainheadSetup-<version>.exe (needs Inno Setup:
rem   winget install -e --id JRSoftware.InnoSetup --scope user ).
setlocal
cd /d "%~dp0"
py -c "import sys" >nul 2>&1 || (
  echo Python not found, installing via winget...
  winget install -e --id Python.Python.3.12 --accept-source-agreements --accept-package-agreements || exit /b 1
  echo Python installed. Close this window and run build.bat again.
  exit /b 2
)
py -m pip install -q playwright pyinstaller pystray pillow pypdf pyflakes uiautomation winrt-runtime winrt-Windows.Foundation winrt-Windows.Foundation.Collections winrt-Windows.Globalization winrt-Windows.Graphics.Imaging winrt-Windows.Media.Ocr winrt-Windows.Storage.Streams || exit /b 1
rem The version comes from APP_VERSION in fountainhead.py; stamp.py writes it into version.txt.
for /f %%v in ('py "%~dp0stamp.py"') do set "VER=%%v"
if not defined VER exit /b 1
echo Building Fountainhead %VER%
py -m PyInstaller --noconfirm --onefile --windowed --name Fountainhead --icon "%~dp0logo.ico" ^
  --add-data "%~dp0logo.png;." --add-data "%~dp0ui.html;." --add-data "%~dp0vendor;vendor" --collect-all playwright --collect-all uiautomation --collect-all comtypes --collect-all winrt --hidden-import pystray._win32 --version-file "%~dp0version.txt" ^
  --distpath "%~dp0dist" --workpath "%TEMP%\fh-build" --specpath "%TEMP%\fh-build" "%~dp0fountainhead.py" || exit /b 1

set "ISCC=%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe"
if not exist "%ISCC%" set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if not exist "%ISCC%" (
  echo Built dist\Fountainhead.exe. For the installer, install Inno Setup and run this again.
  exit /b 0
)
"%ISCC%" /Q /DAppVer=%VER% "%~dp0installer.iss" || exit /b 1
echo Built dist\FountainheadSetup-%VER%.exe
