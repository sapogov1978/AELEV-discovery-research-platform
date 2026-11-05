@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
title Установка модели
set "PSModulePath="
set "DRP_MODEL_ROOT=%~dp0."
set "DRP_STATION_ARCH=%PROCESSOR_ARCHITECTURE%"
if defined PROCESSOR_ARCHITEW6432 set "DRP_STATION_ARCH=%PROCESSOR_ARCHITEW6432%"
if /i "%DRP_STATION_ARCH%"=="AMD64" goto prepare
if /i "%DRP_STATION_ARCH%"=="ARM64" goto prepare
echo Эта установка предназначена для 64-разрядной Windows.
pause
exit /b 2
:prepare
attrib +h "%~dp0_files" >nul 2>&1
echo Подготавливаю среду установки модели...
powershell.exe -NoProfile -NonInteractive -Command "$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'; try { $root=Join-Path $env:DRP_MODEL_ROOT '_files'; $m=Get-Content -LiteralPath (Join-Path $root 'model.json') -Raw -Encoding UTF8 | ConvertFrom-Json; $a=$env:DRP_STATION_ARCH.ToLowerInvariant(); $p=$m.python.architectures.$a; if (!$p -or $p.url -notmatch '^https://www\.python\.org/ftp/python/3\.13\.7/python-3\.13\.7-embed-(amd64|arm64)\.zip$') { throw 'SOURCE' }; $target=Join-Path $root ('python\'+$a); $stamp=Join-Path $target '.ready'; if (!(Test-Path -LiteralPath $stamp) -or (Get-Content -LiteralPath $stamp -Raw).Trim() -ne $p.sha256) { $null=New-Item -ItemType Directory -Path $target -Force; $zip=Join-Path $target 'runtime.zip'; Invoke-WebRequest -UseBasicParsing -TimeoutSec 120 -Uri $p.url -OutFile $zip; if ((Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash.ToLowerInvariant() -ne $p.sha256) { throw 'HASH' }; Expand-Archive -LiteralPath $zip -DestinationPath $target -Force; [IO.File]::WriteAllText($stamp,$p.sha256) } } catch { Write-Host 'Не удалось подготовить среду. Проверьте, что репозиторий извлечён целиком и доступен интернет, затем повторите запуск.'; exit 2 }"
if errorlevel 1 goto failed
"%~dp0_files\python\%DRP_STATION_ARCH%\python.exe" -I "%~dp0_files\bootstrap.py" "%~dp0."
set "DRP_STATION_EXIT=%ERRORLEVEL%"
echo.
pause
exit /b %DRP_STATION_EXIT%
:failed
pause
exit /b 2
