import json
import sys
import textwrap
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from rich import box
from rich.columns import Columns
from rich.console import Console
from rich.markdown import Markdown
from rich.padding import Padding
from rich.panel import Panel
from rich.prompt import Confirm, Prompt
from rich.rule import Rule
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text

console = Console()


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------

class ApprovalDecision(str, Enum):
    APPROVED  = "approved"
    REJECTED  = "rejected"
    EDIT      = "edit"       # User wants to supply their own YAML
    SKIP      = "skip"       # Non-interactive / CI mode – treat as approved


@dataclass
class DetectedError:
    """A single error or issue detected in the failing workflow."""
    category:    str           # e.g. DEPENDENCY_FAILURE
    severity:    str           # critical / high / medium / low / info
    line:        int | None    # line number in original YAML, if known
    description: str           # human-readable description
    raw_log:     str = ""      # excerpt from the CI log


@dataclass
class ProposedChange:
    """A single proposed fix inside the remediation patch."""
    change_type:   str    # action_upgrade / deprecated_command / permission / etc.
    location:      str    # e.g. "jobs.build.steps[2].uses"
    original:      str    # original value / snippet
    replacement:   str    # new value / snippet
    reason:        str    # plain-English explanation
    line_original: int | None = None
    line_fixed:    int | None = None


@dataclass
class ApprovalRequest:
    """Everything the approval engine needs to present a full change proposal."""
    repo:              str
    workflow_file:     str
    run_id:            str | int
    original_yaml:     str
    fixed_yaml:        str
    unified_diff:      str
    errors:            list[DetectedError]      = field(default_factory=list)
    changes:           list[ProposedChange]     = field(default_factory=list)
    rca_summary:       str                      = ""
    security_findings: list[dict[str, Any]]     = field(default_factory=list)
    confidence_score:  float                    = 0.0
    prerequisites_md:  str                      = ""

    # -----------------------------------------------------------------------
    # Convenience constructors from raw agent JSON
    # -----------------------------------------------------------------------

    @classmethod
    def from_agent_outputs(
        cls,
        repo:              str,
        run_id:            str | int,
        workflow_file:     str,
        original_yaml:     str,
        fix_json:          dict[str, Any],
        rca_json:          dict[str, Any]  | None = None,
        security_json:     dict[str, Any]  | None = None,
        prerequisites_md:  str = "",
    ) -> "ApprovalRequest":
        """Build an ApprovalRequest from raw CrewAI agent output dicts."""
        # ---- errors from RCA ------------------------------------------------
        errors: list[DetectedError] = []
        if rca_json:
            cat = rca_json.get("primary_failure_category", "UNKNOWN")
            errors.append(DetectedError(
                category=cat,
                severity="high",
                line=None,
                description=rca_json.get("root_cause", ""),
                raw_log=rca_json.get("failing_command", ""),
            ))
            for hint in rca_json.get("remediation_hints", []):
                errors.append(DetectedError(
                    category="hint",
                    severity="info",
                    line=None,
                    description=hint,
                ))

        # ---- proposed changes from fix_json ---------------------------------
        changes: list[ProposedChange] = []
        for c in fix_json.get("changes_made", []):
            changes.append(ProposedChange(
                change_type=c.get("change_type", "fix"),
                location=c.get("location", ""),
                original=c.get("original", ""),
                replacement=c.get("fixed", ""),
                reason=c.get("reason", ""),
                line_original=c.get("line_number"),
            ))
        # fallback: parse applied_fixes from ApplyFixesTool output
        for f in fix_json.get("applied_fixes", []):
            changes.append(ProposedChange(
                change_type=f.get("type", "fix"),
                location="workflow",
                original=f.get("from", ""),
                replacement=f.get("to", ""),
                reason=f.get("reason", ""),
            ))

        # ---- security -------------------------------------------------------
        sec_findings: list[dict[str, Any]] = []
        if security_json:
            sec_findings = (
                security_json.get("findings", []) +
                security_json.get("vulnerabilities", [])
            )

        return cls(
            repo=repo,
            workflow_file=workflow_file,
            run_id=run_id,
            original_yaml=original_yaml,
            fixed_yaml=fix_json.get("fixed_yaml", ""),
            unified_diff=fix_json.get("unified_diff", ""),
            errors=errors,
            changes=changes,
            rca_summary=rca_json.get("root_cause", "") if rca_json else "",
            security_findings=sec_findings,
            confidence_score=fix_json.get("fix_confidence_score", 0.9),
            prerequisites_md=prerequisites_md,
        )


