"""Tasks service — admin task approval and AI execution."""
import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from db import init_db
from routes_account import router as account_router
from routes_agent_chat import router as agent_chat_router
from routes_meet import router as meet_router
from routes_agent_jobs import router as agent_jobs_router
from routes_agent_debug import router as agent_debug_router
from routes_agent_turn import router as agent_turn_router
from routes_agents import router as agents_router
from routes_agent_knowledge import router as agent_knowledge_router
from routes_automation import router as automation_router
from routes_tool_run import router as tool_run_router
from routes_automations import router as automations_router
from routes_creations import router as creations_router
from routes_site_chatbot import router as site_chatbot_router
from routes_creation_csv import router as creation_csv_router
from routes_made_files import router as made_files_router
from routes_approvals import router as approvals_router
from routes_events import router as events_router
from routes_aiuibuilder import router as aiuibuilder_router
from routes_chat_history import router as chat_history_router
from routes_code import router as code_router
from routes_cron import router as cron_router
from routes_db import router as db_router
from routes_execution import router as execution_router
from routes_fusion_page import router as fusion_page_router
from routes_gateway import page_router as gateway_page_router, router as gateway_router
from routes_files import router as files_router
from routes_fusion import router as fusion_api_router
from routes_graph import router as graph_router
from routes_knowledge_graph import router as graph_mine_router
from routes_vercel import router as vercel_router
from routes_preview import router as preview_router
from routes_projects import router as projects_router
from routes_schedules import router as schedules_router
from routes_discord_links import router as discord_links_router
from routes_state import router as state_router
from routes_prefs import router as prefs_router
from routes_connections import router as connections_router
from routes_connections import public_router as connect_public_router
from routes_own_mcp import router as own_mcp_router
from routes_own_mcp import public_router as own_mcp_public_router
from routes_supabase import router as supabase_router
from routes_supabase_oauth import router as supabase_oauth_router
from routes_tasks import router as tasks_router
from routes_templates import router as templates_router
from routes_upload import router as upload_router
from routes_outreach import router as outreach_router
from routes_video import router as video_router
from routes_webhook import router as webhook_router

logging.basicConfig(level=logging.INFO)
# A person's chat text must not be written to the logs: hide the query
# string on the memory-context path (access_log_privacy.py).
import access_log_privacy  # noqa: E402
logging.getLogger("uvicorn.access").addFilter(access_log_privacy.RedactQuery())
# httpx logs every request URL at INFO, and the Telegram Bot API puts the bot
# token IN the path, so at INFO this writes the token into the container log on
# every single call. WARNING keeps failures visible without the credential.
for _leaky in ("httpx", "httpcore"):
    logging.getLogger(_leaky).setLevel(logging.WARNING)
