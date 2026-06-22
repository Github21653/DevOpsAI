import json
import os

from crewai.tools import BaseTool
from pydantic import BaseModel, Field

from src.devops.approval import (
    ApprovalDecision,
    HumanApprovalEngine,
    build_approval_request_from_json,
)

class ApprovalGateInput(BaseModel):
    repo: str
    run_id: str
    workflow_file: str
    original_yaml: str
    fixed_yaml: str
    unified_diff: str
    rca_json: str = Field(
        default="{}",
        description= "Root Cause Analysis JSON string from log_analysis_agent",    
    )
    fix_explanation_json: str = Field(
        default = "{}",
        description= "Fix explanation JSON string from fix_generator_agent (changes_made list)",
    )
    security_json: str = Field(
        default="{}",
        description="Security findings JSON string from validation_agent",
    )
    prerequisites_md: str = Field(
        default="{}",
        description="Markdown prerequisite guide from prerequisite_guide_agent",
    )

class ApprovalGateTool(BaseTool):
    name: str = "request_human_approval"
    description: str = {
        "Present the proposed workflow fix to the human operator for approval",
        "BEFORE making any changes to the repository. Shows detected errors",
        "explains every proposal changes, displays the unified diff, and waits",
        "for explicit approval, MUST be called before any file write or PR creation",   
    }
    args_schema: type[BaseModel] = ApprovalGateInput

    def _run(self, repo:str, run_id:str, workflow_file:str, original_yaml:str, fixed_yaml:str,
            unified_diff:str = "", rca_json:str = "{}", fix_explanation_json:str = "{}", security_json:str = "{}", 
            prerequisites_md:str = "{}") -> str:
        non_interactive = (
            os.getenv("NON_INTERACTIVE", "0").strip() in ("1", "true", "yes") or
            not _is_interactive_terminal()
        )
        try:
            fix_dict = json.loads(fix_explanation_json) if fix_explanation_json else {}
        except json.JSONDecodeError:
            fix_dict = {}
        if "fixed_yaml" not in fix_dict:
            fix_dict["fixed_yaml"] = fixed_yaml
        if "unified_diff" not in fix_dict:
            fix_dict["unified_diff"] = unified_diff

        request = build_approval_request_from_json(
            repo=repo,
            run_id=run_id,
            workflow_file=workflow_file,
            original_yaml=original_yaml,
            fix_json_str = json.dumps(fix_dict),
            rca_json_str = rca_json,
            security_json_str = security_json,
            prerequisites_md = prerequisites_md
        )
        request.fixed_yaml = fixed_yaml
        if unified_diff:
            request.unified_diff = unified_diff
        engine = HumanApprovalEngine(non_interactive=non_interactive)
        decision, approved_yaml = engine.request_approval(request)
        messages = {
            ApprovalDecision.APPROVED: "✅ Human approved the changes. Proceeding with remediation.",
            ApprovalDecision.REJECTED: "❌ Human REJECTED the changes. Halting all file writes and PR creation.",
            ApprovalDecision.EDIT:     "✏️  Human provided a custom YAML. Using that instead of the generated fix.",
            ApprovalDecision.SKIP:     "⏭️  Non-interactive mode. Changes auto-approved.",
        }

        result = {
            "decision":      decision.value,
            "approved_yaml": approved_yaml,
            "message":       messages.get(decision, "Unknown decision"),
            "proceed":       decision in (ApprovalDecision.APPROVED, ApprovalDecision.EDIT, ApprovalDecision.SKIP),
        }
        os.makedirs("outputs", exist_ok=True)
        with open("outputs/.approval_result.json", "w", encoding="utf-8") as _f:
            json.dump(result, _f, indent=2)
        return json.dumps(result, indent=2)


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------

def _is_interactive_terminal() -> bool:
    """Return True only when stdout is an interactive TTY (not piped/CI)."""
    import sys
    return sys.stdout.isatty() and sys.stdin.isatty()


__all__ = ["ApprovalGateTool", "ApprovalGateInput"]