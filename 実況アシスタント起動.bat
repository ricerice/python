@echo off
chcp 65001 >nul
cd /d "C:\Users\goodr\OneDrive\ドキュメント\_OBS\_音ポイス\python"

set OBS_WS_HOST=127.0.0.1
set OBS_WS_PORT=4455
set OBS_WS_PASSWORD=1NjywuOLxqeOcxsQ
set OBS_BROWSER_SOURCES=HTML_つむぎ,HTML_ポイス
set VOICE_OUTPUT_DEVICE=CABLE Input
set VOICE_OUTPUT_RATE=48000

python assistant.py
pause