:; # Runs the PII hook. Lines starting with ":;" are for sh (macOS, Linux); the rest is for Windows cmd.
:; # Claude runs it only in conversations that called the skill, and it answers "deny" when Python is missing or the hook fails.
:; # Until Python is there, only the setup command described in setup_call.txt may run.
:; # With "always" (ChatGPT, Antigravity) it runs in every conversation, so it stays silent instead; step 0 of SKILL.md then stops the work.
:; # With "prompt" (Claude) it checks files attached with @ in the message, and a failure must not swallow the message.
:; dir=$(cd "$(dirname "$0")" && pwd); input=$(cat); mode=--skill; [ "${1-}" = always ] && mode=
:; for python in "$HOME/.seteuk-harness/python/bin/python3" python3 python; do "$python" -I -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null </dev/null && break; python=; done
:; [ -n "$python" ] && out=$(printf '%s' "$input" | "$python" -I "$dir/pii_guard_hook.py" $mode 2>/dev/null) && { printf '%s\n' "$out"; exit 0; }
:; [ -n "${1-}" ] && exit 0
:; [ -z "$python" ] && printf '%s\n' "$input" | grep -q -f "$dir/setup_call.txt" && exit 0
:; printf '%s\n' '{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"\uac1c\uc778\uc815\ubcf4 \ubcf4\ud638 \ucc28\ub2e8: \uc804\uc6a9 \ud30c\uc774\uc36c\uc774 \uc5c6\uc5b4 \uac1c\uc778\uc815\ubcf4 \ud6c5\uc774 \uc791\ub3d9\ud558\uc9c0 \uc54a\uc2b5\ub2c8\ub2e4. \uc900\ube44\uac00 \ub05d\ub0a0 \ub54c\uae4c\uc9c0 \ub2e4\ub978 \uc791\uc5c5\uc740 \ubaa8\ub450 \ub9c9\ud799\ub2c8\ub2e4. \uc0ac\uc6a9\uc790\uc5d0\uac8c \uc54c\ub9ac\uace0 \uc2b9\uc778\ubc1b\uc740 \ub4a4 \uc774 \uc2a4\ud0ac \ud3f4\ub354\uc758 \uc900\ube44 \uba85\ub839\ub9cc \ub2e4\ub978 \uba85\ub839\uacfc \uc11e\uc9c0 \ub9d0\uace0 \uc2e4\ud589\ud558\uc138\uc694. Windows\ub294 scripts/setup.cmd, macOS\uc640 Linux\ub294 scripts/setup.sh \uc785\ub2c8\ub2e4."}}'; exit 0
@echo off
setlocal
set "MODE=--skill"
if "%~1"=="always" set "MODE="
set "OWN=%USERPROFILE%\.seteuk-harness\python\python.exe"
set "PY=python"
where py >nul 2>nul && set "PY=py"
if exist "%OWN%" set PY="%OWN%"
if not exist "%OWN%" %PY% -I -c "import sys; sys.exit(sys.version_info < (3, 10))" <nul >nul 2>nul || set "PY="
if defined PY %PY% -I "%~dp0pii_guard_hook.py" %MODE% 2>nul
if defined PY if not errorlevel 1 exit /b 0
if not "%~1"=="" exit /b 0
if not defined PY findstr /r /g:"%~dp0setup_call.txt" >nul 2>nul
if not defined PY if not errorlevel 1 exit /b 0
echo {"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"\uac1c\uc778\uc815\ubcf4 \ubcf4\ud638 \ucc28\ub2e8: \uc804\uc6a9 \ud30c\uc774\uc36c\uc774 \uc5c6\uc5b4 \uac1c\uc778\uc815\ubcf4 \ud6c5\uc774 \uc791\ub3d9\ud558\uc9c0 \uc54a\uc2b5\ub2c8\ub2e4. \uc900\ube44\uac00 \ub05d\ub0a0 \ub54c\uae4c\uc9c0 \ub2e4\ub978 \uc791\uc5c5\uc740 \ubaa8\ub450 \ub9c9\ud799\ub2c8\ub2e4. \uc0ac\uc6a9\uc790\uc5d0\uac8c \uc54c\ub9ac\uace0 \uc2b9\uc778\ubc1b\uc740 \ub4a4 \uc774 \uc2a4\ud0ac \ud3f4\ub354\uc758 \uc900\ube44 \uba85\ub839\ub9cc \ub2e4\ub978 \uba85\ub839\uacfc \uc11e\uc9c0 \ub9d0\uace0 \uc2e4\ud589\ud558\uc138\uc694. Windows\ub294 scripts/setup.cmd, macOS\uc640 Linux\ub294 scripts/setup.sh \uc785\ub2c8\ub2e4."}}
exit /b 0
