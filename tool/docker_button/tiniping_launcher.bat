@echo off
chcp 65001 >nul
rem Launcher for library buttons: tiniping://start , tiniping://stop
set "ARG=%~1"
cd /d "%~dp0..\.."
echo %ARG% | find /i "stop" >nul && (call "도커종료.bat" & exit /b)
call "도커실행.bat"
