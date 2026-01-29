@echo off
echo Building Dictation App...
echo.

REM Check if PyInstaller is installed
pip show pyinstaller >nul 2>&1
if errorlevel 1 (
    echo Installing PyInstaller...
    pip install pyinstaller
)

REM Build the exe
echo Creating executable...
pyinstaller --onefile --windowed --name "Dictation" --icon=NONE dictation.py

echo.
echo Done! Executable is at: dist\Dictation.exe
echo.
pause