logger = logging.getLogger("tasks")


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    logger.info("DB initialized")
    # Reap orphan tasks: anything in `running` status at startup belongs to
    # a dead worker process (this process can't have started one yet). If we
    # don't reap, the UI shows "Building…" forever for a build whose claude
    # subprocess died silently — exactly the symptom users hit after the OOM
    # cascade on 2026-04-27.
    try:
        from db import session as _sess
        from sqlalchemy import text as _txt
        async with _sess() as s:
            r = await s.execute(_txt(
                "UPDATE tasks.items SET status='failed', completed_at=now(), "
                "result=COALESCE(result,'') || E'\\n\\nBuild orphaned at restart — subprocess died silently. Click Retry or delete this project.' "
                "WHERE status='running' RETURNING id"
            ))
            reaped = list(r.fetchall())
            await s.execute(_txt(
                "UPDATE tasks.executions SET status='failed', finished_at=now(), "
                "error=COALESCE(error,'') || ' [reaped at restart]' "
                "WHERE status IN ('running','pending') AND finished_at IS NULL"
            ))
            await s.commit()
        if reaped:
            logger.warning("Reaped %d orphan running task(s) at startup", len(reaped))
    except Exception as exc:
        logger.error("Orphan reap failed at startup: %s", exc)

    # Heartbeat scheduler — wakes once per minute, fires due schedules.
    # Inside lifespan so it definitely runs (FastAPI's @app.on_event hooks
    # are deprecated and may not execute reliably when `lifespan=` is set).
    # Inline import keeps scheduler optional if croniter isn't installed —
    # uvicorn won't fail to boot.
    try:
        from scheduler import schedule_tick_loop
        asyncio.create_task(schedule_tick_loop())
        logger.info("schedule_tick_loop scheduled")
    except Exception as exc:
        logger.warning("schedule_tick_loop NOT started: %s", exc)

    # Team jobs: the worker that runs a started job's steps. start_background
    # starts nothing when AGENT_JOBS_ENABLED=false; otherwise it first puts
    # back any step the last process died running (a failure there is logged
    # and the loop starts anyway), then starts the loop.
    try:
        from agent_job_worker import start_background as start_job_worker
        if await start_job_worker():
            logger.info("agent job_loop scheduled")
    except Exception as exc:
        logger.warning("agent job_loop NOT started: %s", exc)

    try:
        from routes_knowledge_graph import start_nightly_prebuild
        if start_nightly_prebuild():
            logger.info("graph nightly prebuild scheduled")
    except Exception as exc:
        logger.warning("graph nightly prebuild NOT started: %s", exc)

    # Says out loud whether the free pool still exists. The router already
    # copes with a withdrawn id by skipping it, which is why two of the three
    # in AGENT_FREE_MODELS could be taken down and nothing ever errored: the
    # pool an agent could fall back to simply became empty. Reported, never
    # enforced, and never allowed to hold up a boot.
    async def _report_free_pool() -> None:
        try:
            import free_pool
            r = await free_pool.check()
            if r["ok"] is False:
                logger.warning("free models: %s", r["summary"])
            else:
                logger.info("free models: %s", r["summary"])
        except Exception as exc:                            # noqa: BLE001
            logger.warning("free model check NOT run: %s", exc)

    asyncio.create_task(_report_free_pool())

    try:
        from video_worker import video_worker_loop
        asyncio.create_task(video_worker_loop())
        logger.info("video_worker_loop scheduled")
    except Exception as exc:
        logger.warning("video_worker_loop NOT started: %s", exc)

    try:
        from video_cleanup import video_cleanup_loop
        asyncio.create_task(video_cleanup_loop())
        logger.info("video_cleanup_loop scheduled")
    except Exception as exc:
        logger.warning("video_cleanup_loop NOT started: %s", exc)

    # An email can start an automation (2026-10-29). Wakes once a minute and
    # looks at every enabled email rule. Guarded like the loops above, so a
    # poller that cannot even be imported costs the email trigger and not
    # the whole service booting.
    try:
        from email_poller import email_poll_loop
        asyncio.create_task(email_poll_loop())
        logger.info("email_poll_loop scheduled")
    except Exception as exc:                                # noqa: BLE001
        logger.warning("email_poll_loop NOT started: %s", exc)

    # A card on a Trello list can start an automation (2026-11-03). Same
    # heartbeat and the same guard as the email poller above: one trigger
    # that cannot be imported must not cost the service its boot.
    try:
        from trello_poller import trello_poll_loop
        asyncio.create_task(trello_poll_loop())
        logger.info("trello_poll_loop scheduled")
    except Exception as exc:                                # noqa: BLE001
        logger.warning("trello_poll_loop NOT started: %s", exc)

    # Website chatbots keep visitors' chats 30 days (2026-12-15): once an
    # hour, older chats are deleted. Same guard as the loops above.
    try:
        from site_leads import sweep_loop as sitebot_sweep_loop
        asyncio.create_task(sitebot_sweep_loop())
        logger.info("site chatbot sweep scheduled")
    except Exception as exc:                                # noqa: BLE001
        logger.warning("site chatbot sweep NOT started: %s", exc)

    # Ask each connected account, about once a day, whether its credential
    # still works (2026-11-13). `connection_health` learns from the calls
    # people make, which leaves out every connector nobody used this week:
    # a GitHub token answered 401 for days here while the card said
    # Connected. Same guard as the pollers above.
    try:
        from connection_sweep import sweep_loop
        asyncio.create_task(sweep_loop())
        logger.info("connection sweep scheduled")
    except Exception as exc:                                # noqa: BLE001
        logger.warning("connection sweep NOT started: %s", exc)

    yield


