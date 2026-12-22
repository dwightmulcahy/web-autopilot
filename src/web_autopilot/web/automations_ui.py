"""Automation pages: list, record, edit, import/export, test runs, approvals, run results, screenshots."""
import asyncio
import json
import re
import sqlite3
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, Form, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, RedirectResponse, Response

from .. import automations, db, scheduler, security
from .. import export as exports
from ..core.egress import canonical_host
from ..engine import schema
from ..notify import outbox
from ..live import Draft, LiveSession, LiveSessions, describe, frame_message
from .app_constants import COOKIE
from .context import Context
from .runs import Runner, recover

ARTIFACT_DIRS = ("shots", "steps")


def register(app: FastAPI, ctx: Context) -> None:
    settings = ctx.settings
    sessions = LiveSessions(limit=1)
    runner = Runner(settings)
    recover(settings)
    app.state.live_sessions, app.state.runner = sessions, runner

    def go(url: str) -> RedirectResponse:
        return RedirectResponse(url, status_code=303)

    def automation_or_404(con: sqlite3.Connection, automation_id: int) -> automations.Version:
        try:
            return automations.latest(con, automation_id)
        except LookupError:
            raise HTTPException(404, "No such automation") from None

    # ---------- list ----------
    @app.get("/")
    def home(request: Request, session=Depends(ctx.current), con=Depends(ctx.get_db)):
        return ctx.page(request, "automations.html", session=session, rows=automations.listing(con),
                        live=sessions.active_for(session.user_id))

    # ---------- record ----------
    @app.get("/automations/new")
    def new_form(request: Request, session=Depends(ctx.current)):
        return ctx.page(request, "new.html", session=session)

    @app.post("/automations/new", dependencies=[Depends(ctx.same_origin)])
    def new(request: Request, csrf: str = Form(""), name: str = Form(""), start_url: str = Form(""),
            domains: str = Form(""), session=Depends(ctx.current)):
        ctx.check_csrf(session, csrf)
        try:
            host = urlsplit(start_url.strip()).hostname
            if not host or urlsplit(start_url.strip()).scheme not in ("http", "https"):
                raise ValueError("The start page must be an http(s) address.")
            allowed = [d.strip() for d in domains.replace(",", " ").split() if d.strip()] or [canonical_host(host)]
            draft = Draft(name.strip() or host, start_url.strip(), allowed)
            draft.automation([{"type": "pause", "seconds": 1}], [])       # validates name, address and domains
            live = sessions.add(LiveSession(settings, draft, session.user_id))
        except (ValueError, RuntimeError) as e:
            return ctx.page(request, "new.html", 400, session=session, error=str(e), name=name, start_url=start_url,
                            domains=domains)
        return go(f"/record/{live.id}")

    def live_or_404(sid: str, session) -> LiveSession:
        live = sessions.get(sid, session.user_id)
        if live is None:
            raise HTTPException(404, "That recording is closed.")
        return live

    @app.get("/record/{sid}")
    def record_page(request: Request, sid: str, session=Depends(ctx.current)):
        live = live_or_404(sid, session)
        return ctx.page(request, "record.html", session=session, live=live, draft=live.draft)

    @app.post("/record/{sid}/save", dependencies=[Depends(ctx.same_origin)])
    def record_save(request: Request, sid: str, csrf: str = Form(""), session=Depends(ctx.current),
                    con=Depends(ctx.get_db)):
        ctx.check_csrf(session, csrf)
        live = live_or_404(sid, session)
        live.flush()                # the field typed in last hasn't been reported yet
        with live._lock:
            try:
                automation = live.recording.build()
            except ValueError as e:
                live.recording.notice(f"Can't save: {e}")
                return go(f"/record/{sid}")
        v = automations.save(con, automation, session.username)
        sessions.discard(sid)
        return go(f"/automations/{v.automation_id}?saved=1")

    @app.post("/record/{sid}/discard", dependencies=[Depends(ctx.same_origin)])
    def record_discard(sid: str, csrf: str = Form(""), session=Depends(ctx.current)):
        ctx.check_csrf(session, csrf)
        live_or_404(sid, session)
        sessions.discard(sid)
        return go("/")

    @app.websocket("/record/{sid}/ws")
    async def record_ws(ws: WebSocket, sid: str):
        origin, host = ws.headers.get("origin"), ws.headers.get("host")
        if not origin or urlsplit(origin).netloc != host:
            await ws.close(code=4403)
            return
        con = db.connect(settings.db_path)
        try:
            session = security.find_session(con, ws.cookies.get(COOKIE))
        finally:
            con.close()
        live = sessions.get(sid, session.user_id) if session else None
        if live is None:
            await ws.close(code=4404)
            return
        await ws.accept()
        me = object()
        live.controller = me      # the newest viewer has control; older ones only watch
        seq, version, state = 0, -1, ""
        try:
            while True:
                frame = live.frame()
                if frame and frame[0] != seq:
                    seq = frame[0]
                    await ws.send_json(frame_message(frame))
                snap = live.snapshot()
                control = live.controller is me
                if snap["version"] != version or snap["state"] != state:
                    version, state = snap["version"], snap["state"]
                    await ws.send_json({"t": "state", "control": control, **snap})
                if snap["state"] == "closed":
                    break
                try:
                    text = await asyncio.wait_for(ws.receive_text(), timeout=0.05)
                except asyncio.TimeoutError:
                    continue
                if len(text) > 4096 or not control:
                    continue
                try:
                    live.send(json.loads(text))
                except ValueError:
                    continue
        except WebSocketDisconnect:
            pass
        finally:
            try:
                await ws.close()
            except (RuntimeError, WebSocketDisconnect):     # already closed by the viewer
                pass

    # ---------- import / export / edit ----------
    @app.get("/automations/import")
    def import_form(request: Request, session=Depends(ctx.current)):
        return ctx.page(request, "import.html", session=session)

    @app.post("/automations/import", dependencies=[Depends(ctx.same_origin)])
    def import_(request: Request, csrf: str = Form(""), definition: str = Form(""), session=Depends(ctx.current),
                con=Depends(ctx.get_db)):
        ctx.check_csrf(session, csrf)
        try:
            automation = schema.parse(definition)
        except ValueError as e:
            return ctx.page(request, "import.html", 400, session=session, error=str(e), definition=definition)
        v = automations.save(con, automation, session.username)
        return go(f"/automations/{v.automation_id}")

    @app.get("/automations/{automation_id}")
    def detail(request: Request, automation_id: int, session=Depends(ctx.current), con=Depends(ctx.get_db)):
        v = automation_or_404(con, automation_id)
        runs = con.execute("SELECT r.*, v.version FROM runs r JOIN automation_versions v ON v.id = r.version_id "
                           "WHERE r.automation_id = ? ORDER BY r.id DESC LIMIT 20", (automation_id,)).fetchall()
        versions = con.execute("SELECT version, created_at, created_by, tested_at FROM automation_versions "
                               "WHERE automation_id = ? ORDER BY version DESC LIMIT 20", (automation_id,)).fetchall()
        steps = [describe(step.model_dump(mode="json", exclude_none=True)) for step in v.automation.steps]
        return ctx.page(request, "automation.html", session=session, v=v, a=v.automation, steps=steps, runs=runs,
                        versions=versions, saved=request.query_params.get("saved"),
                        datasets=automations.datasets(con, automation_id), **schedule_context(con, automation_id),
                        schedule_error=request.query_params.get("schedule_error"))

    def schedule_context(con: sqlite3.Connection, automation_id: int) -> dict:
        row = scheduler.get(con, automation_id)
        current = scheduler.Schedule.model_validate_json(row["definition"]) if row else None
        zone = current.timezone if current and current.timezone else settings.timezone
        return {"schedule": row, "plan": current or scheduler.Schedule(kind="interval", every_minutes=360),
                "plan_text": scheduler.describe(current) if current else "", "zone": zone,
                "upcoming": [t.astimezone(ZoneInfo(zone)).strftime("%a %Y-%m-%d %H:%M")
                             for t in scheduler.upcoming(con, settings, automation_id)],
                "jobs": scheduler.jobs(con, automation_id), "schedulable": scheduler.can_schedule(con, automation_id)}

    def dataset_name(name: str) -> str:
        if not re.fullmatch(r"[a-z_][a-z0-9_]{0,39}", name):
            raise HTTPException(404, "No such dataset")
        return name

    def download(body: str, media: str, filename: str) -> Response:
        return Response(body, media_type=media, headers={"Content-Disposition": f'attachment; filename="{filename}"'})

    @app.get("/automations/{automation_id}/data/{name}.{fmt}")
    def latest_data(automation_id: int, name: str, fmt: str, session=Depends(ctx.current), con=Depends(ctx.get_db)):
        name = dataset_name(name)
        entries = automations.history(con, automation_id, name, limit=1)
        if not entries or fmt not in ("csv", "json"):
            raise HTTPException(404, "No data yet")
        entry = entries[0]
        if fmt == "csv":
            return download(exports.to_csv(entry["rows"]), "text/csv; charset=utf-8", f"{name}.csv")
        return download(exports.to_json(entry), "application/json", f"{name}.json")

    @app.get("/automations/{automation_id}/data/{name}/history.{fmt}")
    def data_history(automation_id: int, name: str, fmt: str, session=Depends(ctx.current), con=Depends(ctx.get_db)):
        name = dataset_name(name)
        entries = automations.history(con, automation_id, name)
        if not entries or fmt not in ("csv", "json"):
            raise HTTPException(404, "No data yet")
        if fmt == "csv":
            return download(exports.history_csv(entries), "text/csv; charset=utf-8", f"{name}-history.csv")
        return download(exports.to_json(entries), "application/json", f"{name}-history.json")

    @app.get("/automations/{automation_id}/export")
    def export(automation_id: int, session=Depends(ctx.current), con=Depends(ctx.get_db)):
        v = automation_or_404(con, automation_id)
        name = "".join(c if c.isalnum() or c in "-_ " else "_" for c in v.automation.name).strip() or "automation"
        return Response(json.dumps(v.automation.model_dump(mode="json"), indent=2) + "\n",
                        media_type="application/json",
                        headers={"Content-Disposition": f'attachment; filename="{name} v{v.version}.json"'})

    @app.get("/automations/{automation_id}/edit")
    def edit_form(request: Request, automation_id: int, session=Depends(ctx.current), con=Depends(ctx.get_db)):
        v = automation_or_404(con, automation_id)
        return ctx.page(request, "edit.html", session=session, v=v,
                        definition=json.dumps(v.automation.model_dump(mode="json"), indent=2))

    @app.post("/automations/{automation_id}/edit", dependencies=[Depends(ctx.same_origin)])
    def edit(request: Request, automation_id: int, csrf: str = Form(""), definition: str = Form(""),
             session=Depends(ctx.current), con=Depends(ctx.get_db)):
        ctx.check_csrf(session, csrf)
        v = automation_or_404(con, automation_id)
        try:
            automation = schema.parse(definition)
            if automation.uuid != v.automation.uuid:
                raise ValueError("uuid: it identifies the automation and can't change")
        except ValueError as e:
            return ctx.page(request, "edit.html", 400, session=session, v=v, definition=definition, error=str(e))
        new = automations.save(con, automation, session.username)
        return go(f"/automations/{automation_id}" + ("?saved=1" if new.id != v.id else ""))

    # ---------- runs ----------
    @app.post("/automations/{automation_id}/run", dependencies=[Depends(ctx.same_origin)])
    async def start_run(request: Request, automation_id: int, session=Depends(ctx.current), con=Depends(ctx.get_db)):
        form = await request.form()
        ctx.check_csrf(session, str(form.get("csrf", "")))
        v = automation_or_404(con, automation_id)
        values: dict[str, str] = {}
        secrets: dict[str, str] = {}
        for var in v.automation.variables:
            raw = str(form.get(f"var_{var.name}", ""))[:2000]
            if raw:
                (secrets if var.kind == "secret" else values)[var.name] = raw
        kind = "manual" if form.get("kind") == "manual" else "test"
        run_id = automations.create_run(con, automation_id, kind, values, session.username, v.id)
        runner.submit(run_id, secrets)
        return go(f"/runs/{run_id}")

    def run_or_404(con: sqlite3.Connection, run_id: int) -> sqlite3.Row:
        row = con.execute("SELECT r.*, a.name, v.version FROM runs r JOIN automations a ON a.id = r.automation_id "
                          "JOIN automation_versions v ON v.id = r.version_id WHERE r.id = ?", (run_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "No such run")
        return row

    STATUSES = ("queued", "running", "awaiting_approval", "blocked", "succeeded", "failed", "interrupted",
                "cancelled")

    @app.get("/runs")
    def runs_page(request: Request, session=Depends(ctx.current), con=Depends(ctx.get_db)):
        q = request.query_params
        status = q.get("status") if q.get("status") in STATUSES else None
        kind = q.get("kind") if q.get("kind") in ("test", "manual", "scheduled") else None
        automation = int(q["automation"]) if q.get("automation", "").isdigit() else None
        before = int(q["before"]) if q.get("before", "").isdigit() else None
        where, args = ["1 = 1"], []
        for clause, value in (("r.status = ?", status), ("r.kind = ?", kind), ("r.automation_id = ?", automation),
                              ("r.id < ?", before)):
            if value is not None:
                where.append(clause)
                args.append(value)
        rows = con.execute(f"SELECT r.*, a.name, v.version FROM runs r JOIN automations a ON a.id = r.automation_id "
                           f"JOIN automation_versions v ON v.id = r.version_id WHERE {' AND '.join(where)} "
                           f"ORDER BY r.id DESC LIMIT 51", args).fetchall()
        names = con.execute("SELECT id, name FROM automations ORDER BY name").fetchall()
        more = rows[49]["id"] if len(rows) > 50 else None
        keep = "&".join(f"{k}={v}" for k, v in (("status", status), ("kind", kind), ("automation", automation)) if v)
        return ctx.page(request, "runs.html", session=session, runs=rows[:50], names=names, chosen_status=status, kind=kind,
                        automation=automation, statuses=STATUSES, more=more, keep=keep,
                        settings_days=settings.run_retention_days)

    @app.get("/runs/{run_id}")
    def run_page(request: Request, run_id: int, session=Depends(ctx.current), con=Depends(ctx.get_db)):
        run = run_or_404(con, run_id)
        steps = con.execute("SELECT * FROM run_steps WHERE run_id = ? ORDER BY idx", (run_id,)).fetchall()
        definition = automations.version(con, run["version_id"]).automation
        labels = {s.id: (s.label or describe(s.model_dump(mode="json", exclude_none=True))) for s in definition.steps}
        outputs = automations.outputs_of(con, run_id)
        for out in outputs:
            out["flat"] = [exports.flatten(r) for r in out["rows"][:50]]
        return ctx.page(request, "run.html", session=session, run=run, steps=steps, labels=labels,
                        live_status=run["status"] in ("queued", "running"), outputs=outputs,
                        messages=outbox.summary(con, run_id))

    @app.post("/runs/{run_id}/approve", dependencies=[Depends(ctx.same_origin)])
    def approve(run_id: int, csrf: str = Form(""), session=Depends(ctx.current), con=Depends(ctx.get_db)):
        ctx.check_csrf(session, csrf)
        run = run_or_404(con, run_id)
        automations.approve_run(con, run_id, session.username)
        return go(f"/automations/{run['automation_id']}?approved=1")

    @app.post("/runs/{run_id}/cancel", dependencies=[Depends(ctx.same_origin)])
    def cancel(run_id: int, csrf: str = Form(""), session=Depends(ctx.current), con=Depends(ctx.get_db)):
        ctx.check_csrf(session, csrf)
        run_or_404(con, run_id)
        runner.cancel(run_id)
        return go(f"/runs/{run_id}")

    @app.get("/artifacts/{path:path}")
    def artifact(path: str, session=Depends(ctx.current)):
        base = settings.data_dir.resolve()
        target = (base / path).resolve()
        if (target.suffix != ".png" or not target.is_file() or not target.is_relative_to(base)
                or Path(path).parts[0] not in ARTIFACT_DIRS):
            raise HTTPException(404, "No such file")
        return FileResponse(target, media_type="image/png", headers={"Cache-Control": "private, no-store"})
