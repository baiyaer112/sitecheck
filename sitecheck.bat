@echo off
rem 双击启动。优先用 pythonw（不弹黑框），没有就退回 python。
where pythonw >nul 2>nul
if %errorlevel%==0 (
    start "" pythonw "%~dp0app.py"
    exit /b 0
)
where python >nul 2>nul
if %errorlevel%==0 (
    python "%~dp0app.py"
    exit /b 0
)
echo 没有找到 Python。请先安装 Python 3.9 以上（安装时勾选 tcl/tk），并把它加进 PATH。
pause
