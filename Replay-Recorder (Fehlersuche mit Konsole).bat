@echo off
title Replay-Recorder
cd /d "%~dp0"
".venv\Scripts\python.exe" replay_recorder.py
pause
