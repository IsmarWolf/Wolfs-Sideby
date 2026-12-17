@echo off
chcp 65001 >nul
title Sideby
cd /d "%~dp0"

set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY (
  where python >nul 2>nul && set "PY=python"
)
if not defined PY (
  echo Nao achei o Python neste PC.
  echo Instale o Python 3.12 em https://www.python.org/downloads/ ^(marque "Add python.exe to PATH"^)
  echo e abra este arquivo de novo.
  pause
  exit /b 1
)

%PY% -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)"
if errorlevel 1 (
  echo O Sideby precisa do Python 3.11 ou mais novo.
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo Preparando o app pela primeira vez, leva um minutinho...
  %PY% -m venv .venv || (echo Falhou ao criar o ambiente. & pause & exit /b 1)
)
rem reinstala quando o requirements.txt mudar (versao nova do app)
fc /b requirements.txt ".venv\req.txt" >nul 2>nul
if errorlevel 1 (
  echo Instalando o que o app precisa...
  ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt || (echo Falhou ao instalar as dependencias. & pause & exit /b 1)
  copy /y requirements.txt ".venv\req.txt" >nul
)

".venv\Scripts\python.exe" app.py %*
if errorlevel 1 pause
