from __future__ import annotations

import argparse
import os
import secrets
import sys

import requests
from dotenv import load_dotenv
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

load_dotenv()
console = Console()

GITHUB_API  = "https://api.github.com"
TOKEN       = os.getenv("GITHUB_TOKEN", "")
ORG         = os.getenv("GITHUB_ORG", "")
REPOS_RAW   = os.getenv("MONITORED_REPOS", "")
WH_SECRET   = os.getenv("GITHUB_WEBHOOK_SECRET", "")
WEBHOOK_PATH = "/webhook/github"

HEADERS = {
    "Authorization": f"Bearer {TOKEN}",
    "Accept":        "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
}


# ---------------------------------------------------------------------------
# GitHub API helpers
# ---------------------------------------------------------------------------

def _get(path: str, params: dict | None = None) -> list | dict:
    url  = f"{GITHUB_API}{path}"
    resp = requests.get(url, headers=HEADERS, params=params, timeout=30)
    resp.raise_for_status()
    return resp.json()


def _post(path: str, data: dict) -> dict:
    url  = f"{GITHUB_API}{path}"
    resp = requests.post(url, headers=HEADERS, json=data, timeout=30)
    resp.raise_for_status()
    return resp.json()


def _delete(path: str) -> None:
    url  = f"{GITHUB_API}{path}"
    resp = requests.delete(url, headers=HEADERS, timeout=30)
    resp.raise_for_status()


def _list_org_repos(org: str) -> list[str]:
    """Return all repo full_names in an org (handles pagination)."""
    repos: list[str] = []
    page = 1
    while True:
        data = _get(f"/orgs/{org}/repos", params={"per_page": 100, "page": page, "type": "all"})
        if not isinstance(data, list) or not data:
            break
        repos.extend(r["full_name"] for r in data)
        if len(data) < 100:
            break
        page += 1
    return repos


def _get_repo_hooks(repo: str) -> list[dict]:
    try:
        return _get(f"/repos/{repo}/hooks")  # type: ignore[return-value]
    except requests.HTTPError:
        return []


# ---------------------------------------------------------------------------
# Resolve which repos to act on
# ---------------------------------------------------------------------------

def resolve_repos() -> list[str]:
    if REPOS_RAW.strip():
        return [r.strip() for r in REPOS_RAW.split(",") if r.strip()]
    if ORG:
        console.print(f"[dim]Fetching all repos under org [bold]{ORG}[/bold]...[/dim]")
        return _list_org_repos(ORG)
    console.print("[red]Error: Set MONITORED_REPOS or GITHUB_ORG in .env[/red]")
    sys.exit(1)


# ---------------------------------------------------------------------------
# Webhook CRUD
# ---------------------------------------------------------------------------

def register_webhook(repo: str, webhook_url: str, secret: str) -> dict | None:
    """
    Register a workflow_run webhook on a repo.
    If the same URL already exists, skip.
    Returns the hook data dict or None if skipped.
    """
    existing = _get_repo_hooks(repo)
    for hook in existing:
        if hook.get("config", {}).get("url", "") == webhook_url:
            return None  # already registered

    payload = {
        "name":   "web",
        "active": True,
        "events": ["workflow_run", "ping"],
        "config": {
            "url":          webhook_url,
            "content_type": "json",
            "secret":       secret,
            "insecure_ssl": "0",
        },
    }
    try:
        return _post(f"/repos/{repo}/hooks", payload)
    except requests.HTTPError as exc:
        console.print(f"[red]Failed to register hook on {repo}: {exc}[/red]")
        return None


def remove_webhook(repo: str, webhook_url: str) -> int:
    """Remove all webhooks on a repo that point to webhook_url. Returns count removed."""
    existing = _get_repo_hooks(repo)
    removed  = 0
    for hook in existing:
        if hook.get("config", {}).get("url", "") == webhook_url:
            try:
                _delete(f"/repos/{repo}/hooks/{hook['id']}")
                removed += 1
            except requests.HTTPError:
                pass
    return removed


# ---------------------------------------------------------------------------
# CLI commands
# ---------------------------------------------------------------------------

def cmd_register(webhook_url: str, secret: str) -> None:
    repos = resolve_repos()
    console.print(f"\n[bold]Registering webhooks on [cyan]{len(repos)}[/cyan] repos...[/bold]\n")

    table = Table(title="Webhook Registration Results", show_header=True)
    table.add_column("Repository",  style="cyan",  min_width=30)
    table.add_column("Status",      min_width=14)
    table.add_column("Hook ID",     style="dim")

    registered = 0
    skipped    = 0
    failed     = 0

    for repo in repos:
        result = register_webhook(repo, webhook_url, secret)
        if result is None:
            table.add_row(repo, "[yellow]Already exists[/yellow]", "—")
            skipped += 1
        elif isinstance(result, dict):
            table.add_row(repo, "[green]✅ Registered[/green]", str(result.get("id", "")))
            registered += 1
        else:
            table.add_row(repo, "[red]❌ Failed[/red]", "—")
            failed += 1

    console.print(table)
    console.print(
        f"\n[green]Registered: {registered}[/green]  "
        f"[yellow]Skipped (existing): {skipped}[/yellow]  "
        f"[red]Failed: {failed}[/red]"
    )
    console.print(
        Panel(
            f"[bold]Webhook URL:[/bold] {webhook_url}\n"
            f"[bold]Events:[/bold]    workflow_run, ping\n"
            f"[bold]Secret:[/bold]    {'(set)' if secret else '⚠️  NOT SET — add GITHUB_WEBHOOK_SECRET to .env'}",
            title="📡 Webhook Configuration",
            border_style="blue",
        )
    )


