@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

set "URL=http://127.0.0.1:8000/app/"
set "PORT=8000"

where python >nul 2>nul
if errorlevel 1 goto :no_python

if not exist ".venv\Scripts\python.exe" goto :make_venv
goto :have_venv

:make_venv
echo [1/4] Creating the virtual environment...
python -m venv .venv
if errorlevel 1 goto :failed

:have_venv
call ".venv\Scripts\activate.bat"

if exist ".venv\Scripts\entagon.exe" goto :have_package
echo [2/4] Installing Entagon and its dependencies. The first run takes a few minutes...
python -m pip install --disable-pip-version-check -e ".[fast]"
if errorlevel 1 goto :failed

:have_package
if exist ".env" goto :have_env
echo [3/4] Creating .env from .env.example...
copy /y ".env.example" ".env" >nul
echo.
echo Set ENTAGON_DATABASE_URL in Notepad to your own PostgreSQL login, for example:
echo   postgresql+psycopg://postgres:YOURPASSWORD@localhost:5432/entagon
echo Save the file, close Notepad, and run this file again.
start "" notepad ".env"
pause
exit /b 1

:have_env
findstr /c:"ubuntu:ubuntu" ".env" >nul
if not errorlevel 1 goto :fix_env
goto :start

:fix_env
echo .env still points at the Linux demo database user.
echo Change ENTAGON_DATABASE_URL to your own PostgreSQL login, save the file, then run this file again.
start "" notepad ".env"
pause
exit /b 1

:start
echo [4/4] Preparing the database and starting the desk...
entagon init
if errorlevel 1 goto :failed

echo.
echo Entagon is starting at %URL%
echo Close the "Entagon server" window to stop it.
start "Entagon server" ".venv\Scripts\entagon.exe" serve --host 0.0.0.0 --port %PORT%
timeout /t 3 >nul
echo Starting the trading worker - it only trades platforms you have armed.
start "Entagon worker" ".venv\Scripts\entagon.exe" worker --interval 60
timeout /t 2 >nul
start "" "%URL%"
exit /b 0

:no_python
echo Python was not found.
echo Install Python 3.11 or newer from https://www.python.org/downloads/windows/
echo and tick "Add python.exe to PATH" during setup, then run this file again.
pause
exit /b 1

:failed
echo.
echo Startup failed. Read the message above.
echo If it was a database connection error, the database may not exist yet. Create it with:
echo   psql -U postgres -c "CREATE DATABASE entagon;"
echo from a PostgreSQL command prompt, then run this file again.
pause
exit /b 1
