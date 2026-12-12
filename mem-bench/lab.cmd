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
    if "%~1"=="" pause
    popd
    exit /b 2
  )
  set "runner=python"
)
if "%~1"=="" (
  %runner% -X utf8 -B cli.py lab --open-report
) else (
  %runner% -X utf8 -B cli.py lab %*
)
set "rc=%errorlevel%"
popd
echo Lab exit code: %rc%
if "%~1"=="" pause
exit /b %rc%
