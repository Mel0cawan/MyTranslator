@echo off
title MyTranslator
cd /d "%~dp0"
set PYTHONUTF8=1
rem .venv\instalado guarda a lista ja instalada; se requirements.txt mudar, instala o que falta
fc /b requirements.txt .venv\instalado >nul 2>&1 || (
  echo Instalando componentes, cerca de 1,3 GB na primeira vez...
  if not exist .venv\Scripts\python.exe (
    py -3 -m venv .venv || goto erro
  )
  .venv\Scripts\python -m pip install -r requirements.txt || goto erro
  echo Preparando previa local do Gaming em portugues...
  .venv\Scripts\python gaming_fast.py || echo Previa indisponivel. A traducao pelo Ollama continua ativa.
  copy /y requirements.txt .venv\instalado >nul
)
echo O MyTranslator esta aberto. Feche esta janela para encerrar.
.venv\Scripts\python app.py || goto erro
exit /b
:erro
echo.
echo Nao foi possivel iniciar. Veja a mensagem acima.
pause
