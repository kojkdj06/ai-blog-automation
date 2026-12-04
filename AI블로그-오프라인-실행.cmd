@echo off
title AI Blog - offline
echo AI Blog (offline mode, no external AI)
start "" /min cmd /c "timeout /t 8 /nobreak >nul & start http://127.0.0.1:8501"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\Start-AIBlog.ps1"
echo.
echo App stopped. Press any key to close this window.
pause >nul
