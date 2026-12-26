@echo off
title AI Blog - Gemini free + Blogger private draft
echo Blogger private-draft mode: adds only oauth2.googleapis.com and www.googleapis.com.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\Start-AIBlog-GeminiFree-Prompt.ps1" -Blogger -ClaudeReview
echo.
echo App stopped. Press any key to close this window.
pause >nul
