@echo off
title AI Blog - daily auto draft: daily schedule on or off
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\Register-AIBlog-AutoDaily.ps1"
echo.
echo Press any key to close this window.
pause >nul
