"""python -m web_autopilot serve | migrate | create-admin | check"""
import argparse
import getpass
import os
import shutil
import sys

from . import __version__, db, security
from .applog import redact, setup_logging
from .settings import Settings, SettingsError, prepare_data_dir


def _settings() -> Settings:
    try:
        return Settings.from_env()
    except SettingsError as e:
        print("Settings problems:\n" + "\n".join(f"  - {p}" for p in e.problems), file=sys.stderr)
        raise SystemExit(2) from None


def serve(settings: Settings) -> int:
    import uvicorn

    from .web.app import create_app
    prepare_data_dir(settings.data_dir)         # before logging creates files in it
    setup_logging(settings)
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port, log_config=None,
                proxy_headers=False, server_header=False, date_header=False)
    return 0


def migrate(settings: Settings) -> int:
    prepare_data_dir(settings.data_dir)
    con = db.connect(settings.db_path)
    try:
        applied = db.migrate(con, settings.data_dir / "backups")
        print(f"schema version {db.schema_version(con)}" + (f" (applied {applied})" if applied else " (up to date)"))
    finally:
        con.close()
    return 0


def create_admin(settings: Settings, username: str, password: str | None = None) -> int:
    migrate(settings)
    if password is None:
        password = getpass.getpass("Password: ")
        if getpass.getpass("Password again: ") != password:
            print("The passwords don't match.", file=sys.stderr)
            return 1
    redact.add(password)
    con = db.connect(settings.db_path)
    try:
        with db.transaction(con):
            security.create_user(con, username, password, is_admin=True)
    except ValueError as e:
        print(str(e), file=sys.stderr)
        return 1
    except db.sqlite3.IntegrityError:
        print(f"{username} already exists.", file=sys.stderr)
        return 1
    finally:
        con.close()
    security.remove_setup_token(settings.data_dir)
    print(f"Admin {username} created.")
    return 0


def check(settings: Settings) -> int:
    """Readiness report: exit 1 if anything that stops the app is wrong."""
    rows: list[tuple[str, bool, str]] = []
    try:
        warnings = prepare_data_dir(settings.data_dir)
        probe = settings.data_dir / ".write-test"
        probe.write_text("x")
        probe.unlink()
        rows.append(("data folder", True, f"{settings.data_dir} writable" + (f"; {warnings[0]}" if warnings else "")))
    except OSError as e:
        rows.append(("data folder", False, str(e)))
    try:
        con = db.connect(settings.db_path)
        version, known = db.schema_version(con), len(db.migrations())
        con.close()
        rows.append(("database", version <= known, f"schema {version} of {known}"))
    except Exception as e:
        rows.append(("database", False, str(e)))
    rows.append(("virtual display", bool(shutil.which("Xvfb")), shutil.which("Xvfb") or "Xvfb not installed"))
    root = hasattr(os, "geteuid") and os.geteuid() == 0
    rows.append(("browser sandbox", not root, "running as root: the sandbox can't run" if root else "non-root user"))
    rows.append(("cookies", True, "https only" if settings.cookie_secure else "also over plain http (LAN only)"))
    for name in settings.unknown:
        rows.append(("setting", True, f"unknown {name} ignored"))
    print(f"web-autopilot {__version__}")
    for name, ok, detail in rows:
        print(f"  {'ok ' if ok else 'BAD'} {name}: {detail}")
    return 0 if all(ok for _, ok, _ in rows) else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="web-autopilot")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("serve", help="run the web app")
    sub.add_parser("migrate", help="create or upgrade the database")
    admin = sub.add_parser("create-admin", help="create an admin account (asks for the password)")
    admin.add_argument("username")
    sub.add_parser("check", help="report whether the app can run here")
    args = parser.parse_args(argv)
    settings = _settings()
    if args.command == "serve":
        return serve(settings)
    if args.command == "migrate":
        return migrate(settings)
    if args.command == "create-admin":
        return create_admin(settings, args.username)
    return check(settings)


if __name__ == "__main__":
    raise SystemExit(main())
