@echo off
chcp 65001 >nul
title 还原原版 — 黄昏血族
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" -Restore
if errorlevel 1 pause