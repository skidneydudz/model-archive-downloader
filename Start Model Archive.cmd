@echo off
setlocal
pushd "%~dp0" || exit /b 1
where py >nul 2>nul
if not errorlevel 1 (
    py -3 -c "import sys, tkinter; sys.exit(sys.version_info < (3,11))" >nul 2>nul
    if not errorlevel 1 goto launch_py
)
where python >nul 2>nul
if not errorlevel 1 (
    python -c "import sys, tkinter; sys.exit(sys.version_info < (3,11))" >nul 2>nul
    if not errorlevel 1 goto launch_python
)
echo Install Python 3.11 or newer with Tcl/Tk from https://www.python.org/downloads/windows/
echo Then double-click this file again.
pause
popd
exit /b 1

:launch_py
py -3 gui.py
goto finished

:launch_python
python gui.py

:finished
set "result=%errorlevel%"
if not "%result%"=="0" pause
popd
exit /b %result%
