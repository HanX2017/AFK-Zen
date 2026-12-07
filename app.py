import argparse
import json
import sys
from pathlib import Path

from afk_zen.runner import DEFAULTS, Report, TesterError, Stopped, account_action, load_config, run

ROOT = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent


def main():
    # Frozen Python does not consistently honor PYTHONIOENCODING on Windows.
    # GUI workers always communicate using UTF-8 JSON, independent of system locale.
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="AFK-Zen 背景播放與學習數據")
    parser.add_argument("command", nargs="?", choices=("gui", "login", "logout", "run", "stats", "auth", "self-test"), default="gui")
    parser.add_argument("--config", type=Path, default=ROOT / "config.json")
    parser.add_argument("--stop-file", type=Path, default=ROOT / ".control" / "cli.stop")
    parser.add_argument("--control-file", type=Path)
    parser.add_argument("--logging", choices=("on", "off"))
    args = parser.parse_args()
    if args.command == "self-test":
        from afk_zen.portable import self_test
        return self_test(ROOT)
    if args.command == "gui":
        if getattr(sys, "frozen", False):
            from afk_zen.portable import hide_private_console
            hide_private_console()
        from afk_zen.ui import gui
        gui(ROOT)
        return 0
    logging = args.logging != "off"
    try:
        try:
            settings = {**DEFAULTS, **json.loads(args.config.read_text(encoding="utf-8-sig"))}
        except (OSError, ValueError):
            settings = DEFAULTS.copy()
        logging = settings["logging_enabled"] if args.logging is None else args.logging == "on"
        if args.command == "run":
            config = load_config(args.config)
            config["logging_enabled"] = logging
            return run(ROOT, config, args.stop_file, args.control_file)
        return account_action(ROOT, args.command, args.stop_file, logging)
    except (Stopped, KeyboardInterrupt):
        return 2
    except Exception as exc:
        log = Report(ROOT, action=args.command, enabled=logging)
        message = str(exc) if isinstance(exc, TesterError) else f"無法啟動（{type(exc).__name__}）。請確認安裝與設定。"
        log.emit("error", message=message)
        log.finish("error")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
