"""FastAPI app: one page plus a small JSON API.

BOUNDARY (tests/test_app.py): the server binds to 127.0.0.1 only (cli.py), but a page on
any website could still send requests to 127.0.0.1 from the owner's browser. So:
- the Host header must be a loopback name (this blocks DNS rebinding);
- an Origin header, when present, must be this very host (this blocks cross-site requests);
- writes must be JSON (an HTML form cannot send JSON without a CORS preflight, which we
  never grant).
Endpoints are plain `def`, so FastAPI runs them in its thread pool and a long CLI pass
does not block the page, nor the cancel request that stops it.

CANCEL (running.py): each pass or voice rewrite registers a CallControl for its session.
One run per session (a second gets 409). POST /api/sessions/{id}/cancel kills that run's CLI
process by its exact PID; the run's request then answers 409 "Cancelled …" and the
cancellation is stored. Nothing running: 409.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .checks import local_findings
from .engine import Engine
from .models import EngineError, Guidance
from .running import Cancelled, RunRegistry
from .hunks import hunks_of
from .service import apply_rewrite, propose_rewrite, restore_revision, run_pass
from .store import Store
from .tells import lint
from .views import diff_html, render_markdown

HERE = Path(__file__).parent
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "[::1]"}


def create_app(*, store: Store, engine: Engine) -> FastAPI:
    app = FastAPI(title="Better Prompts", docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    runs = RunRegistry()

    @app.middleware("http")
    async def same_machine_only(request: Request, call_next):
        host = request.headers.get("host", "")
        hostname = host.rsplit(":", 1)[0] if not host.endswith("]") else host
        if hostname.lower() not in LOOPBACK_HOSTS:
            return JSONResponse({"detail": "Forbidden host"}, status_code=403)
        origin = request.headers.get("origin")
        if origin and origin != f"http://{host}":
            return JSONResponse({"detail": "Forbidden origin"}, status_code=403)
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            ctype = request.headers.get("content-type", "")
            if not ctype.startswith("application/json"):
                return JSONResponse({"detail": "Send JSON"}, status_code=415)
        return await call_next(request)

    # --- helpers ---------------------------------------------------------------------

    def live_revision(rev_id: int) -> dict:
        """A revision of a session that is not deleted (a deleted session's rows stay in the
        database, but nothing serves or changes them until it is restored)."""
        rev = store.get_revision(rev_id)
        if not rev or not store.session_exists(rev["session_id"]):
            raise HTTPException(404, "No such revision")
        return rev

    def live_rewrite(rw_id: int) -> dict:
        rw = store.get_rewrite(rw_id)
        if not rw:
            raise HTTPException(404, "No such rewrite")
        live_revision(rw["revision_id"])
        return rw

    def revision_payload(rev_id: int) -> dict:
        rev = live_revision(rev_id)
        source = store.get_source(rev["source_id"])["text"]
        latest = store.latest_revision(rev["session_id"])
        rev["html"] = render_markdown(rev["draft"])
        rev["local_findings"] = local_findings(source, rev["draft"])
        rev["is_latest"] = latest is not None and latest["id"] == rev["id"]
        # Flag-only and local, so it is computed for every revision shown (ASSUMED: free,
        # changes nothing). The rewrite itself runs only on request.
        rev["tells"] = [t.to_dict() for t in lint(rev["draft"])]
        latest_rw = store.latest_rewrite_for(rev["id"])
        rev["rewrite"] = rewrite_payload(latest_rw) if latest_rw else None
        rev["from_rewrite"] = store.rewrite_that_made(rev["id"]) if rev["kind"] == "rewrite" else None
        return rev

    def rewrite_payload(rw: dict) -> dict:
        """A proposal for the page: hunks with their escaped word diff and gate result."""
        hunks = []
        for h in hunks_of(rw["pieces"]):
            html, _ = diff_html(h["before"], h["after"])
            hunks.append({"id": h["id"], "before": h["before"], "after": h["after"], "diff_html": html,
                          "blocked": h["blocked"], "audit": h.get("audit")})
        out = {k: rw[k] for k in ("id", "revision_id", "mode", "instruction", "tells", "changes", "calls",
                                   "cost_usd", "audit", "audit_error", "applied", "created_at")}
        out["hunks"] = hunks
        return out

    def need_session(session_id: int) -> None:
        if not store.session_exists(session_id):
            raise HTTPException(404, "No such session")

    def run_registered(session_id: int, kind: str, mode: str, fn):
        """Run `fn(control)` as the session's one cancellable run; map its outcomes to HTTP."""
        try:
            control = runs.begin(session_id, kind=kind, mode=mode)
        except ValueError as e:
            raise HTTPException(409, str(e)) from e
        try:
            return fn(control)
        except Cancelled as e:
            raise HTTPException(409, f"Cancelled. {e}") from e
        except LookupError as e:
            raise HTTPException(404, str(e)) from e
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        except EngineError as e:
            raise HTTPException(502, str(e)) from e
        finally:
            runs.end(session_id, control)

    # --- page ------------------------------------------------------------------------

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request, session: int | None = None):
        if session is not None and not store.session_exists(session):
            return RedirectResponse("/")
        if session is None:
            sessions = store.list_sessions()
            session = sessions[0]["id"] if sessions else store.create_session()
        return templates.TemplateResponse(
            request,
            "index.html",
            {"session_id": session, "sessions": store.list_sessions(), "settings": store.get_settings()},
        )

    # --- sessions --------------------------------------------------------------------

    @app.get("/api/sessions")
    def sessions():
        return store.list_sessions()

    @app.post("/api/sessions", status_code=201)
    def new_session():
        return {"id": store.create_session()}

    @app.get("/api/deleted-sessions")
    def deleted_sessions():
        """Deleted sessions that can still be restored (7 days), newest first."""
        return store.list_deleted_sessions()

    @app.patch("/api/sessions/{session_id}")
    def rename(session_id: int, body: dict = Body(...)):
        need_session(session_id)
        if "title" not in body:
            raise HTTPException(400, "Send the new name as `title` ('' clears it).")
        try:
            store.rename_session(session_id, body["title"])
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return next(s for s in store.list_sessions() if s["id"] == session_id)

    @app.delete("/api/sessions/{session_id}")
    def delete(session_id: int, body: dict = Body(...)):
        """Soft delete. The confirm step is enforced here too, not only in the page."""
        need_session(session_id)
        if body.get("confirm") is not True:
            raise HTTPException(400, "Deleting a session needs a confirm step: send {\"confirm\": true}.")
        if runs.get(session_id):
            raise HTTPException(409, "A pass is running in this session; cancel it or wait, then delete.")
        return {"deleted": session_id, "restorable_until": store.delete_session(session_id)}

    @app.post("/api/sessions/{session_id}/restore")
    def restore_session(session_id: int):
        try:
            store.restore_session(session_id)
        except LookupError as e:
            raise HTTPException(404, "No such session") from e
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return {"restored": session_id}

    @app.get("/api/sessions/{session_id}")
    def session_state(session_id: int):
        need_session(session_id)
        src = store.latest_source(session_id)
        latest = store.latest_revision(session_id)
        info = store.get_session(session_id)
        return {
            "id": session_id,
            "title": info["title"],
            "custom_title": info["custom_title"],
            "auto_title": info["auto_title"],
            "source": src["text"] if src else "",
            "revisions": store.list_revisions(session_id),
            "latest_revision_id": latest["id"] if latest else None,
            "guidance": latest["guidance"] if latest else Guidance().to_dict(),
            "total_cost_usd": store.session_cost(session_id),
            "running": (r.to_dict() if (r := runs.get(session_id)) else None),
            "cancellations": store.list_cancellations(session_id),
        }

    @app.post("/api/sessions/{session_id}/cancel")
    def cancel(session_id: int):
        need_session(session_id)
        control = runs.get(session_id)
        if control is None:
            raise HTTPException(409, "Nothing is running in this session.")
        pid = control.cancel()
        return {"cancelled": True, "kind": control.kind, "mode": control.mode, "pid": pid}

    @app.post("/api/sessions/{session_id}/passes", status_code=201)
    def new_pass(session_id: int, body: dict = Body(...)):
        need_session(session_id)
        try:
            answers = {int(k): str(v) for k, v in (body.get("answers") or {}).items()}
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        mode = str(body.get("mode") or "fast")
        rid = run_registered(session_id, "pass", mode, lambda control: run_pass(
            store,
            engine,
            session_id=session_id,
            source=str(body.get("source") or ""),
            guidance=Guidance.from_dict(body.get("guidance")),
            instruction=str(body.get("instruction") or ""),
            mode=mode,
            answers=answers,
            control=control,
        ))
        return revision_payload(rid)

    # --- revisions -------------------------------------------------------------------

    @app.get("/api/revisions/{rev_id}")
    def revision(rev_id: int):
        return revision_payload(rev_id)

    @app.get("/api/revisions/{rev_id}/diff")
    def revision_diff(rev_id: int, against: int | None = None):
        """Source -> this revision; or, with `against`, that revision's draft -> this one."""
        rev = live_revision(rev_id)
        if against is None:
            old, frm = store.get_source(rev["source_id"])["text"], {"kind": "source"}
        else:
            other = store.get_revision(against)
            if not other:
                raise HTTPException(404, "No such revision to compare with")
            if other["session_id"] != rev["session_id"]:
                raise HTTPException(400, "Compare revisions of the same session only.")
            old, frm = other["draft"], {"kind": "revision", "id": other["id"], "number": other["number"]}
        html, stats = diff_html(old, rev["draft"])
        return {"html": html, "stats": stats, "from": frm}

    @app.post("/api/revisions/{rev_id}/restore", status_code=201)
    def restore(rev_id: int):
        live_revision(rev_id)
        try:
            return revision_payload(restore_revision(store, rev_id))
        except LookupError as e:
            raise HTTPException(404, str(e)) from e

    @app.get("/api/revisions/{rev_id}/export")
    def export(rev_id: int):
        rev = live_revision(rev_id)
        name = f"better-prompt-s{rev['session_id']}-r{rev['number']}.md"
        return Response(
            rev["draft"].encode("utf-8"),
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{name}"'},
        )

    # --- the optional voice rewrite ---------------------------------------------------

    @app.post("/api/revisions/{rev_id}/rewrites", status_code=201)
    def new_rewrite(rev_id: int, body: dict = Body(...)):
        rev = live_revision(rev_id)
        mode = str(body.get("mode") or "fast")
        rw_id = run_registered(rev["session_id"], "rewrite", mode, lambda control: propose_rewrite(
            store, engine, revision_id=rev_id, mode=mode, instruction=str(body.get("instruction") or ""),
            control=control,
        ))
        return rewrite_payload(store.get_rewrite(rw_id))

    @app.get("/api/rewrites/{rw_id}")
    def get_rewrite(rw_id: int):
        return rewrite_payload(live_rewrite(rw_id))

    @app.post("/api/rewrites/{rw_id}/apply", status_code=201)
    def apply(rw_id: int, body: dict = Body(...)):
        accepted = body.get("accepted")
        # `type(i) is int`, not isinstance: a bool is an int subclass, and True is no hunk number.
        if not isinstance(accepted, list) or not all(type(i) is int for i in accepted):
            raise HTTPException(400, "`accepted` must be a list of hunk numbers")
        live_rewrite(rw_id)
        try:
            return revision_payload(apply_rewrite(store, rw_id, accepted=accepted))
        except LookupError as e:
            raise HTTPException(404, str(e)) from e
        except ValueError as e:
            raise HTTPException(400, str(e)) from e

    # --- settings --------------------------------------------------------------------

    @app.get("/api/settings")
    def get_settings():
        return store.get_settings()

    @app.put("/api/settings")
    def put_settings(body: dict = Body(...)):
        try:
            return store.update_settings(body)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e

    return app
