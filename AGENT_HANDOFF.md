# DAN Agent Handoff

Continue development of DAN, a local Android AI agent running in Termux without root.

Read first:
1. dan.py
2. tools.py
3. android_tools.py
4. README.md
5. ARCHITECTURE.md
6. SECURITY.md
7. ROADMAP.md

## Current implementation

dan.py:
- llama.cpp API client
- SQLite history and facts
- Model tool dispatcher
- HTTP server

tools.py:
- Workspace file operations
- Restricted shell commands
- Python script execution
- Read-only Git operations

android_tools.py:
- get_battery
- get_device_info
- get_memory
- get_storage
- get_network
- list_apps
- launch_app
- open_settings

## Immediate task

Integrate the eight Android functions into dan.py.

Inspect the full tool schemas, execute_model_tool(), and chat() tool-call loop before editing.

Test each Android function independently and then through model tool calls.

## Constraints
- Android / Termux
- No root
- No PC requirement
- Local llama.cpp server
- Preserve existing working tools
- Do not add unrestricted shell execution
- Do not expose credentials

Run python -m py_compile after changes.
Update documentation when behavior changes.
