@echo off
setlocal
py -3 -I -c "import sys, tkinter; sys.exit(sys.version_info < (3,12))" >nul 2>&1
if not errorlevel 1 (
  py -3 -I "%~dp0mineru_downloader.py"
) else (
  python -I -c "import sys, tkinter; sys.exit(sys.version_info < (3,12))" >nul 2>&1
  if errorlevel 1 (
    echo Install Python 3.12+ with Tcl/Tk and add Python to PATH.
    pause
    exit /b 1
  )
  python -I "%~dp0mineru_downloader.py"
)
if errorlevel 1 pause
