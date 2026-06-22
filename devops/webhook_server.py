from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any

import uvicorn
from dotenv import load_dotenv
from fastapi import BackgroundTasks, FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from rich.console import Console
from rich.logging import RichHandler
from rich.panel import Panel
from rich.table import Table

from src.devops.crew import Devops


load_dotenv()

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
console = Console()
logging.basicConfig(
    level=logging.INFO,
    format="%(message)s",
    handlers=[RichHandler(rich_tracebacks=True, console=console, show_path=False)],
)
logger = logging.getLogger("webhook_server")


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

WEBHOOK_SECRET   = os.getenv("GITHUB_WEBHOOK_SECRET", "")
MONITORED_REPOS  = {
    r.strip().lower()
    for r in os.getenv("MONITORED_REPOS", "").split(",")
    if r.strip()
}
MONITORED_ORG    = os.getenv("GITHUB_ORG", "").lower()
AUTO_FIX         = os.getenv("AUTO_FIX", "0").strip() in ("1", "true", "yes")
CREATE_PR        = os.getenv("AUTO_CREATE_PR", "0").strip() in ("1", "true", "yes")
NON_INTERACTIVE  = os.getenv("NON_INTERACTIVE", "0").strip() in ("1", "true", "yes")
MAX_CONCURRENT   = int(os.getenv("MAX_CONCURRENT_REMEDIATIONS", "3"))
PORT             = int(os.getenv("WEBHOOK_PORT", "8000"))
HOST             = os.getenv("WEBHOOK_HOST", "0.0.0.0")


# ---------------------------------------------------------------------------
# Job queue / tracking
# ---------------------------------------------------------------------------

class RemediationJob(BaseModel):
    job_id:       str
    repo:         str
    run_id:       int
    run_name:     str
    branch:       str
    commit_sha:   str
    actor:        str
    conclusion:   str
    triggered_at: str
    status:       str = "queued"        # queued | running | done | failed | rejected
    started_at:   str | None = None
    finished_at:  str | None = None
    error:        str | None = None
    pr_url:       str | None = None


# In-memory store (replace with Redis or DB for production)
job_store: dict[str, RemediationJob] = {}
running_count = 0
semaphore: asyncio.Semaphore | None = None


# ---------------------------------------------------------------------------
# App lifecycle
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    global semaphore
    semaphore = asyncio.Semaphore(MAX_CONCURRENT)

    _print_startup_banner()
    yield
    logger.info("Webhook server shutting down.")


app = FastAPI(
    title="DevOps Remediation Webhook Server",
    description="GitHub webhook receiver for autonomous CI/CD remediation",
    version="1.0.0",
    lifespan=lifespan,
)


# ---------------------------------------------------------------------------
# Startup banner
# ---------------------------------------------------------------------------

def _print_startup_banner() -> None:
    table = Table.grid(padding=(0, 2))
    table.add_column(style="bold cyan", no_wrap=True)
    table.add_column()

    repos_display = (
        ", ".join(sorted(MONITORED_REPOS)) if MONITORED_REPOS else
        (f"ALL repos under org: {MONITORED_ORG}" if MONITORED_ORG else "⚠️  NONE CONFIGURED")
    )

    table.add_row("Host:Port",         f"{HOST}:{PORT}")
    table.add_row("Webhook path:",     "/webhook/github")
    table.add_row("Monitored repos:",  repos_display)
    table.add_row("Auto-approve:",     str(AUTO_FIX or NON_INTERACTIVE))
    table.add_row("Auto-create PR:",   str(CREATE_PR))
    table.add_row("Max concurrent:",   str(MAX_CONCURRENT))
    table.add_row("HMAC validation:",  "✅ Enabled" if WEBHOOK_SECRET else "⚠️  DISABLED (no GITHUB_WEBHOOK_SECRET)")

    console.print(Panel(table, title="🤖  DevOps Remediation Webhook Server", border_style="cyan"))


# ---------------------------------------------------------------------------
# Signature validation
# ---------------------------------------------------------------------------

def _validate_signature(raw_body: bytes, sig_header: str | None) -> bool:
    """Validate GitHub's X-Hub-Signature-256 HMAC-SHA256 header."""
    if not WEBHOOK_SECRET:
        logger.warning("No GITHUB_WEBHOOK_SECRET set — skipping signature validation")
        return True
    if not sig_header or not sig_header.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(
        WEBHOOK_SECRET.encode("utf-8"), raw_body, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected, sig_header)


# ---------------------------------------------------------------------------
# Repo filter
# ---------------------------------------------------------------------------

