@echo off
chcp 65001 >nul
title 安装 — 黄昏血族技能解锁
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
if errorlevel 1 pause