app = FastAPI(title="Tasks Service", version="0.1.0", lifespan=lifespan)
app.include_router(outreach_router)  # bare /outreach — matches bot's TasksClient paths
app.include_router(webhook_router)
app.include_router(aiuibuilder_router)
# Schedules MUST be registered before tasks_router (which has a catch-all
# /api/tasks/{task_id} that would otherwise match /api/tasks/schedules first
# and route it through admin auth — wrong gate for end-user schedule CRUD).
app.include_router(schedules_router)  # /schedules — operator path (X-Cron-Secret)
# Also mount at /api/tasks/schedules so end-users can reach it via the gateway
# (gateway routes /api/tasks/* and injects X-User-Email from validated JWT).
app.include_router(schedules_router, prefix="/api/tasks")
app.include_router(agents_router)  # /agents, operator path
app.include_router(agents_router, prefix="/api/tasks")  # /api/tasks/agents, web path
app.include_router(agent_knowledge_router, prefix="/api/tasks")
app.include_router(automation_router, prefix="/api/tasks")  # /api/tasks/agents/run (automation key), /api/tasks/agents/keys (signed in)
app.include_router(tool_run_router, prefix="/api/tasks")  # /api/tasks/tools/run (automation key with the tools scope): one tool, the person's own connection, from n8n
app.include_router(automations_router, prefix="/api/tasks")  # /api/tasks/automations (signed in), /api/tasks/hooks/<token> (public trigger)
app.include_router(creations_router, prefix="/api/tasks")  # /api/tasks/creations: made in chat, owner only (signed in)
app.include_router(site_chatbot_router, prefix="/api/tasks")  # /api/tasks/sitebots (owner) and /api/tasks/sitebot/* (public: the embed, the webhook)
app.include_router(creation_csv_router, prefix="/api/tasks")
app.include_router(made_files_router, prefix="/api/tasks")  # /api/tasks/made-files: a Word/PDF/Excel made in the main chat, owner only
app.include_router(approvals_router, prefix="/api/tasks")  # /api/tasks/approvals: held questions and standing rules (signed in)
app.include_router(events_router, prefix="/api/tasks")  # /api/tasks/events/hooks: events out (signed in)
app.include_router(agent_turn_router)  # /agents/turn — internal only (X-Internal-Secret)
app.include_router(agent_chat_router)  # /tasks/agents/chat, the panel
app.include_router(meet_router)  # /tasks/agents/voices and /speech, the meeting
app.include_router(agent_jobs_router)  # /tasks/agents/jobs, a team job's plan card
app.include_router(agent_debug_router)  # /tasks/agents/debug, plain tables of decisions and runs
app.include_router(account_router)  # /account — internal only (X-Internal-Secret)
app.include_router(code_router)  # /code, internal only (X-Internal-Secret)
app.include_router(discord_links_router)  # /discord-links — system path (X-Internal-Secret)
app.include_router(gateway_router)  # /gateway, internal only (X-Internal-Secret).
                                    # Deliberately NOT mounted under /tasks: these
                                    # endpoints mint tokens that act as any user.
app.include_router(gateway_page_router)  # /tasks/gateway/link, signed-in user
app.include_router(state_router)  # /state — system KV for bot conversational state
app.include_router(prefs_router)  # /prefs — per-user timezone (internal, OWUI filter)
app.include_router(prefs_router, prefix="/api/tasks")  # public: /api/tasks/prefs/*
app.include_router(connections_router)  # /connections — per-user third-party creds
app.include_router(connections_router, prefix="/api/tasks")  # public: /api/tasks/connections/*
app.include_router(own_mcp_public_router)  # public: /connect/own-mcp/callback, BEFORE /connect/{provider}/callback
app.include_router(connect_public_router)  # public: /connect/<app>/callback
app.include_router(own_mcp_router)  # /own-mcp/tools and /own-mcp/call: mcp-proxy only (X-Internal-Secret)
app.include_router(own_mcp_router, prefix="/api/tasks")  # public: /api/tasks/own-mcp/servers (a person's own MCP servers)

# Per-user tool servers, one sub-app per provider, each serving its own
# openapi.json so mcp-proxy can discover it. Internal only: it is never routed
# from the public edge, and mcp-proxy reaches it over the backend network with
# the end-user's email forwarded.
import mytools  # noqa: E402
app.mount("/mytools", mytools.build_app())
app.include_router(tasks_router)
app.include_router(video_router)  # /api/video-jobs — member-auth screenshot upload
app.include_router(execution_router)
app.include_router(fusion_page_router)
# Internal-only: the Open WebUI Fusion tool cannot reach fusion_engine
# in-process, so it calls this over the docker network.
app.include_router(fusion_api_router)  # /tasks/fusion chat page + SSE
app.include_router(files_router)  # /files - internal, secret-gated (Documents tool)
app.include_router(cron_router)
app.include_router(preview_router)
app.include_router(projects_router)
app.include_router(upload_router)
app.include_router(graph_router)
app.include_router(graph_mine_router)  # /graph/mine — per-user knowledge graph (internal)
app.include_router(graph_mine_router, prefix="/api/tasks")  # public: /api/tasks/graph/mine (gateway injects X-User-Email)
app.include_router(vercel_router)  # /vercel — per-user Vercel connect + deploy (internal)
app.include_router(vercel_router, prefix="/api/tasks")  # public: /api/tasks/vercel/*
app.include_router(supabase_router)
app.include_router(supabase_oauth_router)
app.include_router(db_router)
app.include_router(chat_history_router)
app.include_router(templates_router)


@app.get("/healthz")
def healthz():
    """Liveness probe — no DB roundtrip. Used by deploy_orchestrator.sh."""
    return {"status": "ok"}


@app.on_event("startup")
async def _start_idle_sweep():
    """Spawn the per-slug auto-stop sweep so previews don't hold ports
    after the last user leaves. See app_runner._idle_sweep_loop."""
    import app_runner as _ar
    from routes_projects import is_slug_presence_empty
    asyncio.create_task(_ar._idle_sweep_loop(is_slug_presence_empty))


