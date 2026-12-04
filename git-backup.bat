@echo off
rem @git-backup-verification script
setlocal EnableExtensions
cd /d "%~dp0" || exit /b 1
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -X utf8 -B "%~dp0publish_github.py" %*
) else (
  py -3.11 -X utf8 -B "%~dp0publish_github.py" %*
)
exit /b %errorlevel%
