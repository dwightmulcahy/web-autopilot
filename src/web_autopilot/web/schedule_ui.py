"""Schedule form, resume after a block, cancelling queued or running scheduled runs; starts the scheduler."""
from urllib.parse import quote

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import ValidationError

from .. import automations, retention, scheduler
from .context import Context


def register(app: FastAPI, ctx: Context) -> None:
    runner = app.state.runner

    def start_run(run_id: int):
        return runner.submit(run_id, {}).done
    app.state.scheduler = scheduler.Scheduler(ctx.settings, start_run, runner.cancel, busy=runner.busy,
                                              maintenance=lambda con: retention.cleanup(ctx.settings, con))

    def back(automation_id: int, error: str | None = None) -> RedirectResponse:
        query = f"?schedule_error={quote(error)}" if error else ""
        return RedirectResponse(f"/automations/{automation_id}{query}#schedule", status_code=303)

    @app.post("/automations/{automation_id}/schedule", dependencies=[Depends(ctx.same_origin)])
    async def save_schedule(request: Request, automation_id: int, session=Depends(ctx.current),
                            con=Depends(ctx.get_db)):
        form = await request.form()
        ctx.check_csrf(session, str(form.get("csrf", "")))
        try:
            automations.latest(con, automation_id)
        except LookupError:
            raise HTTPException(404, "No such automation") from None

        def number(name: str, default: int) -> int:
            raw = str(form.get(name, "")).strip()
            return int(raw) if raw.isdigit() else default
        data = {"kind": str(form.get("kind", "interval")), "every_minutes": number("every_minutes", 60),
                "times": [t.strip() for t in str(form.get("times", "")).split(",") if t.strip()],
                "start": str(form.get("start", "08:00")), "end": str(form.get("end", "20:00")),
                "days": [str(d) for d in form.getlist("days")],
                "timezone": str(form.get("timezone", "")).strip() or None,
                "jitter_minutes": number("jitter_minutes", 0), "grace_minutes": number("grace_minutes", 30),
                "catch_up": form.get("catch_up") == "on"}
        try:
            plan = scheduler.Schedule.model_validate(data)
            scheduler.save(con, automation_id, plan, form.get("enabled") == "on", session.username)
        except ValidationError as e:
            return back(automation_id, "; ".join(f"{'.'.join(map(str, x['loc'])) or 'schedule'}: "
                                                 f"{x['msg'].removeprefix('Value error, ')}" for x in e.errors()[:5]))
        except scheduler.ScheduleError as e:
            return back(automation_id, str(e))
        return back(automation_id)

    @app.post("/automations/{automation_id}/schedule/resume", dependencies=[Depends(ctx.same_origin)])
    async def resume(request: Request, automation_id: int, session=Depends(ctx.current), con=Depends(ctx.get_db)):
        form = await request.form()
        ctx.check_csrf(session, str(form.get("csrf", "")))
        scheduler.resume(con, automation_id, session.username)
        return back(automation_id)

    @app.post("/jobs/{job_id}/cancel", dependencies=[Depends(ctx.same_origin)])
    async def cancel(request: Request, job_id: int, session=Depends(ctx.current), con=Depends(ctx.get_db)):
        form = await request.form()
        ctx.check_csrf(session, str(form.get("csrf", "")))
        row = scheduler.cancel_job(con, job_id, session.username)
        if row is None:
            raise HTTPException(404, "No such job")
        if row["status"] == "leased" and row["run_id"]:
            runner.cancel(row["run_id"])
        return back(row["automation_id"])