app.mount("/tasks/static", StaticFiles(directory="static"), name="static")
# Read-only public mount of the bundled template reference apps. The
# /tasks/template-apps path is intercepted by Open WebUI's service worker
# (which claims the /tasks/ scope) and returns a stale 404. The
# /api/template-preview path is NOT under any SW scope (the gallery's
# /api/templates JSON call already proves /api/* bypasses the SW), so we
# expose the same files there for use as live iframe previews.
app.mount("/tasks/template-apps", StaticFiles(directory="template_apps", html=True), name="template-apps")
app.mount("/api/template-preview", StaticFiles(directory="template_apps", html=True), name="template-preview")


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "service": "tasks"}


@app.get("/tasks/graph", include_in_schema=False)
def knowledge_graph_page():
    """Per-user knowledge graph ("Brain") page."""
    return FileResponse("static/graph.html", media_type="text/html")


@app.get("/tasks/agents", include_in_schema=False)
def agents_page():
    """AI Agents. Build an assistant, give it instructions and tools, and use
    it wherever you already chat.

    Pure frontend: it calls Open WebUI's own model API with the user's own
    session, so there is no endpoint of ours behind it."""
    return FileResponse("static/agents.html", media_type="text/html")


@app.get("/tasks/office", include_in_schema=False)
def agent_office_page():
    """Agent Office: every agent, what it has done, and what it is doing now.

    Reads tasks.agent_run, which has recorded every run since migration 041
    and had never been shown anywhere: one person's Ada had 801 runs at 40%
    success against Iris's 26 at 100%, and no surface could tell them apart.

    Pure frontend, like the Agents page: it calls Open WebUI's model API and
    our own two read-only routes with the caller's own session."""
    return FileResponse("static/office.html", media_type="text/html")


@app.get("/tasks/app-builder", include_in_schema=False)
async def app_builder_page() -> FileResponse:
    """Pretty URL for the app-builder SPA. Serves static/projects.html."""
    return FileResponse("static/projects.html", media_type="text/html")


# ---------------------------------------------------------------------------
# Public hosting for published apps. Caddy/gateway route
#   ai-ui.coolestdomain.win/apps/<slug>/<path>  ->  /apps/<slug>/<path>
# and the legacy Caddy wildcard rewrites
#   <slug>.ai-ui.coolestdomain.win/<path>  ->  /__public/<slug>/<path>
# before proxying into this service. We serve files directly from the
# /workspace/ai_ui/apps/<slug>/ directory if (and only if) the slug has a
# row in tasks.published_apps. Strict path validation prevents traversal.
# ---------------------------------------------------------------------------
import os as _os
import re as _re
from urllib.parse import unquote
from fastapi import HTTPException, Request, Response
from sqlalchemy import select as _select

from db import session as _db_session
from models import PublishedApp as _PublishedApp
from edit_capability import mint_capability as _mint_capability
from visual_edit_token import verify_edit_token as _verify_edit_token

_APP_ROOT_FS = "/workspace/ai_ui/apps"
_SLUG_ROUTE_RE = _re.compile(r"^[a-z0-9][a-z0-9-]{1,80}$")

# Bumped when picker.js itself changes — busts the iframe browser cache for
# preview HTML served with ?picker=1. Module-level so tests and routes share it.
PICKER_JS_VERSION = "3"

_MIME_BY_EXT = {
    ".html": "text/html; charset=utf-8",
    ".htm":  "text/html; charset=utf-8",
    ".css":  "text/css; charset=utf-8",
    ".js":   "text/javascript; charset=utf-8",
    ".mjs":  "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg":  "image/svg+xml",
    ".png":  "image/png",
    ".jpg":  "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif":  "image/gif",
    ".webp": "image/webp",
    ".ico":  "image/x-icon",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf":  "font/ttf",
    ".txt":  "text/plain; charset=utf-8",
    ".xml":  "application/xml; charset=utf-8",
}


# AIUI parent host derived from AIUI_PUBLIC_BASE_URL (e.g. "ai-ui.coolestdomain.win").
# Subdomains under this host (e.g. "<slug>.ai-ui.coolestdomain.win") are auto-allowed
# for on-demand TLS provided the slug's app directory exists on disk.
def _aiui_parent_host() -> str:
    raw = _os.environ.get("AIUI_PUBLIC_BASE_URL", "").strip().rstrip("/")
    # strip scheme
    for prefix in ("https://", "http://"):
        if raw.lower().startswith(prefix):
            raw = raw[len(prefix):]
            break
    # drop any path component — only the host part is the parent
    return raw.split("/")[0].lower()


def _parse_custom_host(host: str) -> tuple[str, str] | None:
    """Split a custom-domain host '<slug>.<parent>' into (slug, parent).
    Requires at least 3 labels (e.g. app.example.com). Lowercased + de-dotted."""
    parts = (host or "").lower().strip().rstrip(".").split(".")
    if len(parts) < 3:
        return None
    return parts[0], ".".join(parts[1:])


