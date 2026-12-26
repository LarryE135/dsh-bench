@echo off
setlocal
pushd "%~dp0" || exit /b 2
set "runner=python"
where py >nul 2>nul && set "runner=py -3"
%runner% -c "import sys;sys.exit(sys.version_info < (3,11))" >nul 2>nul
if errorlevel 1 (
  python -c "import sys;sys.exit(sys.version_info < (3,11))" >nul 2>nul
  if errorlevel 1 (
    echo Python 3.11+ is required. Install Python and enable the py launcher or PATH.
    if /i not "%~1"=="--no-pause" pause
    popd
    exit /b 2
  )
  set "runner=python"
)
%runner% -X utf8 -B cli.py self-test
set "rc=%errorlevel%"
popd
echo.
echo Self-test exit code: %rc%
if /i not "%~1"=="--no-pause" pause
exit /b %rc%
