from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from datetime import datetime, timezone, timedelta

import requests
from dotenv import load_dotenv
from rich.console import Console
from rich.logging import RichHandler
from rich.panel import Panel

from src.devops.crew import Devops

load_dotenv()

console = Console()
logging.basicConfig(
    level=logging.INFO,
    format="%(message)s",
    handlers=[RichHandler(console=console, show_path=False, rich_tracebacks=True)],
)
logger = logging.getLogger("poller")


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
TOKEN             = os.getenv("GITHUB_TOKEN", "")
ORG               = os.getenv("GITHUB_ORG", "")
REPOS_RAW         = os.getenv("MONITORED_REPOS", "")
POLL_INTERVAL     = int(os.getenv("POLL_INTERVAL_SECONDS", "60"))
LOOKBACK_MINUTES  = int(os.getenv("POLL_LOOKBACK_MINUTES", "10"))
AUTO_FIX          = os.getenv("AUTO_FIX", "0").strip() in ("1", "true", "yes")
CREATE_PR         = os.getenv("AUTO_CREATE_PR", "0").strip() in ("1", "true", "yes")
NON_INTERACTIVE   = os.getenv("NON_INTERACTIVE", "0").strip() in ("1", "true", "yes")
MAX_CONCURRENT    = int(os.getenv("MAX_CONCURRENT_REMEDIATIONS", "3"))

GITHUB_API = "https://api.github.com"
HEADERS = {
    "Authorization": f"Bearer {TOKEN}",
    "Accept":        "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
}


# ---------------------------------------------------------------------------
# GitHub API helpers
# ---------------------------------------------------------------------------

def _get(path: str, params: dict | None = None) -> dict | list:
    url  = f"{GITHUB_API}{path}"
    resp = requests.get(url, headers=HEADERS, params=params, timeout=30)
    resp.raise_for_status()
    return resp.json()


def _list_org_repos(org: str) -> list[str]:
    repos: list[str] = []
    page = 1
    while True:
        data = _get(f"/orgs/{org}/repos", {"per_page": 100, "page": page, "type": "all"})
        if not isinstance(data, list) or not data:
            break
        repos.extend(r["full_name"] for r in data)
        if len(data) < 100:
            break
        page += 1
    return repos


def resolve_repos() -> list[str]:
    if REPOS_RAW.strip():
        return [r.strip() for r in REPOS_RAW.split(",") if r.strip()]
    if ORG:
        return _list_org_repos(ORG)
    logger.error("Set MONITORED_REPOS or GITHUB_ORG in .env")
    raise SystemExit(1)


def get_failed_runs_since(repo: str, since: datetime) -> list[dict]:
    """
    Return workflow runs that completed with failure/action_required
    after the `since` timestamp.
    """
    since_str = since.strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        data = _get(
            f"/repos/{repo}/actions/runs",
            {
                "status":         "completed",
                "per_page":       30,
                "created":        f">={since_str}",
            },
        )
    except requests.HTTPError as exc:
        if exc.response is not None and exc.response.status_code == 404:
            logger.debug("Repo not found or no Actions: %s", repo)
            return []
        raise

    runs = data.get("workflow_runs", []) if isinstance(data, dict) else []
    return [
        r for r in runs
        if r.get("conclusion") in ("failure", "action_required")
    ]


# ---------------------------------------------------------------------------
# Seen-run tracking
# ---------------------------------------------------------------------------

SEEN_RUNS_FILE = ".poller_seen_runs.json"


def _load_seen() -> set[int]:
    try:
        return set(json.load(open(SEEN_RUNS_FILE)))
    except (FileNotFoundError, json.JSONDecodeError):
        return set()


def _save_seen(seen: set[int]) -> None:
    # Keep only the last 5000 run IDs to prevent unbounded growth
    ids = sorted(seen)[-5000:]
    json.dump(ids, open(SEEN_RUNS_FILE, "w"))


# ---------------------------------------------------------------------------
# Remediation trigger
# ---------------------------------------------------------------------------

semaphore: asyncio.Semaphore | None = None


async def _trigger_remediation(repo: str, run_id: int) -> None:
    """Async wrapper that calls the CrewAI crew in a thread pool."""
    assert semaphore is not None

    async with semaphore:
        console.print(
            Panel(
                f"[yellow]⚡ Failure detected![/yellow]\n"
                f"  Repo:   [bold]{repo}[/bold]\n"
                f"  Run ID: #{run_id}",
                title="🔍 Polling Trigger",
                border_style="yellow",
            )
        )

        try:
            crew = Devops(
                repo=repo,
                run_id=run_id,
                auto_fix=AUTO_FIX or NON_INTERACTIVE,
                create_pr=CREATE_PR,
                non_interactive=NON_INTERACTIVE,
            )
            loop   = asyncio.get_running_loop()
            result = await loop.run_in_executor(None, crew.run)
            logger.info("Remediation complete for %s run #%s", repo, run_id)

        except Exception as exc:
            logger.exception("Remediation failed for %s run #%s: %s", repo, run_id, exc)


# ---------------------------------------------------------------------------
# Main polling loop
# ---------------------------------------------------------------------------

async def poll_loop() -> None:
    global semaphore
    semaphore = asyncio.Semaphore(MAX_CONCURRENT)

    repos = resolve_repos()
    seen  = _load_seen()

    console.print(
        Panel(
            f"Monitoring [bold]{len(repos)}[/bold] repos\n"
            f"Poll interval: [cyan]{POLL_INTERVAL}s[/cyan]  "
            f"Lookback: [cyan]{LOOKBACK_MINUTES}m[/cyan]\n"
            f"Auto-approve: {AUTO_FIX or NON_INTERACTIVE}  "
            f"Auto-PR: {CREATE_PR}",
            title="🔁  Polling Monitor Started",
            border_style="blue",
        )
    )

    tasks: list[asyncio.Task] = []

    while True:
        cutoff = datetime.now(timezone.utc) - timedelta(minutes=LOOKBACK_MINUTES)

        for repo in repos:
            try:
                failed_runs = get_failed_runs_since(repo, cutoff)
            except Exception as exc:
                logger.warning("Error polling %s: %s", repo, exc)
                continue

            for run in failed_runs:
                run_id = run["id"]
                if run_id in seen:
                    continue

                seen.add(run_id)
                task = asyncio.create_task(_trigger_remediation(repo, run_id))
                tasks.append(task)

        # Clean up completed tasks
        tasks = [t for t in tasks if not t.done()]

        _save_seen(seen)

        logger.info(
            "Poll cycle done — watching %d repos | %d active remediations | "
            "seen %d runs total",
            len(repos),
            len(tasks),
            len(seen),
        )

        await asyncio.sleep(POLL_INTERVAL)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    try:
        asyncio.run(poll_loop())
    except KeyboardInterrupt:
        console.print("\n[yellow]Polling monitor stopped.[/yellow]")