# ---------------------------------------------------------------------------
# Severity colours
# ---------------------------------------------------------------------------

SEVERITY_COLOUR: dict[str, str] = {
    "critical": "bold red",
    "high":     "red",
    "medium":   "yellow",
    "low":      "cyan",
    "info":     "dim",
    "hint":     "blue",
}

CATEGORY_ICON: dict[str, str] = {
    "DEPENDENCY_FAILURE":    "📦",
    "MISSING_SECRET":        "🔐",
    "DEPRECATED_SYNTAX":     "⚠️ ",
    "YAML_SYNTAX_ERROR":     "📄",
    "CLOUD_AUTH_FAILURE":    "☁️ ",
    "DOCKER_BUILD_FAILURE":  "🐳",
    "UNIT_TEST_FAILURE":     "🧪",
    "PERMISSION_DENIED":     "🚫",
    "MISSING_RUNTIME":       "⚙️ ",
    "INVALID_ACTION":        "❌",
    "CACHE_FAILURE":         "💾",
    "NETWORK_FAILURE":       "🌐",
    "PROCESS_FAILURE":       "💀",
    "VERSION_INCOMPATIBILITY":"🔄",
    "UNKNOWN":               "❓",
    "hint":                  "💡",
}


# ---------------------------------------------------------------------------
# Renderer helpers
# ---------------------------------------------------------------------------

def _render_error_table(errors: list[DetectedError]) -> Table:
    table = Table(
        title="🔍  Detected Errors & Issues",
        box=box.ROUNDED,
        show_header=True,
        header_style="bold magenta",
        border_style="bright_black",
        expand=True,
    )
    table.add_column("#",         style="dim",          width=4,  no_wrap=True)
    table.add_column("Category",  style="bold",         width=28, no_wrap=True)
    table.add_column("Severity",  justify="center",     width=10, no_wrap=True)
    table.add_column("Line",      justify="right",      width=6,  no_wrap=True)
    table.add_column("Description")

    for i, err in enumerate(errors, 1):
        icon  = CATEGORY_ICON.get(err.category, "▸")
        colour = SEVERITY_COLOUR.get(err.severity, "white")
        table.add_row(
            str(i),
            f"{icon}  {err.category}",
            Text(err.severity.upper(), style=colour),
            str(err.line) if err.line else "–",
            err.description,
        )
    return table


def _render_change_table(changes: list[ProposedChange]) -> Table:
    table = Table(
        title="🛠️   Proposed Changes",
        box=box.ROUNDED,
        show_header=True,
        header_style="bold cyan",
        border_style="bright_black",
        expand=True,
    )
    table.add_column("#",          style="dim",    width=4,  no_wrap=True)
    table.add_column("Type",       style="bold",   width=22, no_wrap=True)
    table.add_column("Location",   width=30,        no_wrap=True)
    table.add_column("Before  →  After")
    table.add_column("Reason")

    for i, chg in enumerate(changes, 1):
        before_after = (
            Text(chg.original[:40], style="red strike") +
            Text("  →  ", style="bold white") +
            Text(chg.replacement[:40], style="green")
        )
        table.add_row(
            str(i),
            chg.change_type,
            chg.location or "—",
            before_after,
            textwrap.shorten(chg.reason, width=60, placeholder="…"),
        )
    return table


def _render_diff(unified_diff: str) -> Syntax:
    """Render a colour-highlighted unified diff."""
    return Syntax(
        unified_diff or "# No diff available",
        "diff",
        theme="monokai",
        line_numbers=True,
        word_wrap=True,
    )


