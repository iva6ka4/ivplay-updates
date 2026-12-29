@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
if not exist install.py goto unpack
set PYTHONUTF8=1
set "P=%LOCALAPPDATA%\ivplay-python"
if exist "%P%\python.exe" goto run
echo Первый запуск: скачиваю Python с python.org, около 11 МБ. В систему он не устанавливается.
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'; [Net.ServicePointManager]::SecurityProtocol='Tls12'; $z=$env:TEMP+'\ivplay-python.zip'; Invoke-WebRequest -UseBasicParsing 'https://www.python.org/ftp/python/3.12.10/python-3.12.10-embed-amd64.zip' -OutFile $z; if((Get-FileHash $z -Algorithm SHA256).Hash -ne '4ACBED6DD1C744B0376E3B1CF57CE906F9DC9E95E68824584C8099A63025A3C3'){throw 'SHA256'}; Expand-Archive $z $env:P -Force; Remove-Item $z"
if not exist "%P%\python.exe" goto failed
:run
"%P%\python.exe" install.py %*
goto end
:unpack
echo Сначала распакуйте архив целиком, затем запустите этот файл из папки install.
goto end
:failed
echo Не удалось скачать Python. Проверьте интернет и запустите ещё раз.
:end
if "%~1"=="" pause
