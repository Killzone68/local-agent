# DAN Architecture

## dan.py
- Connects to llama.cpp using the OpenAI-compatible chat completions API.
- Stores conversation history and facts in SQLite.
- Handles model tool calls.
- Runs the HTTP server.

## tools.py
- Lists and reads workspace files.
- Creates and writes workspace files.
- Runs an allowlist of shell commands.
- Runs Python scripts from workspace.
- Provides read-only Git operations.
- Records tool activity.

## android_tools.py
Implemented functions:
- get_battery
- get_device_info
- get_memory
- get_storage
- get_network
- list_apps
- launch_app
- open_settings

The Android module has its own execute(name, args) dispatcher.
It is not yet connected to dan.py.

## Storage
- data/dan.db
- logs/dan.log
- workspace/
