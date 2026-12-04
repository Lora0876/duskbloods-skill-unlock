@echo off
chcp 65001 >nul
title 技能替换 — 黄昏血族
cd /d "%~dp0"

set "PYW="
for %%P in (pythonw.exe) do if not defined PYW if not "%%~$PATH:P"=="" set "PYW=%%~$PATH:P"
if not defined PYW if exist "%LOCALAPPDATA%\Programs\Python\Python313\pythonw.exe" set "PYW=%LOCALAPPDATA%\Programs\Python\Python313\pythonw.exe"
if not defined PYW if exist "%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe" set "PYW=%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe"
if not defined PYW if exist "%LOCALAPPDATA%\Programs\Python\Python311\pythonw.exe" set "PYW=%LOCALAPPDATA%\Programs\Python\Python311\pythonw.exe"
if not defined PYW if exist "%LOCALAPPDATA%\Programs\Python\Python310\pythonw.exe" set "PYW=%LOCALAPPDATA%\Programs\Python\Python310\pythonw.exe"
if not defined PYW if exist "%ProgramFiles%\Python313\pythonw.exe" set "PYW=%ProgramFiles%\Python313\pythonw.exe"
if not defined PYW if exist "%ProgramFiles%\Python312\pythonw.exe" set "PYW=%ProgramFiles%\Python312\pythonw.exe"
if not defined PYW if exist "%ProgramFiles%\Python311\pythonw.exe" set "PYW=%ProgramFiles%\Python311\pythonw.exe"
if not defined PYW if exist "C:\Python313\pythonw.exe" set "PYW=C:\Python313\pythonw.exe"
if not defined PYW if exist "C:\Python312\pythonw.exe" set "PYW=C:\Python312\pythonw.exe"
if not defined PYW if exist "C:\Python311\pythonw.exe" set "PYW=C:\Python311\pythonw.exe"

if defined PYW goto run

echo.
echo   没有找到 Python，工具需要 Python 3.10 以上（自带 tkinter）。
echo.
echo   1) 去 python.org 下载安装，安装时勾选 "Add python.exe to PATH"
echo   2) 装完再双击本文件
echo.
echo   只装补丁不需要 Python：右键 install.ps1 -_ 使用 PowerShell 运行 即可。
echo.
pause
exit /b 1

:run
start "" "%PYW%" "%~dp0skill_swap.py"
exit /b 0