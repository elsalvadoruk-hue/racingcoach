@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
pushd "%~dp0"
if errorlevel 1 exit /b 1
call "scripts\find_python.bat"
if not defined COACH_PYTHON goto no_python
if defined COACH_PY_BUNDLED (
  set "PYTHONHOME="
  set "PYTHONPATH="
  set "PYTHONSTARTUP="
  set "PYTHONNOUSERSITE=1"
)
call %COACH_PYTHON% -X utf8 "scripts\lmu_slip_test.py" start %*
set "LMU_TEST_EXIT=%errorlevel%"
popd
pause
exit /b %LMU_TEST_EXIT%
:no_python
echo Python 3.10 이상이 필요합니다. 설치.bat을 먼저 실행하세요.
popd
pause
exit /b 1
