@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
title DRP - установка вычислительной станции
attrib +h "%~dp0_files" >nul 2>&1
set "DRP_STATION_ARCH=%PROCESSOR_ARCHITECTURE%"
if defined PROCESSOR_ARCHITEW6432 set "DRP_STATION_ARCH=%PROCESSOR_ARCHITEW6432%"
if /i "%DRP_STATION_ARCH%"=="AMD64" goto run
if /i "%DRP_STATION_ARCH%"=="ARM64" goto run
echo Эта установка предназначена для 64-разрядной Windows.
pause
exit /b 2
:run
if not exist "%~dp0_files\python\%DRP_STATION_ARCH%\python.exe" goto missing
"%~dp0_files\python\%DRP_STATION_ARCH%\python.exe" -I "%~dp0_files\installer.py" "%~dp0."
set "DRP_STATION_EXIT=%ERRORLEVEL%"
echo.
pause
exit /b %DRP_STATION_EXIT%
:missing
echo Не найдены внутренние файлы установщика.
echo Перенесите всю папку установки целиком и запустите этот же файл.
pause
exit /b 2
