# DAN — Project Context

DAN is a local AI agent for Android running in Termux without root.

## Environment
- Device: Samsung Galaxy S25 FE
- OS: Android / One UI
- Runtime: Termux
- Language: Python 3
- Inference: llama.cpp
- Default model endpoint: http://127.0.0.1:8080
- DAN HTTP server: 127.0.0.1:8090

## Files
- dan.py: agent core, model API, memory, HTTP server and tool dispatch.
- tools.py: workspace file operations, restricted shell, Python execution and Git inspection.
- android_tools.py: eight Android functions.
- workspace/: tool working directory.

## Persistence
SQLite stores messages, facts, events and tool audit records.

## Current limitation
android_tools.py contains eight Android functions, but they are not yet integrated into dan.py model tool dispatch.
