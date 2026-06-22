import argparse
import os
import sys
import uvicorn

from webhook_server import app, HOST, PORT  
from dotenv import load_dotenv
from rich.console import Console
from rich.panel import Panel
from rich.text import Text

from src.devops.crew import Devops

load_dotenv()
console = Console()

# BANNER = r"""
#  ____  ____  ____  ____  __  ____  ____       ____  ____  __  __  ____  ____
# |  _ \| ___||  _ \/ ___||  |/ /_ _|  _ \     |  _ \| ___||  \/  || ___||  _ \
# | |_) |  _| | |_) \___ \| ' / | || | | |  _  | |_) |  _| | |\/| ||  _| | | | |
# |  _ <| |___|  _ < ___) | . \ | || |_| | | | |  _ <| |___| |  | || |___| |_| |
# |_| \_\_____|_| \_\____/|_|\_\___|____/  |_| |_| \_\_____|_|  |_||_____|____/

#   Autonomous CI/CD Remediation  ·  GitHub Webhooks + CrewAI + OpenRouter
# """

BANNER = r"""
  ____        _     _ _     ____                       
 / ___|  __ _| |__ (_) |   |  _ \  __ _ _ __ __ _  ___ 
 \___ \ / _` | '_ \| | |   | | | |/ _` | '__/ _` |/ _ \
  ___) | (_| | | | | | |   | |_| | (_| | | | (_| |  __/
 |____/ \__,_|_| |_|_|_|   |____/ \__,_|_|  \__, |\___|
                                             |___/      

  GitHub Webhooks + CrewAI + OpenRouter
"""

# ---------------------------------------------------------------------------
# Env check
# ---------------------------------------------------------------------------

def _check_env(require_repo_config: bool = True) -> list[str]:
    missing: list[str] = []
    if not os.getenv("OPENROUTER_API_KEY"):
        missing.append("OPENROUTER_API_KEY")
    if not os.getenv("GITHUB_TOKEN"):
        missing.append("GITHUB_TOKEN")
    if require_repo_config:
        has_repos = bool(os.getenv("MONITORED_REPOS", "").strip())
        has_org   = bool(os.getenv("GITHUB_ORG", "").strip())
        if not has_repos and not has_org:
            missing.append("MONITORED_REPOS or GITHUB_ORG  (at least one required)")
    return missing


def _print_env_error(missing: list[str]) -> None:
    console.print(Panel(
        "[red]Missing required configuration:[/red]\n\n" +
        "\n".join(f"  • {v}" for v in missing) +
        "\n\nCopy [bold].env.example[/bold] → [bold].env[/bold] and fill in the values.",
        title="❌  Configuration Error", border_style="red",
    ))


# ---------------------------------------------------------------------------
# Sub-command: serve (webhook server)
# ---------------------------------------------------------------------------

def cmd_serve(args: argparse.Namespace) -> int:
    missing = _check_env()
    if missing:
        _print_env_error(missing)
        return 1

    if args.port:
        os.environ["WEBHOOK_PORT"] = str(args.port)
    if args.host:
        os.environ["WEBHOOK_HOST"] = args.host
    if args.auto_fix:
        os.environ["AUTO_FIX"] = "1"
    if args.create_pr:
        os.environ["AUTO_CREATE_PR"] = "1"
    if args.non_interactive:
        os.environ["NON_INTERACTIVE"] = "1"

    console.print(Text(BANNER, style="bold cyan"))


    console.print(
        Panel(
            f"[bold]Starting webhook server[/bold]\n\n"
            f"  Listen:     [cyan]http://{HOST}:{PORT}[/cyan]\n"
            f"  Endpoint:   [cyan]POST /webhook/github[/cyan]\n"
            f"  Health:     [cyan]GET  /health[/cyan]\n"
            f"  Job status: [cyan]GET  /jobs[/cyan]\n\n"
            f"[dim]To register webhooks on GitHub:[/dim]\n"
            f"  python main.py setup-webhook --url https://your-public-url.com",
            title="🌐 Webhook Server",
            border_style="green",
        )
    )

    uvicorn.run(app, host=HOST, port=PORT, log_level="info")
    return 0


