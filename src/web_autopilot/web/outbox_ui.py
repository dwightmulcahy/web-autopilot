"""The outbox: notification emails waiting for approval, sent, failed or uncertain, and a test email."""
import sqlite3
import threading

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import RedirectResponse

from .. import db
from ..notify import outbox
from ..notify.transport import SmtpTransport
from .context import Context


def register(app: FastAPI, ctx: Context) -> None:
    settings = ctx.settings
    con = db.connect(settings.db_path)
    try:
        outbox.recover(con)
    finally:
        con.close()

    def transport():
        return SmtpTransport(settings) if settings.smtp_configured else None

    def send_later(message_id: int) -> None:
        def work():
            c = db.connect(settings.db_path)
            try:
                outbox.deliver(c, message_id, transport())
            finally:
                c.close()
        threading.Thread(target=work, name=f"send-{message_id}", daemon=True).start()
    app.state.send_later = send_later

    @app.get("/outbox")
    def outbox_page(request: Request, session=Depends(ctx.current), con=Depends(ctx.get_db)):
        return ctx.page(request, "outbox.html", session=session, messages=outbox.listing(con),
                        smtp=settings.smtp_configured, recipients=settings.notify_recipients,
                        admin=settings.admin_email, sent=request.query_params.get("sent"))

    @app.get("/outbox/{message_id}")
    def message_page(request: Request, message_id: int, session=Depends(ctx.current), con=Depends(ctx.get_db)):
        m = message_or_404(con, message_id)
        return ctx.page(request, "message.html", session=session, m=m)

    def message_or_404(con: sqlite3.Connection, message_id: int) -> sqlite3.Row:
        row = con.execute("SELECT o.*, a.name FROM outbox o LEFT JOIN automations a ON a.id = o.automation_id "
                          "WHERE o.id = ?", (message_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "No such message")
        return row

    @app.post("/outbox/{message_id}/{action}", dependencies=[Depends(ctx.same_origin)])
    async def decide(request: Request, message_id: int, action: str, session=Depends(ctx.current),
                     con=Depends(ctx.get_db)):
        form = await request.form()
        ctx.check_csrf(session, str(form.get("csrf", "")))
        if action not in outbox.ACTIONS:
            raise HTTPException(404, "No such action")
        message_or_404(con, message_id)
        if not outbox.decide(con, message_id, action, session.username):
            raise HTTPException(409, "That message can't be changed that way now")
        if action == "send":
            send_later(message_id)
        return RedirectResponse(f"/outbox/{message_id}", status_code=303)

    @app.post("/outbox-test", dependencies=[Depends(ctx.same_origin)])
    async def test_email(request: Request, session=Depends(ctx.current), con=Depends(ctx.get_db)):
        form = await request.form()
        ctx.check_csrf(session, str(form.get("csrf", "")))
        if not settings.admin_email:
            raise HTTPException(409, "Set WA_ADMIN_EMAIL first")
        with db.transaction(con):
            new = outbox._insert(con, f"test:{db.utcnow()}:{session.username}", None, None, None,
                                 settings.admin_email, "Web Autopilot test email",
                                 f"This is a test email sent by {session.username} from Web Autopilot.",
                                 settings.base_url, "queued", "test email")
            db.audit(con, "outbox_test", session.username, settings.admin_email)
        if new:
            send_later(new)
        return RedirectResponse("/outbox?sent=1", status_code=303)
