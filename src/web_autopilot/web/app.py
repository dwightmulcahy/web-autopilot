"""The web app: health check, first-admin setup, sign-in, sign-out and password change."""
import contextlib
import hmac
import logging
import sqlite3
import sys
from collections.abc import Iterator
from importlib import resources
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .. import __version__, db, security
from ..settings import Settings, prepare_data_dir, secret_key
from .context import Context

log = logging.getLogger(__name__)
from .app_constants import COOKIE  # noqa: E402,F401  (re-exported)
HEADERS = {
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; "
                               "frame-ancestors 'none'; form-action 'self'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "X-Frame-Options": "DENY",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
}


class NotSignedIn(Exception):
    pass


def create_app(settings: Settings) -> FastAPI:
    for warning in prepare_data_dir(settings.data_dir):
        log.warning("%s", warning)
    secret_key(settings.secret_key_path)
    con = db.connect(settings.db_path)
    try:
        applied = db.migrate(con, settings.data_dir / "backups")
        if applied:
            log.info("Database migrated to schema version %s", applied[-1])
        needs_setup = security.user_count(con) == 0
    finally:
        con.close()
    if needs_setup:
        token = security.setup_token(settings.data_dir)
        # straight to the console, not the log: the event log keeps records, and the redactor would mask it
        print(f"web-autopilot: no admin account yet. Open /setup and enter this setup token: {token}\n"
              f"(also in {settings.data_dir / 'setup-token'})", file=sys.stderr, flush=True)
    for name in settings.unknown:
        log.warning("Unknown setting %s ignored", name)

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.scheduler.start()
        yield
        app.state.scheduler.stop()
        app.state.live_sessions.close_all()
        app.state.runner.shutdown()

    app = FastAPI(title="Web Autopilot", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    templates = Jinja2Templates(directory=str(resources.files("web_autopilot.web") / "templates"))
    app.mount("/static", StaticFiles(directory=str(resources.files("web_autopilot.web") / "static")), name="static")

    def get_db() -> Iterator[sqlite3.Connection]:
        con = db.connect(settings.db_path)
        try:
            yield con
        finally:
            con.close()

    def current(request: Request, con: sqlite3.Connection = Depends(get_db)) -> security.Session:
        session = security.find_session(con, request.cookies.get(COOKIE))
        if session is None:
            raise NotSignedIn
        return session

    def same_origin(request: Request) -> None:
        """Refuse cross-site form posts: Origin (or Referer) must match the host the request was sent to."""
        source = request.headers.get("origin") or request.headers.get("referer")
        if source and urlsplit(source).netloc != request.headers.get("host"):
            raise HTTPException(403, "Cross-site request refused")

    def check_csrf(session: security.Session, offered: str) -> None:
        if not hmac.compare_digest(session.csrf.encode(), offered.encode()):
            raise HTTPException(403, "The form expired. Reload the page and try again.")

    def page(request: Request, template: str, status: int = 200, **context) -> HTMLResponse:
        return templates.TemplateResponse(request, template, {"version": __version__, **context}, status_code=status)

    def set_session_cookie(response: Response, token: str) -> None:
        response.set_cookie(COOKIE, token, max_age=settings.session_hours * 3600, httponly=True,
                            secure=settings.cookie_secure, samesite="strict", path="/")

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        for key, value in HEADERS.items():
            response.headers.setdefault(key, value)
        if not request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(NotSignedIn)
    async def to_login(request: Request, exc: NotSignedIn):
        return RedirectResponse("/login", status_code=303)

    @app.get("/health")
    def health(con: sqlite3.Connection = Depends(get_db)):
        return JSONResponse({"status": "ok", "version": __version__, "schema": db.schema_version(con)})

    @app.get("/setup", response_class=HTMLResponse)
    def setup_form(request: Request, con: sqlite3.Connection = Depends(get_db)):
        if security.user_count(con):
            return RedirectResponse("/login", status_code=303)
        return page(request, "setup.html")

    @app.post("/setup", dependencies=[Depends(same_origin)])
    def setup(request: Request, token: str = Form(""), username: str = Form(""), password: str = Form(""),
              confirm: str = Form(""), con: sqlite3.Connection = Depends(get_db)):
        if security.user_count(con):
            return RedirectResponse("/login", status_code=303)
        ip = request.client.host if request.client else "?"
        if security.locked(con, f"ip:{ip}", "setup") or not security.check_setup_token(settings.data_dir, token):
            with db.transaction(con):
                security.record_failure(con, f"ip:{ip}", "setup")
            return page(request, "setup.html", 400, error="That setup token isn't right.", username=username)
        if password != confirm:
            return page(request, "setup.html", 400, error="The passwords don't match.", username=username)
        try:
            with db.transaction(con):
                if security.user_count(con):
                    return RedirectResponse("/login", status_code=303)
                user_id = security.create_user(con, username, password, is_admin=True)
                cookie, _ = security.create_session(con, user_id, settings.session_hours)
        except ValueError as e:
            return page(request, "setup.html", 400, error=str(e), username=username)
        security.remove_setup_token(settings.data_dir)
        log.info("Admin account %s created", username.strip())
        response = RedirectResponse("/", status_code=303)
        set_session_cookie(response, cookie)
        return response

    @app.get("/login", response_class=HTMLResponse)
    def login_form(request: Request, con: sqlite3.Connection = Depends(get_db)):
        if not security.user_count(con):
            return RedirectResponse("/setup", status_code=303)
        return page(request, "login.html")

    @app.post("/login", dependencies=[Depends(same_origin)])
    def login(request: Request, username: str = Form(""), password: str = Form(""),
              con: sqlite3.Connection = Depends(get_db)):
        ip = request.client.host if request.client else "?"
        with db.transaction(con):
            user_id = security.authenticate(con, username, password, ip)
            cookie = security.create_session(con, user_id, settings.session_hours)[0] if user_id else None
        if cookie is None:
            return page(request, "login.html", 401, error="Wrong username or password, or too many tries. "
                                                          "Wait 15 minutes after several wrong tries.",
                        username=username)
        response = RedirectResponse("/", status_code=303)
        set_session_cookie(response, cookie)
        return response

    @app.post("/logout", dependencies=[Depends(same_origin)])
    def logout(csrf: str = Form(""), session: security.Session = Depends(current),
               con: sqlite3.Connection = Depends(get_db)):
        check_csrf(session, csrf)
        security.end_session(con, session.token_hash)
        response = RedirectResponse("/login", status_code=303)
        response.delete_cookie(COOKIE, path="/", secure=settings.cookie_secure, httponly=True, samesite="strict")
        return response

    @app.get("/password", response_class=HTMLResponse)
    def password_form(request: Request, session: security.Session = Depends(current)):
        return page(request, "password.html", session=session)

    @app.post("/password", dependencies=[Depends(same_origin)])
    def password(request: Request, csrf: str = Form(""), current_password: str = Form(""), new: str = Form(""),
                 confirm: str = Form(""), session: security.Session = Depends(current),
                 con: sqlite3.Connection = Depends(get_db)):
        check_csrf(session, csrf)
        stored = con.execute("SELECT password_hash FROM users WHERE id = ?", (session.user_id,)).fetchone()[0]
        if not security.verify_password(current_password, stored):
            return page(request, "password.html", 400, session=session, error="The current password isn't right.")
        if new != confirm:
            return page(request, "password.html", 400, session=session, error="The new passwords don't match.")
        try:
            with db.transaction(con):
                security.change_password(con, session.user_id, new, session.token_hash)
        except ValueError as e:
            return page(request, "password.html", 400, session=session, error=str(e))
        return page(request, "password.html", session=session, message="Password changed. Other sessions "
                                                                       "were signed out.")

    from .automations_ui import register
    from .outbox_ui import register as register_outbox
    context = Context(settings, templates, get_db, current, same_origin, check_csrf, page)
    register_outbox(app, context)
    register(app, context)
    from .schedule_ui import register as register_schedules
    register_schedules(app, context)
    return app


def static_dir() -> Path:
    return Path(str(resources.files("web_autopilot.web") / "static"))
