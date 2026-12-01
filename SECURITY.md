# Security

Never publish:
- .key
- .env files
- API tokens or passwords
- SQLite databases
- Logs
- Backups
- GGUF model files
- Personal device or network information

File operations are restricted to workspace using safe_path.

Shell commands are restricted to an allowlist.

Python scripts run with Termux user permissions. This is not a sandbox.

Android functions depend on available Termux and Android commands and permissions.

Review tracked files before every public push.
