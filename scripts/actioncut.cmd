@echo off
setlocal
set "ROOT=%~dp0.."
if defined PYTHONPATH (set "PYTHONPATH=%ROOT%;%PYTHONPATH%") else (set "PYTHONPATH=%ROOT%")
set "PY=python"
if defined ACTIONCUT_PYTHON set "PY=%ACTIONCUT_PYTHON%"
"%PY%" -m actioncut %*
exit /b %ERRORLEVEL%

