#!/usr/bin/env python3
"""
DevOps Remediation System — Main Entry Point
=============================================
Three operating modes:

  MODE 1: Webhook server (recommended)
    GitHub pushes `workflow_run` events to this server the instant a run
    fails. Zero polling delay. Requires a public HTTPS URL.

    python main.py serve
    python main.py serve --port 8000
    python main.py setup-webhook --url https://your-server.example.com

  MODE 2: Polling monitor (fallback)
    Continuously polls GitHub for new failed runs. Useful when GitHub cannot
    reach your server (GitHub Enterprise, VPN, local dev).

    python main.py poll
    python main.py poll --interval 30

  MODE 3: One-shot manual (original mode, now optional)
    Analyse a single known run by repo + run-id. Useful for testing or
    re-running remediation on a specific failure.

    python main.py run --repo owner/repo --run-id 12345678
    python main.py run --repo owner/repo --run-id 12345678 --create-pr
    python main.py run --repo owner/repo --run-id 12345678 --dry-run

Webhook setup helpers:
    python main.py setup-webhook --url https://your-server.example.com
    python main.py setup-webhook --url https://your-server.example.com --list
    python main.py setup-webhook --url https://your-server.example.com --remove
    python main.py setup-webhook --check
    python main.py setup-webhook --generate-secret
"""


"""
Webhook Server
==============
FastAPI server that:
  1. Receives GitHub webhook `workflow_run` events
  2. Validates the HMAC-SHA256 signature
  3. Filters for failed/action_required workflow runs
  4. Checks the repo is in the monitored list
  5. Enqueues a remediation job and runs it (async, non-blocking)
  6. Returns 200 immediately so GitHub doesn't retry

Start with:
  python webhook_server.py
  # or
  uvicorn devops_remediation.webhook_server:app --host 0.0.0.0 --port 8000
"""

"""
Polling Monitor (Fallback)
==========================
Continuously polls GitHub Actions workflow runs for all configured repos
and triggers remediation whenever a new failure is detected.

Use this when webhooks are not reachable (e.g. GitHub Enterprise without
external connectivity, local dev testing, firewalled networks).

Configure via .env:
  POLL_INTERVAL_SECONDS   – how often to poll each repo (default: 60)
  POLL_LOOKBACK_MINUTES   – how far back to look for new failures (default: 10)
  MONITORED_REPOS         – comma-separated owner/repo list
  GITHUB_ORG              – alternative to MONITORED_REPOS; monitors all org repos

Usage:
  python poller.py
  # or run forever in background:
  nohup python poller.py > poller.log 2>&1 &
"""

"""
Webhook Setup
=============
CLI helper that auto-registers GitHub `workflow_run` webhooks on every
configured repository (or every repo in the configured org).

Usage:
  python webhook_setup.py --url https://your-server.example.com
  python webhook_setup.py --url https://your-server.example.com --list
  python webhook_setup.py --url https://your-server.example.com --remove
  python webhook_setup.py --check   # verify existing webhooks, no changes

Requirements:
  GITHUB_TOKEN     – PAT with admin:repo_hook + admin:org_hook scopes
  MONITORED_REPOS  – comma-separated owner/repo list  (takes priority)
  GITHUB_ORG       – org name  (used when MONITORED_REPOS is empty)
  GITHUB_WEBHOOK_SECRET – shared HMAC secret (generated if not set)
"""