def _is_monitored(repo_full_name: str) -> bool:
    """
    Returns True if this repo should be monitored.

    Logic (in order):
      1. If MONITORED_REPOS is non-empty → repo must be in the set
      2. Else if GITHUB_ORG is set → any repo under that org is monitored
      3. Else → everything is monitored (open mode)
    """
    name_lower = repo_full_name.lower()
    if MONITORED_REPOS:
        return name_lower in MONITORED_REPOS
    if MONITORED_ORG:
        org = name_lower.split("/")[0]
        return org == MONITORED_ORG
    return True  # No filter configured — watch everything


# ---------------------------------------------------------------------------
# Remediation runner (called in background)
# ---------------------------------------------------------------------------

async def _run_remediation(job: RemediationJob) -> None:
    """Run the CrewAI remediation pipeline in a thread pool (non-blocking)."""
    global running_count

    assert semaphore is not None
    async with semaphore:
        running_count += 1
        job.status     = "running"
        job.started_at = datetime.now(timezone.utc).isoformat()
        job_store[job.job_id] = job

        console.rule(
            f"[bold blue]🚀 Starting remediation · {job.repo} · run #{job.run_id}[/bold blue]"
        )
        logger.info(
            "Job %s | repo=%s run_id=%s branch=%s",
            job.job_id, job.repo, job.run_id, job.branch,
        )

        try:
            crew = Devops(
                repo=job.repo,
                run_id=job.run_id,
                auto_fix=AUTO_FIX or NON_INTERACTIVE,
                create_pr=CREATE_PR,
                non_interactive=NON_INTERACTIVE,
            )

            # Run in thread pool — CrewAI is sync
            loop   = asyncio.get_running_loop()
            result = await loop.run_in_executor(None, crew.run)

            # Try to extract PR URL from output files
            pr_url = _extract_pr_url(job.job_id)

            job.status      = "done"
            job.finished_at = datetime.now(timezone.utc).isoformat()
            job.pr_url      = pr_url

            console.print(
                Panel(
                    f"[green]✅ Remediation complete[/green]\n"
                    f"  Job:  {job.job_id}\n"
                    f"  Repo: {job.repo}  Run: #{job.run_id}\n"
                    f"  PR:   {pr_url or 'Not created'}",
                    border_style="green",
                )
            )

        except Exception as exc:
            job.status      = "failed"
            job.error       = str(exc)
            job.finished_at = datetime.now(timezone.utc).isoformat()
            logger.exception("Remediation job %s failed: %s", job.job_id, exc)

        finally:
            job_store[job.job_id] = job
            running_count -= 1


def _extract_pr_url(job_id: str) -> str | None:
    """Try to read PR URL from the integration output file."""
    try:
        path = "outputs/07_github_integration.json"
        if os.path.exists(path):
            data = json.loads(open(path).read())
            return data.get("pull_request_url")
    except Exception:
        pass
    return None


# ---------------------------------------------------------------------------
# Webhook endpoint
# ---------------------------------------------------------------------------

