@echo off
title AI Blog - daily auto draft: run once now
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\Start-AIBlog-AutoDaily.ps1"
echo.
echo Result: %LOCALAPPDATA%\AIBlogAutomation\auto-daily-v1
echo Press any key to close this window.
pause >nul
