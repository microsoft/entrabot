@echo off
rem Start Entrabot behind the SPEAR gateway (spike). Set up once with spear\configure.py, which
rem writes this computer's spear\gateway.toml, spear\claude-mcp.json and spear\local.cmd;
rem see spear\README.md.
rem
rem The model gets two MCP servers and nothing else:
rem   gw                the SPEAR gateway: Entrabot's tools (Teams, Word, Excel) and Work IQ
rem                     Mail and OneDrive/SharePoint through entrabot-workiq-relay
rem   entrabot-channel  pushes Teams messages and email into the session; serves no tools
rem
rem Two modes, set by ENTRABOT_SPEAR_MODE:
rem   poc  (default)  Tools that would reach the network or run commands outside the gateway are
rem                   removed, the same way the SPEAR sandbox removes web_fetch from Copilot
rem                   (--excluded-tools). Use this for demos and anything the PoC claims.
rem   dev             The shell and web tools stay, for working on the code (git, tests).
rem                   start-entrabot-spear-dev.cmd starts this mode. The model can then reach
rem                   Microsoft 365 and the network around the gateway: not for demos.
rem Claude Code still runs this project's hooks itself in both modes; they don't use the
rem model's shell tool.
rem
rem This is a launch option: starting claude another way skips it. To enforce it, put the same
rem deny list in Claude Code's managed settings (spear\managed-settings.sample.json).
rem
rem Don't run this while the normal Entrabot (start-entrabot.cmd) is running: the channel
rem process takes the same lock and exits.
setlocal
cd /d "%~dp0"

set "EB_CLAUDE="
for %%I in (claude.exe claude.cmd) do if not defined EB_CLAUDE set "EB_CLAUDE=%%~$PATH:I"
if not defined EB_CLAUDE if exist "%USERPROFILE%\.local\bin\claude.exe" set "EB_CLAUDE=%USERPROFILE%\.local\bin\claude.exe"
if not defined EB_CLAUDE (
  echo Claude Code was not found on PATH or in %USERPROFILE%\.local\bin.
  exit /b 1
)
if not defined CLAUDE_CODE_GIT_BASH_PATH if not exist "%ProgramFiles%\Git\bin\bash.exe" if exist "%LOCALAPPDATA%\Programs\Git\bin\bash.exe" set "CLAUDE_CODE_GIT_BASH_PATH=%LOCALAPPDATA%\Programs\Git\bin\bash.exe"

rem claude.ai connectors are MCP servers too, outside the gateway.
set "ENABLE_CLAUDEAI_MCP_SERVERS=false"

rem The ADFC hooks PoC (poc\adfc-hooks) checks each file's sensitivity label before the read,
rem and blocks external email once a HIGH-risk file was read. Its label lookup runs as the
rem Agent User outside the gateway, so it needs the same .env and manifest as the gateway:
rem spear\local.cmd sets them.
if not exist "%~dp0spear\local.cmd" (
  echo This computer's SPEAR files are missing. Run once, from this folder:
  echo   .venv\Scripts\python.exe spear\configure.py --gateway-exe PATH-TO-spear-mcp-gateway.exe
  echo See spear\README.md.
  exit /b 1
)
call "%~dp0spear\local.cmd"

if not defined ENTRABOT_SPEAR_MODE set "ENTRABOT_SPEAR_MODE=poc"
if /i not "%ENTRABOT_SPEAR_MODE%"=="poc" if /i not "%ENTRABOT_SPEAR_MODE%"=="dev" (
  echo ENTRABOT_SPEAR_MODE must be poc or dev, not "%ENTRABOT_SPEAR_MODE%".
  exit /b 1
)
set "EB_DENY=--disallowedTools Bash PowerShell Monitor WebFetch WebSearch"
if /i "%ENTRABOT_SPEAR_MODE%"=="dev" set "EB_DENY="
if /i "%ENTRABOT_SPEAR_MODE%"=="dev" (
  echo DEVELOPMENT mode: shell and web tools are available, so the model can work around the
  echo gateway. Don't use this mode for the PoC demo; run start-entrabot-spear.cmd for that.
) else (
  echo PoC mode: shell and web tools are removed; the gateway is the only route to Microsoft 365.
)

set "EB_CALL="
if /i "%EB_CLAUDE:~-4%"==".cmd" set "EB_CALL=call"
%EB_CALL% "%EB_CLAUDE%" --strict-mcp-config --mcp-config "%~dp0spear\claude-mcp.json" --plugin-dir "%~dp0poc\adfc-hooks" %EB_DENY% --dangerously-load-development-channels server:entrabot-channel %*
exit /b %ERRORLEVEL%
