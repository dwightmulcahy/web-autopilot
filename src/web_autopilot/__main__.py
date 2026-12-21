"""python -m web_autopilot serve | migrate | create-admin | check"""
import argparse
import getpass
import json
import os
import shutil
import sys
from pathlib import Path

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


def _open(settings: Settings):
    migrate_quietly(settings)
    return db.connect(settings.db_path)


def migrate_quietly(settings: Settings) -> None:
    prepare_data_dir(settings.data_dir)
    con = db.connect(settings.db_path)
    try:
        db.migrate(con, settings.data_dir / "backups")
    finally:
        con.close()


def automation_import(settings: Settings, path: str) -> int:
    from .automations import save
    from .engine.schema import parse
    try:
        automation = parse(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        print(f"Can't import {path}: {e}", file=sys.stderr)
        return 1
    con = _open(settings)
    try:
        v = save(con, automation, "cli")
    finally:
        con.close()
    print(f"{automation.name}: version {v.version} (id {v.automation_id})")
    return 0


def automation_export(settings: Settings, ref: str) -> int:
    from . import automations
    con = _open(settings)
    try:
        v = automations.latest(con, automations.find(con, ref))
    except LookupError as e:
        print(str(e), file=sys.stderr)
        return 1
    finally:
        con.close()
    print(json.dumps(v.automation.model_dump(mode="json"), indent=2))
    return 0


def automation_list(settings: Settings) -> int:
    from . import automations
    con = _open(settings)
    try:
        for row in automations.listing(con):
            print(f"{row['id']:>4}  {row['name']}  v{row['version']}  last run: {row['last_status'] or '-'}")
    finally:
        con.close()
    return 0


def run(settings: Settings, ref: str, test: bool, variables: list[str], secrets: list[str]) -> int:
    from . import automations
    values = {}
    for item in variables:
        name, sep, value = item.partition("=")
        if not sep:
            print(f"--var needs NAME=VALUE, not {item!r}", file=sys.stderr)
            return 2
        values[name] = value
    secret_values = {name: getpass.getpass(f"{name}: ") for name in secrets}
    setup_logging(settings)
    con = _open(settings)
    try:
        run_id = automations.create_run(con, automations.find(con, ref), "test" if test else "manual", values, "cli")
    except LookupError as e:
        print(str(e), file=sys.stderr)
        return 1
    finally:
        con.close()
    result = automations.execute(settings, run_id, secret_values)
    for step in result.steps:
        print(f"  {step.index + 1:>3} {step.type:<9} {step.status:<17} {step.detail}")
    print(f"run {run_id}: {result.status}" + (f" ({result.message})" if result.message else ""))
    if result.status == "awaiting_approval":
        print(f"Approve with: web-autopilot approve {run_id}")
    return 0 if result.status == "succeeded" else 1


def approve(settings: Settings, run_id: int) -> int:
    from . import automations
    con = _open(settings)
    try:
        steps = automations.approve_run(con, run_id, "cli")
    except LookupError as e:
        print(str(e), file=sys.stderr)
        return 1
    finally:
        con.close()
    print(f"approved {len(steps)} step(s): {', '.join(steps) or 'none waiting'}")
    return 0


def cleanup(settings: Settings) -> int:
    from . import retention
    con = _open(settings)
    try:
        counts = retention.cleanup(settings, con)
    finally:
        con.close()
    print("removed " + ", ".join(f"{v} {k}" for k, v in counts.items()))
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
    rows.append(("email", True, f"{settings.smtp_host} as {settings.smtp_user}" if settings.smtp_configured
                 else "not set up: notifications are kept in the outbox"))
    rows.append(("retention", True, f"runs {settings.run_retention_days} days, screenshots "
                 f"{settings.screenshot_retention_days} days"))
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
    imp = sub.add_parser("import", help="import an automation from a JSON file (a new version if it changed)")
    imp.add_argument("file")
    exp = sub.add_parser("export", help="print an automation's latest version as JSON")
    exp.add_argument("automation")
    sub.add_parser("list", help="list automations")
    runner = sub.add_parser("run", help="run an automation now")
    runner.add_argument("automation")
    runner.add_argument("--test", action="store_true", help="a test run: passing marks this version tested")
    runner.add_argument("--var", action="append", default=[], metavar="NAME=VALUE")
    runner.add_argument("--secret", action="append", default=[], metavar="NAME", help="ask for a secret variable")
    appr = sub.add_parser("approve", help="approve the steps a run stopped for")
    appr.add_argument("run_id", type=int)
    sub.add_parser("cleanup", help="delete runs, screenshots and messages older than the retention settings")
    args = parser.parse_args(argv)
    settings = _settings()
    if args.command == "serve":
        return serve(settings)
    if args.command == "migrate":
        return migrate(settings)
    if args.command == "create-admin":
        return create_admin(settings, args.username)
    if args.command == "import":
        return automation_import(settings, args.file)
    if args.command == "export":
        return automation_export(settings, args.automation)
    if args.command == "list":
        return automation_list(settings)
    if args.command == "run":
        return run(settings, args.automation, args.test, args.var, args.secret)
    if args.command == "approve":
        return approve(settings, args.run_id)
    if args.command == "cleanup":
        return cleanup(settings)
    return check(settings)


if __name__ == "__main__":
    raise SystemExit(main())