@app.post("/webhook/github", status_code=202)
async def github_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
) -> JSONResponse:
    """
    Receive GitHub webhook events.

    Events handled:
      workflow_run (action=completed, conclusion=failure|action_required)
      ping         (returns 200 with pong for setup verification)
    """
    raw_body = await request.body()

    # ── 1. Validate HMAC signature ─────────────────────────────────────────
    sig = request.headers.get("X-Hub-Signature-256")
    if not _validate_signature(raw_body, sig):
        logger.warning("Invalid webhook signature from %s", request.client)
        raise HTTPException(status_code=401, detail="Invalid signature")

    # ── 2. Parse event type ────────────────────────────────────────────────
    event_type = request.headers.get("X-GitHub-Event", "unknown")
    delivery   = request.headers.get("X-GitHub-Delivery", "unknown")

    try:
        payload: dict[str, Any] = json.loads(raw_body)
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="Invalid JSON payload")

    logger.info("📩 Received event=%s delivery=%s", event_type, delivery)

    # ── 3. Handle ping (sent when webhook is first registered) ────────────
    if event_type == "ping":
        zen = payload.get("zen", "")
        logger.info("🏓 Ping! zen='%s'", zen)
        return JSONResponse({"pong": True, "zen": zen})

    # ── 4. Only care about workflow_run events ─────────────────────────────
    if event_type != "workflow_run":
        return JSONResponse({"accepted": False, "reason": f"Ignoring event: {event_type}"})

    # ── 5. Only process completed runs ────────────────────────────────────
    action = payload.get("action", "")
    if action != "completed":
        return JSONResponse({"accepted": False, "reason": f"action={action}, not completed"})

    # ── 6. Check conclusion ────────────────────────────────────────────────
    run        = payload.get("workflow_run", {})
    conclusion = run.get("conclusion", "")
    if conclusion not in ("failure", "action_required"):
        return JSONResponse({
            "accepted":  False,
            "reason":    f"conclusion={conclusion}, not a failure",
            "run_id":    run.get("id"),
        })

    # ── 7. Check repo is monitored ─────────────────────────────────────────
    repo_obj  = payload.get("repository", {})
    repo_name = repo_obj.get("full_name", "")
    if not _is_monitored(repo_name):
        logger.info("⏭️  Skipping unmonitored repo: %s", repo_name)
        return JSONResponse({"accepted": False, "reason": f"repo {repo_name} not monitored"})

    # ── 8. Build the job ──────────────────────────────────────────────────
    run_id     = run.get("id")
    job_id     = f"{repo_name.replace('/', '_')}_{run_id}_{int(time.time())}"

    # Deduplicate: if an identical run_id is already running/queued, skip
    for existing in job_store.values():
        if existing.repo == repo_name and existing.run_id == run_id and existing.status in ("queued", "running"):
            logger.info("Duplicate event for run %s — already in queue", run_id)
            return JSONResponse({
                "accepted": False,
                "reason":   "Duplicate — already queued",
                "job_id":   existing.job_id,
            })

    job = RemediationJob(
        job_id       = job_id,
        repo         = repo_name,
        run_id       = run_id,
        run_name     = run.get("name", ""),
        branch       = run.get("head_branch", ""),
        commit_sha   = run.get("head_sha", ""),
        actor        = run.get("triggering_actor", {}).get("login", ""),
        conclusion   = conclusion,
        triggered_at = datetime.now(timezone.utc).isoformat(),
    )
    job_store[job_id] = job

    console.print(
        Panel(
            f"[yellow]⚡ New failure detected![/yellow]\n"
            f"  Repo:   [bold]{repo_name}[/bold]\n"
            f"  Run:    #{run_id}  ({run.get('name', '')})\n"
            f"  Branch: {run.get('head_branch', '')}\n"
            f"  Actor:  {job.actor}\n"
            f"  Job ID: {job_id}",
            title="📩 Webhook Event Received",
            border_style="yellow",
        )
    )

    # ── 9. Enqueue remediation ─────────────────────────────────────────────
    background_tasks.add_task(_run_remediation, job)

    return JSONResponse(
        status_code=202,
        content={
            "accepted":   True,
            "job_id":     job_id,
            "repo":       repo_name,
            "run_id":     run_id,
            "conclusion": conclusion,
            "message":    "Remediation job enqueued",
        },
    )


# ---------------------------------------------------------------------------
# Status / admin endpoints
# ---------------------------------------------------------------------------

@app.get("/status")
async def server_status() -> JSONResponse:
    """Returns server health and job queue statistics."""
    jobs_by_status: dict[str, int] = {}
    for job in job_store.values():
        jobs_by_status[job.status] = jobs_by_status.get(job.status, 0) + 1

    return JSONResponse({
        "healthy":         True,
        "running_jobs":    running_count,
        "total_jobs":      len(job_store),
        "jobs_by_status":  jobs_by_status,
        "monitored_repos": sorted(MONITORED_REPOS) if MONITORED_REPOS else [],
        "monitored_org":   MONITORED_ORG or None,
        "auto_fix":        AUTO_FIX or NON_INTERACTIVE,
        "auto_create_pr":  CREATE_PR,
    })


@app.get("/jobs")
async def list_jobs(limit: int = 50) -> JSONResponse:
    """List recent remediation jobs ordered by triggered_at descending."""
    jobs = sorted(
        job_store.values(),
        key=lambda j: j.triggered_at,
        reverse=True,
    )[:limit]
    return JSONResponse({"jobs": [j.model_dump() for j in jobs]})


@app.get("/jobs/{job_id}")
async def get_job(job_id: str) -> JSONResponse:
    """Get details of a specific remediation job."""
    job = job_store.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=f"Job {job_id!r} not found")
    return JSONResponse(job.model_dump())


@app.delete("/jobs/{job_id}")
async def delete_job(job_id: str) -> JSONResponse:
    """Remove a job record from the store."""
    if job_id not in job_store:
        raise HTTPException(status_code=404, detail=f"Job {job_id!r} not found")
    job_store.pop(job_id)
    return JSONResponse({"deleted": True, "job_id": job_id})


@app.get("/health")
async def health() -> JSONResponse:
    """Liveness probe."""
    return JSONResponse({"ok": True})


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    uvicorn.run(
        "webhook_server:app",
        host=HOST,
        port=PORT,
        reload=False,
        log_level="info",
    )