def _render_confidence(score: float) -> Text:
    pct = int(score * 100)
    filled = int(pct / 5)
    bar = "█" * filled + "░" * (20 - filled)
    if pct >= 90:
        colour = "green"
    elif pct >= 70:
        colour = "yellow"
    else:
        colour = "red"
    return Text(f"[{bar}] {pct}%", style=colour)


def _render_security_panel(findings: list[dict[str, Any]]) -> Panel | None:
    if not findings:
        return None
    rows = []
    for f in findings:
        sev = f.get("severity", "info")
        col = SEVERITY_COLOUR.get(sev, "white")
        rows.append(
            f"[{col}]• [{sev.upper()}][/{col}] "
            f"{f.get('message', f.get('description', ''))}"
        )
    return Panel(
        "\n".join(rows),
        title="🔒  Security Findings",
        border_style="red",
        padding=(0, 1),
    )


# ---------------------------------------------------------------------------
# Main approval gate
# ---------------------------------------------------------------------------

class HumanApprovalEngine:
    """
    Presents a comprehensive change proposal to the user and collects their
    decision before any file is written or any PR is created.
    """

    def __init__(self, non_interactive: bool = False) -> None:
        """
        Args:
            non_interactive: If True (CI/batch mode), auto-approve without
                             prompting. Useful for --auto-fix flag in CI.
        """
        self.non_interactive = non_interactive

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------

    def request_approval(self, req: ApprovalRequest) -> tuple[ApprovalDecision, str]:
        """
        Display the full proposal and collect the user's decision.

        Returns:
            (decision, final_yaml) where final_yaml is either the agent's
            fixed YAML or a user-supplied override if they chose EDIT.
        """
        if self.non_interactive:
            console.print(
                Panel(
                    "[yellow]Non-interactive mode – auto-approving changes.[/yellow]",
                    title="ℹ️  Approval Gate",
                    border_style="yellow",
                )
            )
            return ApprovalDecision.SKIP, req.fixed_yaml

        self._print_header(req)
        self._print_errors(req.errors)
        self._print_rca(req.rca_summary)
        self._print_changes(req.changes)
        self._print_diff(req.unified_diff)
        self._print_security(req.security_findings)
        self._print_confidence(req.confidence_score)
        self._print_prerequisites(req.prerequisites_md)
        self._print_decision_prompt()

        return self._collect_decision(req)

    # ------------------------------------------------------------------
    # Rendering sections
    # ------------------------------------------------------------------

    def _print_header(self, req: ApprovalRequest) -> None:
        console.print()
        console.print(Rule("[bold red]⚠️   APPROVAL REQUIRED BEFORE CHANGES ARE APPLIED  ⚠️[/bold red]", style="red"))
        console.print()

        info = Table.grid(padding=(0, 2))
        info.add_column(style="bold cyan", no_wrap=True)
        info.add_column()
        info.add_row("Repository:",    req.repo)
        info.add_row("Workflow File:", req.workflow_file)
        info.add_row("Run ID:",        str(req.run_id))
        info.add_row("Errors Found:",  str(len(req.errors)))
        info.add_row("Changes Ready:", str(len(req.changes)))

        console.print(Panel(info, title="📋  Change Proposal Summary", border_style="cyan", padding=(1, 2)))
        console.print()

    def _print_errors(self, errors: list[DetectedError]) -> None:
        if not errors:
            console.print("[dim]No structured errors extracted.[/dim]")
            return
        console.print(_render_error_table(errors))

        # Show raw log excerpts for critical errors
        critical = [e for e in errors if e.severity in ("critical", "high") and e.raw_log]
        if critical:
            console.print()
            console.print("[bold red]📋  Raw Log Excerpts (failing steps):[/bold red]")
            for err in critical[:3]:
                console.print(
                    Panel(
                        Syntax(err.raw_log, "text", theme="monokai", word_wrap=True),
                        title=f"[red]{err.category}[/red]",
                        border_style="red",
                        padding=(0, 1),
                    )
                )
        console.print()

    def _print_rca(self, rca_summary: str) -> None:
        if not rca_summary:
            return
        console.print(
            Panel(
                Markdown(f"**Root Cause:** {rca_summary}"),
                title="🎯  Root Cause Analysis",
                border_style="yellow",
                padding=(0, 2),
            )
        )
        console.print()

    def _print_changes(self, changes: list[ProposedChange]) -> None:
        if not changes:
            console.print("[yellow]No structured change list available – inspect diff below.[/yellow]")
            return

        console.print(_render_change_table(changes))
        console.print()

        # Detailed explanation per change
        console.print(Rule("[bold]📖  Detailed Change Explanations[/bold]"))
        for i, chg in enumerate(changes, 1):
            console.print()
            console.print(
                Panel(
                    "\n".join([
                        f"[bold]Type:[/bold]        {chg.change_type}",
                        f"[bold]Location:[/bold]    {chg.location or '—'}",
                        f"[red][bold]Before:[/bold][/red]      {chg.original}",
                        f"[green][bold]After:[/bold][/green]       {chg.replacement}",
                        "",
                        f"[bold]Why:[/bold] {chg.reason}",
                    ]),
                    title=f"[cyan]Change #{i} · {chg.change_type}[/cyan]",
                    border_style="bright_black",
                    padding=(0, 1),
                )
            )
        console.print()

    def _print_diff(self, unified_diff: str) -> None:
        console.print(Rule("[bold]📄  Full Unified Diff (proposed patch)[/bold]"))
        console.print()
        if unified_diff:
            console.print(_render_diff(unified_diff))
        else:
            console.print("[dim]Diff not generated.[/dim]")
        console.print()

    def _print_security(self, findings: list[dict[str, Any]]) -> None:
        panel = _render_security_panel(findings)
        if panel:
            console.print(panel)
            console.print()

    def _print_confidence(self, score: float) -> None:
        console.print(
            Padding(
                Columns([
                    Text("🎯  Fix Confidence Score: ", style="bold"),
                    _render_confidence(score),
                ]),
                (0, 0, 1, 0),
            )
        )

    def _print_prerequisites(self, md: str) -> None:
        if not md:
            return
        # Show collapsed; user can request full display
        preview_lines = md.strip().splitlines()[:8]
        preview = "\n".join(preview_lines)
        if len(md.splitlines()) > 8:
            preview += "\n… (truncated – see outputs/05_prerequisites_guide.md)"
        console.print(
            Panel(
                Markdown(preview),
                title="📋  Prerequisites Summary",
                border_style="blue",
                padding=(0, 1),
            )
        )
        console.print()

    def _print_decision_prompt(self) -> None:
        console.print(Rule("[bold green]✅  Your Decision[/bold green]", style="green"))
        console.print()
        console.print("  [bold green][Y]es[/bold green]  – Apply these changes and proceed")
        console.print("  [bold red][N]o[/bold red]   – Reject; do NOT apply any changes")
        console.print("  [bold yellow][E]dit[/bold yellow] – Paste your own corrected YAML (advanced)")
        console.print("  [bold blue][P]review[/bold blue] – Show the full fixed YAML before deciding")
        console.print()

    # ------------------------------------------------------------------
    # Decision collection
    # ------------------------------------------------------------------

    def _collect_decision(self, req: ApprovalRequest) -> tuple[ApprovalDecision, str]:
        while True:
            try:
                choice = Prompt.ask(
                    "[bold]Your choice[/bold]",
                    choices=["y", "n", "e", "p", "yes", "no", "edit", "preview"],
                    default="y",
                    show_choices=False,
                ).strip().lower()
            except (KeyboardInterrupt, EOFError):
                console.print("\n[red]Interrupted – rejecting changes.[/red]")
                return ApprovalDecision.REJECTED, req.original_yaml

            if choice in ("p", "preview"):
                console.print()
                console.print(
                    Panel(
                        Syntax(req.fixed_yaml, "yaml", theme="monokai", line_numbers=True),
                        title="📄  Full Fixed Workflow YAML",
                        border_style="cyan",
                    )
                )
                console.print()
                continue   # Re-prompt

            if choice in ("y", "yes"):
                console.print()
                console.print(
                    Panel(
                        "[bold green]✅  Changes APPROVED – proceeding with remediation.[/bold green]",
                        border_style="green",
                    )
                )
                return ApprovalDecision.APPROVED, req.fixed_yaml

            if choice in ("n", "no"):
                console.print()
                console.print(
                    Panel(
                        "[bold red]❌  Changes REJECTED – no files will be modified.[/bold red]",
                        border_style="red",
                    )
                )
                return ApprovalDecision.REJECTED, req.original_yaml

            if choice in ("e", "edit"):
                return self._collect_edit(req)

    def _collect_edit(self, req: ApprovalRequest) -> tuple[ApprovalDecision, str]:
        console.print()
        console.print(
            Panel(
                "Paste your corrected YAML below.\n"
                "Type [bold]END[/bold] on a blank line when done, or [bold]CANCEL[/bold] to go back.",
                title="✏️   Edit Mode",
                border_style="yellow",
            )
        )
        lines: list[str] = []
        try:
            while True:
                line = input()
                if line.strip() == "END":
                    break
                if line.strip() == "CANCEL":
                    console.print("[yellow]Edit cancelled – returning to decision prompt.[/yellow]")
                    self._print_decision_prompt()
                    return self._collect_decision(req)
                lines.append(line)
        except (KeyboardInterrupt, EOFError):
            console.print("\n[red]Edit interrupted – rejecting changes.[/red]")
            return ApprovalDecision.REJECTED, req.original_yaml

        custom_yaml = "\n".join(lines).strip()
        if not custom_yaml:
            console.print("[red]Empty input – rejecting changes.[/red]")
            return ApprovalDecision.REJECTED, req.original_yaml

        console.print(
            Panel(
                "[green]Custom YAML accepted.[/green]",
                border_style="green",
            )
        )
        return ApprovalDecision.EDIT, custom_yaml


