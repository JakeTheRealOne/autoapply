@echo off
rem Double-click to set up (first run) and start AutoApply.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1" %*
if errorlevel 1 pause