@app.get("/__caddy/check_ask", include_in_schema=False)
async def caddy_on_demand_ask(domain: str = ""):
    """Caddy on-demand TLS gatekeeper. Returns 200 in two cases:

    1. <slug>.<AIUI_PUBLIC_HOST> where the slug has an app directory on
       disk under apps/. This makes the AIUI managed parent permissive
       (any app a user has built is reachable at its subdomain) while
       still blocking arbitrary domain-name attacks.

    2. <slug>.<custom_domain> where (slug, custom_domain) matches a
       verified row in published_apps. This is the user-provided custom
       domain path (e.g. myapp.example.com) and stays gated.

    Anything else returns 404 to deny TLS cert issuance.
    """
    domain = (domain or "").strip().lower().rstrip(".")
    parsed = _parse_custom_host(domain)
    if not parsed:
        raise HTTPException(status_code=404, detail="not a recognized subdomain")
    slug, parent = parsed

    if not _SLUG_ROUTE_RE.match(slug):
        raise HTTPException(status_code=404, detail="invalid slug")

    # Path 1: AIUI parent host (e.g. "ai-ui.coolestdomain.win"). Allow if
    # the slug has a real app directory on disk.
    aiui_parent = _aiui_parent_host()
    if aiui_parent and parent == aiui_parent:
        app_dir = _os.path.join(_APP_ROOT_FS, slug)
        if _os.path.isdir(app_dir):
            return {"ok": True, "reason": "aiui-subdomain"}
        raise HTTPException(status_code=404, detail="app not found on disk")

    # Path 2: User-provided custom domain. Must be verified in published_apps.
    async with _db_session() as s:
        row = (
            await s.execute(
                _select(_PublishedApp).where(
                    _PublishedApp.slug == slug,
                    _PublishedApp.custom_domain == parent,
                    _PublishedApp.custom_domain_verified_at.isnot(None),
                ).limit(1)
            )
        ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="domain not allowed")
    return {"ok": True, "reason": "verified-custom-domain"}


@app.get("/__public_by_host", include_in_schema=False)
@app.get("/__public_by_host/", include_in_schema=False)
@app.get("/__public_by_host/{file_path:path}", include_in_schema=False)
async def serve_published_app_by_host(
    file_path: str = "",
    request: Request = None,
):
    """Catch-all for custom domains. Caddy rewrites
       <slug>.<parent>/<path>  →  /__public_by_host/<path>
    with the original Host preserved via X-Forwarded-Host."""
    fwd = request.headers.get("x-forwarded-host") if request else None
    raw_host = (fwd or (request.headers.get("host") if request else "") or "").lower()
    host = raw_host.split(":")[0].strip()
    parsed = _parse_custom_host(host)
    if not parsed:
        raise HTTPException(status_code=404, detail="invalid host")
    slug, parent = parsed

    if not _SLUG_ROUTE_RE.match(slug):
        raise HTTPException(status_code=404, detail="invalid slug")

    # Path 1: AIUI managed parent (e.g. "<slug>.ai-ui.coolestdomain.win").
    # Allow if the slug's app dir exists on disk — same model as
    # caddy_on_demand_ask. The published_apps row is no longer required
    # at the access layer; it's now a "draft / published" flag only.
    aiui_parent = _aiui_parent_host()
    if aiui_parent and parent == aiui_parent:
        if _os.path.isdir(_os.path.join(_APP_ROOT_FS, slug)):
            return await serve_published_app(slug=slug, file_path=file_path, request=request)
        raise HTTPException(status_code=404, detail="no app at this domain")

    # Path 2: User-provided custom domain. Must be verified in published_apps.
    async with _db_session() as s:
        row = (
            await s.execute(
                _select(_PublishedApp).where(
                    _PublishedApp.slug == slug,
                    _PublishedApp.custom_domain == parent,
                    _PublishedApp.custom_domain_verified_at.isnot(None),
                ).limit(1)
            )
        ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="no app at this domain")
    return await serve_published_app(slug=row.slug, file_path=file_path, request=request)


async def _supabase_inject_for(slug: str) -> str:
    """Return the <script> snippet to inject for this slug, or '' if no config."""
    from models import ProjectSupabase as _ProjSb
    import crypto_utils as _crypto
    import json
    async with _db_session() as s:
        row = (await s.execute(
            _select(_ProjSb).where(_ProjSb.slug == slug)
        )).scalar_one_or_none()
    if row is None:
        return ""
    try:
        anon = _crypto.decrypt(row.anon_key_encrypted)
    except Exception:
        return ""  # corrupt token / wrong key — fail silently rather than 500
    url_js = json.dumps(row.supabase_url)
    key_js = json.dumps(anon)
    return (
        "<script>"
        f"window.SUPABASE_URL={url_js};"
        f"window.SUPABASE_ANON_KEY={key_js};"
        "</script>"
    )


