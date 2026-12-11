@echo off
title MyTranslator
cd /d "%~dp0"
set PYTHONUTF8=1
if not exist .venv\instalado (
  echo Primeira vez: instalando componentes, cerca de 1,2 GB...
  py -3 -m venv .venv || goto erro
  .venv\Scripts\python -m pip install -r requirements.txt || goto erro
  echo ok> .venv\instalado
)
echo O MyTranslator esta aberto. Feche esta janela para encerrar.
.venv\Scripts\python app.py || goto erro
exit /b
:erro
echo.
echo Nao foi possivel iniciar. Veja a mensagem acima.
pause
