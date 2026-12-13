@echo off
title AI Blog - Gemini free + Claude subscription check
echo Subscription AI check: runs the official claude program with your subscription login only, 1 run per consent.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\Start-AIBlog-GeminiFree-Prompt.ps1" -ClaudeReview
echo.
echo App stopped. Press any key to close this window.
pause >nul