@app.get("/__preview_config.js", include_in_schema=False)
async def preview_config_js() -> Response:
    """Return JS that sets window.SUPABASE_URL/KEY for the currently-running
    preview app. Caddy routes /tasks/preview-app/aiui-config.js → here BEFORE
    the dev-server proxy (more-specific path wins)."""
    import json
    import app_runner as _ar
    from models import ProjectSupabase as _ProjSb
    import crypto_utils as _crypto

    cur = getattr(_ar, "_current", None)
    if not cur or not cur.get("slug"):
        return Response("// No preview running.\n", media_type="text/javascript")

    slug = cur["slug"]
    async with _db_session() as s:
        row = (await s.execute(
            _select(_ProjSb).where(_ProjSb.slug == slug)
        )).scalar_one_or_none()
    if row is None:
        return Response(
            f"// Slug {slug!r} has no Supabase config.\n",
            media_type="text/javascript",
        )
    try:
        anon = _crypto.decrypt(row.anon_key_encrypted)
    except Exception:
        return Response("// Could not decrypt anon key.\n", media_type="text/javascript")
    body = (
        f"window.SUPABASE_URL={json.dumps(row.supabase_url)};"
        f"window.SUPABASE_ANON_KEY={json.dumps(anon)};"
        f"window.AIUI_SLUG={json.dumps(slug)};\n"
    )
    return Response(
        content=body,
        media_type="text/javascript",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/__public/{slug}", include_in_schema=False)
@app.get("/__public/{slug}/", include_in_schema=False)
@app.get("/__public/{slug}/{file_path:path}", include_in_schema=False)
async def serve_published_app(
    slug: str,
    file_path: str = "",
    request: Request = None,
):
    if not _SLUG_ROUTE_RE.match(slug):
        raise HTTPException(status_code=400, detail="Invalid slug")
    # Decode + normalize path; reject traversal.
    rel = unquote(file_path or "").lstrip("/")
    if not rel:
        rel = "index.html"
    if ".." in rel.split("/") or rel.startswith("/") or "\x00" in rel:
        raise HTTPException(status_code=400, detail="Invalid path")

    # Access gate: <slug>.ai-ui.<domain>/ is the *published* URL. Drafts
    # remain reachable only via /tasks/preview-app/<slug>/. A short-lived
    # 2026-04-30 change relaxed this so any app on disk was reachable, but
    # that broke the Publish/Unpublish UI — toggling no longer affected
    # public access. Restore the gate: no published_apps row → 404 (and
    # no Supabase config leak via aiui-config.js below).
    async with _db_session() as s:
        published_row = (await s.execute(
            _select(_PublishedApp).where(_PublishedApp.slug == slug).limit(1)
        )).scalar_one_or_none()
    if published_row is None:
        raise HTTPException(status_code=404, detail="Not found")

    # Synthesize aiui-config.js for the published path so the same agent code
    # works both in preview and published contexts.
    if rel == "aiui-config.js":
        import json as _json
        from models import ProjectSupabase as _ProjSb2
        import crypto_utils as _crypto2
        async with _db_session() as s:
            row = (await s.execute(
                _select(_ProjSb2).where(_ProjSb2.slug == slug)
            )).scalar_one_or_none()
        if row is None:
            return Response("// No Supabase config.\n", media_type="text/javascript")
        try:
            anon = _crypto2.decrypt(row.anon_key_encrypted)
        except Exception:
            return Response("// Could not decrypt anon key.\n", media_type="text/javascript")
        js_body = (
            f"window.SUPABASE_URL={_json.dumps(row.supabase_url)};"
            f"window.SUPABASE_ANON_KEY={_json.dumps(anon)};"
            f"window.AIUI_SLUG={_json.dumps(slug)};\n"
        )
        return Response(content=js_body, media_type="text/javascript",
                        headers={"Cache-Control": "no-store"})

    base = _os.path.realpath(_os.path.join(_APP_ROOT_FS, slug))
    target = _os.path.realpath(_os.path.join(base, rel))
    # realpath sanity: must stay within base
    if not target.startswith(base + _os.sep) and target != base:
        raise HTTPException(status_code=400, detail="Invalid path")
    if not _os.path.isfile(target):
        # SPA-style fallback: if a path with no extension doesn't exist, fall
        # back to index.html so client-side routers work.
        if "." not in _os.path.basename(rel):
            target = _os.path.join(base, "index.html")
            if not _os.path.isfile(target):
                raise HTTPException(status_code=404, detail="Not found")
        else:
            raise HTTPException(status_code=404, detail="Not found")

    ext = _os.path.splitext(target)[1].lower()
    media = _MIME_BY_EXT.get(ext, "application/octet-stream")

    if ext in (".html", ".htm"):
        with open(target, "rb") as f:
            body = f.read().decode("utf-8", errors="replace")
        snippet = await _supabase_inject_for(slug)
        if snippet:
            lower = body.lower()
            head_idx = lower.find("<head>")
            if head_idx >= 0:
                body = body[: head_idx + 6] + snippet + body[head_idx + 6 :]
            else:
                body = snippet + body
        return Response(content=body, media_type=media,
                        headers={"Cache-Control": "public, max-age=120"})

    return FileResponse(
        target,
        media_type=media,
        headers={"Cache-Control": "public, max-age=120"},
    )


@app.get("/apps/{slug}", include_in_schema=False)
@app.get("/apps/{slug}/", include_in_schema=False)
@app.get("/apps/{slug}/{file_path:path}", include_in_schema=False)
async def serve_published_app_on_apex(
    slug: str,
    file_path: str = "",
    request: Request = None,
):
    return await serve_published_app(slug=slug, file_path=file_path, request=request)


# ---------------------------------------------------------------------------
# Per-slug preview hosting. Caddy proxies /tasks/preview-app/* into this
# service. We support two flavors of preview:
#
#   1. Static apps (the common case — vanilla HTML/CSS/JS + Alpine + Tailwind)
#      have NO spawned server. We just serve files from
#      /workspace/ai_ui/apps/<slug>/<path> directly. Two users on different
#      apps means two independent file-server responses — zero conflict.
#
#   2. Dynamic apps (Node/Python servers) are registered in app_runner with
#      a per-slug port from a 9100-9119 pool. We reverse-proxy GET requests
#      to localhost:<port> from inside this same container.
#
# This replaces the old single-slot model where one running preview would
# kill any other user's preview.
# ---------------------------------------------------------------------------
import app_runner as _app_runner


async def _resolve_edit_task(slug: str, owner: str) -> str | None:
    """Latest task_id for `slug` if `owner` may edit it (editor+), else None.

    Reuses routes_projects._require_role so the deep-link path enforces the same
    authorization as the logged-in web path."""
    from routes_projects import _require_role
    from models import TaskItem
    async with _db_session() as s:
        try:
            await _require_role(s, slug, owner, "editor")
        except HTTPException:
            return None
        row = (
            await s.execute(
                _select(TaskItem.id)
                .where(TaskItem.built_app_slug == slug)
                .order_by(TaskItem.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
    return str(row) if row else None


def _render_preview_edit_mode(task_id: str, cap: str) -> str:
    """Serve preview.html with a JSON-encoded, XSS-safe edit-context seed so the
    editor opens scoped to one task without a web login."""
    import json as _json
    path = _os.path.join(_os.path.dirname(__file__), "static", "preview.html")
    with open(path, "r", encoding="utf-8") as f:
        html = f.read()
    payload = _json.dumps({"task_id": task_id, "cap": cap})
    # Defense-in-depth: neutralize </script> / tag-breakout in the JSON literal.
    payload = (payload.replace("<", "\\u003c")
                      .replace(">", "\\u003e")
                      .replace("&", "\\u0026"))
    seed = "<script>window.__EDIT_CTX__ = " + payload + ";</script>"
    idx = html.lower().find("</head>")
    return seed + html if idx == -1 else html[:idx] + seed + html[idx:]


def _edit_error_page(message: str, status: int = 403) -> Response:
    """Friendly HTML page instead of raw JSON when an edit link can't be opened.
    `message` is a fixed, developer-controlled string (never user input)."""
    html = (
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        "<title>Visual Editor</title></head>"
        "<body style='font:16px system-ui,-apple-system,sans-serif;background:#0b0b0c;"
        "color:#eee;display:flex;min-height:100vh;align-items:center;"
        "justify-content:center;text-align:center;margin:0'>"
        "<div style='max-width:440px;padding:24px'>"
        "<div style='font-size:44px'>🎨</div>"
        f"<h2 style='margin:12px 0;font-weight:600'>{message}</h2>"
        "<p style='color:#9aa'>Open <b>🎨 Visual Editor</b> again from Discord or "
        "Slack to get a fresh link.</p></div></body></html>"
    )
    return Response(content=html, status_code=status, media_type="text/html",
                    headers={"Cache-Control": "no-store"})


@app.get("/tasks/edit/{slug}", include_in_schema=False)
async def tasks_edit(slug: str, token: str = ""):
    """Token-authenticated deep link into the visual editor (no web login).

    Verifies the signed edit token, resolves the owner's task, mints a
    single-task capability, and serves preview.html in edit mode. Never depends
    on current_admin (the gateway forwards this with X-User-Admin: false)."""
    if not _SLUG_ROUTE_RE.match(slug):
        return _edit_error_page("That editor link looks malformed.", 400)
    owner = _verify_edit_token(token, slug)
    if not owner:
        return _edit_error_page("This editor link has expired.", 403)
    task_id = await _resolve_edit_task(slug, owner)
    if not task_id:
        return _edit_error_page("We couldn't find that app for your account.", 403)
    cap = _mint_capability(owner, slug, task_id)
    html = _render_preview_edit_mode(task_id, cap)
    return Response(content=html, media_type="text/html",
                    headers={"Cache-Control": "no-store"})


@app.get("/tasks/preview-app/{slug}", include_in_schema=False)
@app.get("/tasks/preview-app/{slug}/", include_in_schema=False)
@app.get("/tasks/preview-app/{slug}/{file_path:path}", include_in_schema=False)
async def serve_preview_app(
    slug: str,
    file_path: str = "",
    request: Request = None,
):
    if not _SLUG_ROUTE_RE.match(slug):
        raise HTTPException(status_code=400, detail="Invalid slug")

    rel = unquote(file_path or "").lstrip("/")
    if not rel:
        rel = "index.html"
    if ".." in rel.split("/") or rel.startswith("/") or "\x00" in rel:
        raise HTTPException(status_code=400, detail="Invalid path")

    # Dynamic preview: reverse-proxy to the slug's spawned port.
    info = _app_runner._running.get(slug)
    if info is not None and info.get("port") and info.get("kind") != "static":
        import httpx as _httpx
        port = info["port"]
        upstream = f"http://localhost:{port}/{rel}"
        try:
            async with _httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.get(
                    upstream,
                    params=request.query_params if request else None,
                )
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Preview server unreachable: {exc}")
        # Strip hop-by-hop headers
        skip = {"transfer-encoding", "content-encoding", "connection", "content-length"}
        out_headers = {k: v for k, v in resp.headers.items() if k.lower() not in skip}
        return Response(content=resp.content, status_code=resp.status_code,
                        headers=out_headers, media_type=resp.headers.get("content-type"))

    # Static preview: serve the file from disk (mirrors serve_published_app).
    base = _os.path.realpath(_os.path.join(_APP_ROOT_FS, slug))
    target = _os.path.realpath(_os.path.join(base, rel))
    if not target.startswith(base + _os.sep) and target != base:
        raise HTTPException(status_code=400, detail="Invalid path")
    if not _os.path.isfile(target):
        # SPA-style fallback: dirless paths fall back to index.html.
        if "." not in _os.path.basename(rel):
            target = _os.path.join(base, "index.html")
        # Single-HTML uploads: a project may ship one .html that isn't named
        # index.html (e.g. user dropped 'aiui-design.html'). When the request
        # resolves to a missing index.html, fall back to the first top-level
        # .html file so the preview iframe just works without us writing a
        # duplicate alias file to disk.
        if _os.path.basename(target) == "index.html" and not _os.path.isfile(target):
            try:
                top_html = sorted(
                    f for f in _os.listdir(base)
                    if f.lower().endswith(".html")
                    and _os.path.isfile(_os.path.join(base, f))
                )
            except OSError:
                top_html = []
            if top_html:
                target = _os.path.join(base, top_html[0])
        if not _os.path.isfile(target):
            raise HTTPException(status_code=404, detail="Not found")

    ext = _os.path.splitext(target)[1].lower()
    media = _MIME_BY_EXT.get(ext, "application/octet-stream")

    # Picker injection: when serving HTML from the preview, splice
    # <script src="/tasks/static/picker.js?v=N"></script> before </head>.
    # The script is inert by default — it only listens for activate/deactivate
    # messages from the parent — so the cost is one tiny extra fetch per
    # preview load. Always-on injection means clicking the parent's "Select"
    # toggle does NOT need to reload the iframe, which preserves any in-app
    # state the user is testing (form values, route, scroll position, etc.).
    # Any failure (binary file, missing </head>, decode error) falls through
    # to the standard FileResponse path — the picker is never load-bearing.
    if ext in (".html", ".htm"):
        try:
            with open(target, "rb") as f:
                raw = f.read()
            text = raw.decode("utf-8")
            head_close_idx = text.lower().find("</head>")
            if head_close_idx >= 0:
                tag = (
                    f'<script src="/tasks/static/picker.js?v={PICKER_JS_VERSION}"></script>'
                )
                rewritten = text[:head_close_idx] + tag + text[head_close_idx:]
                return Response(
                    content=rewritten,
                    media_type=media,
                    headers={"Cache-Control": "no-store"},
                )
            else:
                logger.warning(
                    "picker injection skipped: no </head> in %s/%s",
                    slug,
                    rel,
                )
        except Exception as exc:
            logger.warning(
                "picker injection failed for %s/%s: %s", slug, rel, exc
            )

    return FileResponse(
        target,
        media_type=media,
        headers={"Cache-Control": "no-store"},
    )
