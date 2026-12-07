# Development

Use Python 3.11 x64 on Windows with Chrome or Edge installed.

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py gui
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Run `build.cmd` to create an isolated build environment and a portable folder/ZIP in `dist/`. Only the runtime, launchers, README and licenses are included in the portable ZIP; source and tests stay in the repository. The build manifest records component versions and file hashes. `AFK-Zen.exe self-test` checks the packaged UI toolkit, browser connection and worker startup without using an account.

Never commit `.session`, local configuration, logs, reports, credentials, browser profiles or build environments. Build release assets from this clean source tree, not from a folder used for real account sessions.

Source contributions use the repository's MIT License. Third-party components retain their original licenses.