# ---------------------------------------------------------------------------
# Sub-command: poll (polling monitor)
# ---------------------------------------------------------------------------

def cmd_poll(args: argparse.Namespace) -> int:
    missing = _check_env()
    if missing:
        _print_env_error(missing)
        return 1

    if args.interval:
        os.environ["POLL_INTERVAL_SECONDS"] = str(args.interval)
    if args.lookback:
        os.environ["POLL_LOOKBACK_MINUTES"] = str(args.lookback)
    if args.auto_fix:
        os.environ["AUTO_FIX"] = "1"
    if args.create_pr:
        os.environ["AUTO_CREATE_PR"] = "1"
    if args.non_interactive:
        os.environ["NON_INTERACTIVE"] = "1"

    console.print(Text(BANNER, style="bold cyan"))

    import asyncio  # noqa: PLC0415
    from poller import poll_loop  # noqa: PLC0415
    try:
        asyncio.run(poll_loop())
    except KeyboardInterrupt:
        console.print("\n[yellow]Polling monitor stopped.[/yellow]")
    return 0


# ---------------------------------------------------------------------------
# Sub-command: run (manual one-shot)
# ---------------------------------------------------------------------------

def cmd_run(args: argparse.Namespace) -> int:
    missing = _check_env(require_repo_config=False)
    if missing:
        _print_env_error(missing)
        return 1

    if not args.repo:
        console.print("[red]--repo is required for manual mode[/red]")
        return 1
    if not args.run_id:
        console.print("[red]--run-id is required for manual mode[/red]")
        return 1

    if args.model:
        os.environ["OPENROUTER_MODEL"] = args.model
    if args.auto_fix:
        os.environ["NON_INTERACTIVE"] = "1"
    env_create_pr = os.getenv("AUTO_CREATE_PR", "0").strip() in ("1", "true", "yes")
    effective_create_pr = args.create_pr or env_create_pr       
    console.print(Text(BANNER, style="bold cyan"))


    crew = Devops(
        repo=args.repo,
        run_id=args.run_id,
        auto_fix=args.auto_fix,
        create_pr=effective_create_pr,
        non_interactive=args.auto_fix or args.dry_run,
    )

    try:
        result = crew.run_dry() if args.dry_run else crew.run()
        console.rule("[bold green]📋  Final Report[/bold green]")
        console.print(result)

        out_dir = getattr(args, "output_dir", "outputs")
        os.makedirs(out_dir, exist_ok=True)
        report_path = os.path.join(out_dir, "final_report.md")
        open(report_path, "w").write(result)
        console.print(f"\n[dim]Report saved → [cyan]{report_path}[/cyan]")
        return 0
    except KeyboardInterrupt:
        console.print("\n[yellow]Interrupted.[/yellow]")
        return 130
    except Exception as exc:
        console.print_exception()
        return 1


# ---------------------------------------------------------------------------
# Sub-command: setup-webhook
# ---------------------------------------------------------------------------

def cmd_setup_webhook(args: argparse.Namespace) -> int:
    # webhook_setup has its own arg parsing — delegate cleanly
    import webhook_setup  # noqa: PLC0415

    class _FakeArgs:
        url              = args.url
        list             = args.list_hooks
        remove           = args.remove
        check            = args.check
        generate_secret  = args.generate_secret

    fa = _FakeArgs()

    token = os.getenv("GITHUB_TOKEN", "")
    if not token and not fa.check and not fa.generate_secret:
        console.print("[red]GITHUB_TOKEN is not set.[/red]")
        return 1

    if fa.generate_secret:
        webhook_setup.cmd_generate_secret()
    elif fa.check:
        webhook_setup.cmd_check()
    elif fa.list:
        if not fa.url:
            console.print("[red]--url is required with --list[/red]")
            return 1
        webhook_setup.cmd_list(fa.url)
    elif fa.remove:
        if not fa.url:
            console.print("[red]--url is required with --remove[/red]")
            return 1
        webhook_setup.cmd_remove(fa.url)
    else:
        if not fa.url:
            console.print("[red]--url is required to register webhooks[/red]")
            return 1
        from webhook_setup import WH_SECRET  # noqa: PLC0415
        import secrets as _secrets
        secret = WH_SECRET or _secrets.token_hex(32)
        webhook_setup.cmd_register(fa.url, secret)
    return 0


