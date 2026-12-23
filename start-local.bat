@echo off
rem Insight Workbench - Windows local one-click launcher
rem Double-click to start; pass "nopause" to skip opening the browser and the final pause.
set "EXTRA="
if /i "%~1"=="nopause" set "EXTRA=-NoPause -NoBrowser"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\start-local.ps1" %EXTRA%
