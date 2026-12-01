# Installation — Termux

## Requirements
- Android
- Termux
- Python 3
- Git
- llama.cpp
- Compatible GGUF model

## Project
Place dan.py, tools.py and android_tools.py in ~/DAN.

## Check syntax
python -m py_compile dan.py tools.py android_tools.py

## Start
Start llama-server first, then:

cd ~/DAN
python dan.py

Default model endpoint: http://127.0.0.1:8080

Override with DAN_MODEL_URL.

API key sources:
- DAN_LLAMA_API_KEY
- LLAMA_API_KEY
- ~/DAN/.key

Keep credentials private.
Some Android functions require Termux:API and Android permissions.