# ---------------------------------------------------------------------------
# Argument parser
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python main.py",
        description="DevOps Remediation System – autonomous GitHub Actions CI/CD fixer",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )

    sub = parser.add_subparsers(dest="command", metavar="<command>")

    # ── serve ────────────────────────────────────────────────────────────
    p_serve = sub.add_parser("serve", help="Start the GitHub webhook server (recommended)")
    p_serve.add_argument("--port",            type=int, metavar="N",      help="TCP port (default: 8000 / $WEBHOOK_PORT)")
    p_serve.add_argument("--host",            metavar="HOST",             help="Bind host (default: 0.0.0.0 / $WEBHOOK_HOST)")
    p_serve.add_argument("--auto-fix",        action="store_true",        help="Auto-approve fixes without prompts")
    p_serve.add_argument("--create-pr",       action="store_true",        help="Automatically create PRs")
    p_serve.add_argument("--non-interactive", action="store_true",        help="Same as --auto-fix (headless/CI mode)")

    # ── poll ─────────────────────────────────────────────────────────────
    p_poll = sub.add_parser("poll", help="Start the polling monitor (fallback when webhooks unavailable)")
    p_poll.add_argument("--interval",         type=int, metavar="SECS",   help="Poll interval in seconds (default: 60)")
    p_poll.add_argument("--lookback",         type=int, metavar="MINS",   help="Lookback window in minutes (default: 10)")
    p_poll.add_argument("--auto-fix",         action="store_true",        help="Auto-approve fixes without prompts")
    p_poll.add_argument("--create-pr",        action="store_true",        help="Automatically create PRs")
    p_poll.add_argument("--non-interactive",  action="store_true",        help="Headless mode")

    # ── run (manual one-shot) ────────────────────────────────────────────
    p_run = sub.add_parser("run", help="Manually remediate a specific workflow run")
    p_run.add_argument("--repo",     "-r",    required=True, metavar="OWNER/REPO", help="GitHub repository")
    p_run.add_argument("--run-id",   "-i",    required=True, type=int,             help="Workflow run ID")
    p_run.add_argument("--auto-fix",          action="store_true",                 help="Auto-approve without prompts")
    p_run.add_argument("--create-pr",         action="store_true",                 help="Create pull request")
    p_run.add_argument("--dry-run",           action="store_true",                 help="Analysis only, no changes")
    p_run.add_argument("--model",   "-m",     metavar="MODEL",                     help="OpenRouter model ID")
    p_run.add_argument("--output-dir", "-o",  default="outputs", metavar="DIR",    help="Output directory (default: outputs/)")

    # ── setup-webhook ────────────────────────────────────────────────────
    p_wh = sub.add_parser("setup-webhook", help="Register/list/remove GitHub webhooks")
    p_wh.add_argument("--url",    "-u",       metavar="HTTPS_URL", help="Your public server URL")
    p_wh.add_argument("--list",               action="store_true", dest="list_hooks", help="List existing webhooks")
    p_wh.add_argument("--remove",             action="store_true",                   help="Remove webhooks pointing to --url")
    p_wh.add_argument("--check",              action="store_true",                   help="Check config, no changes")
    p_wh.add_argument("--generate-secret",    action="store_true",                   help="Generate a random webhook secret")

    return parser


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args   = parser.parse_args(argv)

    if not args.command:
        parser.print_help()
        console.print(
            "\n[yellow]Quick start:[/yellow]\n"
            "  1. Copy .env.example → .env and fill in your keys\n"
            "  2. Register webhooks:  python main.py setup-webhook --url https://your-server\n"
            "  3. Start the server:   python main.py serve\n"
            "  4. Or use the poller:  python main.py poll\n"
        )
        return 0

    dispatch = {
        "serve":         cmd_serve,
        "poll":          cmd_poll,
        "run":           cmd_run,
        "setup-webhook": cmd_setup_webhook,
    }
    return dispatch[args.command](args)


if __name__ == "__main__":
    sys.exit(main())