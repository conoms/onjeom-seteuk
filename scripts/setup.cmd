@echo off
rem Prepares this computer for the skill. Administrator rights are not needed.
rem   First run: puts the official Python (signed by the Python Software Foundation) in %USERPROFILE%\.seteuk-harness\python
rem   Every run: scripts\setup.py checks the packages and prints the paths the skill uses
rem Student files are never touched and nothing is uploaded.
setlocal
set "BASE=%USERPROFILE%\.seteuk-harness"
set "PY=%BASE%\python\python.exe"
set "WORK=%BASE%\tmp"
set "SYS=%SystemRoot%\System32"
set "PY_URL=https://api.nuget.org/v3-flatcontainer/python/3.13.17/python.3.13.17.nupkg"
set "PY_SHA=dce409744b088f94c6e37ba41f8100c384c27e029e843237364c602d30d475e5"

if exist "%PY%" goto run
rem A folder cloned with git uses the Python its developer already has.
if exist "%~dp0..\.git" goto git

if exist "%WORK%" rmdir /s /q "%WORK%"
mkdir "%WORK%" 2>nul
if not exist "%WORK%" (set "WHY=Cannot create %WORK%" & goto fail)
echo Downloading Python (15 MB)
"%SYS%\curl.exe" -fsSL --retry 2 --ssl-revoke-best-effort -o "%WORK%\python.zip" "%PY_URL%"
if errorlevel 1 (set "WHY=Python download failed. Check the internet connection or whether the school network blocks api.nuget.org" & goto fail)
"%SYS%\certutil.exe" -hashfile "%WORK%\python.zip" SHA256 | "%SYS%\findstr.exe" /i "%PY_SHA%" >nul
if errorlevel 1 (set "WHY=The downloaded Python file is damaged or was changed. Run setup again" & goto fail)
"%SYS%\tar.exe" -xf "%WORK%\python.zip" -C "%WORK%" tools
if errorlevel 1 (set "WHY=Python could not be unpacked" & goto fail)
if exist "%BASE%\python" rmdir /s /q "%BASE%\python"
move "%WORK%\tools" "%BASE%\python" >nul
if not exist "%PY%" (set "WHY=Python could not be placed in %BASE%\python" & goto fail)
rmdir /s /q "%WORK%" 2>nul

:run
"%PY%" -I "%~dp0setup.py" %*
exit /b %ERRORLEVEL%

:git
set "PY=python"
where py >nul 2>nul && set "PY=py"
%PY% -I "%~dp0setup.py" %*
exit /b %ERRORLEVEL%

:fail
echo [FAILED] %WHY%
if exist "%WORK%" rmdir /s /q "%WORK%" 2>nul
exit /b 1