# ---------------------------------------------------------------------------
# Convenience: build ApprovalRequest from raw JSON strings (agent outputs)
# ---------------------------------------------------------------------------

def build_approval_request_from_json(
    repo:             str,
    run_id:           str | int,
    workflow_file:    str,
    original_yaml:    str,
    fix_json_str:     str,
    rca_json_str:     str  = "{}",
    security_json_str:str  = "{}",
    prerequisites_md: str  = "",
) -> ApprovalRequest:
    """
    Parse raw agent JSON strings and build an ApprovalRequest.
    Safely handles malformed JSON from agents.
    """
    def _safe_parse(s: str) -> dict[str, Any]:
        s = s.strip()
        if not s:
            return {}
        # Strip markdown code fences that agents sometimes add
        if s.startswith("```"):
            s = "\n".join(
                l for l in s.splitlines()
                if not l.startswith("```")
            ).strip()
        try:
            return json.loads(s)
        except json.JSONDecodeError:
            return {}

    fix_json      = _safe_parse(fix_json_str)
    rca_json      = _safe_parse(rca_json_str)
    security_json = _safe_parse(security_json_str)

    return ApprovalRequest.from_agent_outputs(
        repo=repo,
        run_id=run_id,
        workflow_file=workflow_file,
        original_yaml=original_yaml,
        fix_json=fix_json,
        rca_json=rca_json,
        security_json=security_json,
        prerequisites_md=prerequisites_md,
    )


# ---------------------------------------------------------------------------
# Public exports
# ---------------------------------------------------------------------------

__all__ = [
    "ApprovalDecision",
    "ApprovalRequest",
    "DetectedError",
    "ProposedChange",
    "HumanApprovalEngine",
    "build_approval_request_from_json",
]