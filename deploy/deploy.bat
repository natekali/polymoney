@echo off
REM Polymoney Bot - Quick Deploy Script for Windows
REM Usage: deploy.bat YOUR_NUK_IP_ADDRESS

setlocal enabledelayedexpansion

if "%1"=="" (
    echo.
    echo Usage: deploy.bat ^<NUK_IP_ADDRESS^>
    echo Example: deploy.bat 192.168.1.100
    echo.
    pause
    exit /b 1
)

set HOST=%1
set USER=nate
set PASSWORD=natekali
set REMOTE_DIR=/home/nate/apps

echo.
echo ============================================================
echo  POLYMONEY BOT - QUICK DEPLOYMENT
echo ============================================================
echo  Target: %USER%@%HOST%
echo.

REM Check for SSH
where ssh >nul 2>&1
if errorlevel 1 (
    echo ERROR: SSH not found. Enable OpenSSH in Windows Features.
    pause
    exit /b 1
)

echo [1/4] Creating remote directory...
ssh %USER%@%HOST% "mkdir -p %REMOTE_DIR%"

echo.
echo [2/4] Transferring project files...
echo      This may take a few minutes...
scp -r "%~dp0.." %USER%@%HOST%:%REMOTE_DIR%/polymoney

echo.
echo [3/4] Running server setup script...
ssh %USER%@%HOST% "cd %REMOTE_DIR%/polymoney/deploy && chmod +x server_setup.sh && ./server_setup.sh"

echo.
echo [4/4] Verifying deployment...
ssh %USER%@%HOST% "cd %REMOTE_DIR%/polymoney && source venv/bin/activate && python --version"

echo.
echo ============================================================
echo  DEPLOYMENT COMPLETE!
echo ============================================================
echo.
echo Next steps:
echo   1. SSH into server: ssh %USER%@%HOST%
echo   2. Setup VPN: protonvpn-cli login ^&^& protonvpn-cli connect --cc NL
echo   3. Test bot: cd ~/apps/polymoney ^&^& source venv/bin/activate ^&^& python -m bot.main --dry-run
echo   4. Start service: sudo systemctl start polymoney
echo.

pause
