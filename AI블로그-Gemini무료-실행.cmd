@echo off
title AI Blog - Gemini free
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\Start-AIBlog-GeminiFree-Prompt.ps1" -ClaudeReview
echo.
echo App stopped. Press any key to close this window.
pause >nul
