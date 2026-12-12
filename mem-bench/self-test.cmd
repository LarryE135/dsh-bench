@echo off
setlocal
pushd "%~dp0" || exit /b 2
where py >nul 2>nul
if errorlevel 1 (
  python -X utf8 cli.py self-test
) else (
  py -3 -X utf8 cli.py self-test
)
set "rc=%errorlevel%"
popd
echo.
echo Self-test exit code: %rc%
if /i not "%~1"=="--no-pause" pause
exit /b %rc%
