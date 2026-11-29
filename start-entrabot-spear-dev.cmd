@echo off
rem Start Entrabot behind the SPEAR gateway in DEVELOPMENT mode: the same setup as
rem start-entrabot-spear.cmd (gateway with its ADFC checks, channel), but the shell and web tools stay
rem available for working on the code. Not for the PoC demo: use start-entrabot-spear.cmd.
setlocal
set "ENTRABOT_SPEAR_MODE=dev"
call "%~dp0start-entrabot-spear.cmd" %*
exit /b %ERRORLEVEL%
