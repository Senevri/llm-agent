@echo off
set "ROOT=%~dp0"
"%ROOT%.venv\Scripts\python.exe" "%ROOT%\agent\llm_repl.py" %*