def cmd_list(webhook_url: str) -> None:
    repos = resolve_repos()
    console.print(f"\n[bold]Checking webhooks on [cyan]{len(repos)}[/cyan] repos...[/bold]\n")

    table = Table(title="Existing Webhooks", show_header=True)
    table.add_column("Repository", style="cyan", min_width=30)
    table.add_column("Hook ID",    style="dim")
    table.add_column("Active",     justify="center")
    table.add_column("Events")
    table.add_column("URL", style="dim")

    found = 0
    for repo in repos:
        hooks = _get_repo_hooks(repo)
        for hook in hooks:
            cfg = hook.get("config", {})
            if webhook_url and cfg.get("url", "") != webhook_url:
                continue
            table.add_row(
                repo,
                str(hook.get("id", "")),
                "✅" if hook.get("active") else "❌",
                ", ".join(hook.get("events", [])),
                cfg.get("url", ""),
            )
            found += 1

    console.print(table)
    console.print(f"\nTotal matching hooks: [bold]{found}[/bold]")


def cmd_remove(webhook_url: str) -> None:
    repos = resolve_repos()
    console.print(f"\n[bold]Removing webhooks pointing to [cyan]{webhook_url}[/cyan]...[/bold]\n")

    total = 0
    for repo in repos:
        n = remove_webhook(repo, webhook_url)
        if n:
            console.print(f"  [red]Removed {n} hook(s) from {repo}[/red]")
            total += n

    console.print(f"\nTotal hooks removed: [bold]{total}[/bold]")


def cmd_check() -> None:
    """Check current config without making changes."""
    repos = resolve_repos()

    table = Table.grid(padding=(0, 2))
    table.add_column(style="bold cyan", no_wrap=True)
    table.add_column()

    repos_display = (
        "\n".join(f"  • {r}" for r in repos[:10]) +
        (f"\n  ... and {len(repos)-10} more" if len(repos) > 10 else "")
    )

    table.add_row("GitHub Token:", "✅ Set" if TOKEN else "❌ Not set")
    table.add_row("Org:", ORG or "(not set)")
    table.add_row("Monitored repos:", f"{len(repos)} repos\n{repos_display}")
    table.add_row("Webhook secret:", "✅ Set" if WH_SECRET else "⚠️  Not set (register without secret?)")

    console.print(Panel(table, title="🔍 Current Configuration", border_style="cyan"))


def cmd_generate_secret() -> None:
    """Generate a random webhook secret and print it."""
    secret = secrets.token_hex(32)
    console.print(Panel(
        f"[bold green]Generated webhook secret:[/bold green]\n\n  [cyan]{secret}[/cyan]\n\n"
        "Add this to your .env file:\n"
        f"  GITHUB_WEBHOOK_SECRET={secret}\n\n"
        "And to each GitHub webhook under:\n"
        "  Settings → Webhooks → Edit → Secret",
        title="🔐 New Webhook Secret",
        border_style="green",
    ))


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Manage GitHub webhooks for the DevOps Remediation System",
    )
    parser.add_argument(
        "--url", "-u",
        metavar="HTTPS_URL",
        help="Public HTTPS URL of your webhook server, e.g. https://your-server.example.com",
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--list",     action="store_true", help="List existing webhooks")
    group.add_argument("--remove",   action="store_true", help="Remove webhooks pointing to --url")
    group.add_argument("--check",    action="store_true", help="Show current config (no changes)")
    group.add_argument("--generate-secret", action="store_true",
                       help="Generate a random GITHUB_WEBHOOK_SECRET")
    args = parser.parse_args()

    if not TOKEN and not args.check and not args.generate_secret:
        console.print("[red]Error: GITHUB_TOKEN is not set.[/red]")
        sys.exit(1)

    if args.generate_secret:
        cmd_generate_secret()
    elif args.check:
        cmd_check()
    elif args.list:
        if not args.url:
            parser.error("--list requires --url")
        cmd_list(args.url)
    elif args.remove:
        if not args.url:
            parser.error("--remove requires --url")
        cmd_remove(args.url)
    else:
        if not args.url:
            parser.error("Registering webhooks requires --url")
        secret = WH_SECRET or secrets.token_hex(32)
        if not WH_SECRET:
            console.print(
                "[yellow]⚠️  No GITHUB_WEBHOOK_SECRET set — generating a temporary one.\n"
                "   Add it to .env and re-run to make webhooks permanent.[/yellow]"
            )
        cmd_register(args.url, secret)


if __name__ == "__main__":
    main()