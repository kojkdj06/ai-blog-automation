@echo off
title AI Blog - daily auto draft: weekly permission
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\Confirm-AIBlog-AutoDaily.ps1"
echo.
echo Press any key to close this window.
pause >nul
