@echo off
rem Starts OrbitPostcard. If Python is missing, it offers to install it with winget, the package manager of Windows.
rem Startet OrbitPostcard. Fehlt Python, bietet es die Installation mit winget an, dem Paketmanager von Windows.
setlocal
title OrbitPostcard
cd /d "%~dp0"

if exist "OrbitPostcard.pyw" goto search
echo Please unzip the whole folder first, then start this file again.
echo Bitte zuerst den ganzen Ordner entpacken, dann diese Datei nochmals starten.
echo.
pause
exit /b 1

:search
call :find
if defined PY goto start

echo OrbitPostcard needs Python 3.10 or newer. It was not found on this PC.
echo OrbitPostcard braucht Python 3.10 oder neuer. Auf diesem PC wurde es nicht gefunden.
echo.
winget --version >nul 2>nul
if errorlevel 1 goto manual

echo Python 3.13 can be installed now. Windows downloads it from python.org, about 30 MB.
echo Python 3.13 kann jetzt installiert werden. Windows laedt es von python.org, etwa 30 MB.
echo.
set "ANSWER="
set /p "ANSWER=Install Python now? / Python jetzt installieren? [Y/J = yes/ja, N = no/nein]: "
if /i "%ANSWER%"=="y" goto install
if /i "%ANSWER%"=="j" goto install
if /i "%ANSWER%"=="yes" goto install
if /i "%ANSWER%"=="ja" goto install
echo.
echo Nothing was installed. / Es wurde nichts installiert.
echo.
pause
exit /b 1

:install
echo.
winget install --exact --id Python.Python.3.13 --source winget --scope user
echo.
call :find
if defined PY goto start
echo Python could not be installed automatically.
echo Python konnte nicht automatisch installiert werden.
echo.

:manual
echo Please install Python from https://www.python.org/downloads/ and start this file again.
echo Bitte installiere Python von https://www.python.org/downloads/ und starte diese Datei nochmals.
echo.
echo Press a key to open the page. / Taste druecken, um die Seite zu oeffnen.
pause >nul
start "" "https://www.python.org/downloads/"
exit /b 1

:start
echo Starting OrbitPostcard ... / OrbitPostcard startet ...
%PY% -c "import pathlib, subprocess, sys; p = pathlib.Path(sys.executable).with_name('pythonw.exe'); subprocess.Popen([str(p) if p.exists() else sys.executable, 'OrbitPostcard.pyw'])"
if errorlevel 1 pause
exit /b 0

rem ---- Looks for a real Python. The Microsoft Store placeholder fails this check. ----
:find
set "PY="
call :try py -3
if defined PY exit /b 0
call :try python
if defined PY exit /b 0
call :try "%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
if defined PY exit /b 0
for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python3*") do call :try "%%~D\python.exe"
if defined PY exit /b 0
for /d %%D in ("%ProgramFiles%\Python3*") do call :try "%%~D\python.exe"
exit /b 0

:try
%* -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>nul
if errorlevel 1 exit /b 1
set PY=%*
exit /b 0
