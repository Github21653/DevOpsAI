import json
import re
from typing import Any

import yaml
from crewai.tools import BaseTool
from pydantic import BaseModel, Field

class ValidateWorkflowSchemaInput(BaseModel):
    yaml_content: str = Field(..., description="GitHub Actions workflow YAML content")


class ValidateExpressionsInput(BaseModel):
    yaml_content: str = Field(..., description="GitHub Actions workflow YAML content")


class CheckPermissionsInput(BaseModel):
    yaml_content: str = Field(..., description="GitHub Actions workflow YAML content")


class ValidateRunnerInput(BaseModel):
    yaml_content: str = Field(..., description="GitHub Actions workflow YAML content")


class ValidateMatrixInput(BaseModel):
    yaml_content: str = Field(..., description="GitHub Actions workflow YAML content")


class FetchWorkflowFileInput(BaseModel):
    repo: str = Field(..., description="GitHub repository in 'owner/repo' format")
    workflow_file: str = Field(..., description="Path to workflow file, e.g. .github/workflows/ci.yml")
    ref: str = Field(default="HEAD", description="Git ref (branch/SHA)")


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

VALID_RUNNERS: set[str] = {
    # GitHub-hosted Ubuntu
    "ubuntu-latest", "ubuntu-24.04", "ubuntu-22.04", "ubuntu-20.04",
    # GitHub-hosted Windows
    "windows-latest", "windows-2022", "windows-2019",
    # GitHub-hosted macOS
    "macos-latest", "macos-14", "macos-13", "macos-12",
    # Large runners (GitHub Teams/Enterprise)
    "ubuntu-latest-4-cores", "ubuntu-latest-8-cores", "ubuntu-latest-16-cores",
    "windows-latest-8-cores", "macos-latest-xlarge",
}

GITHUB_CONTEXTS: set[str] = {
    "github", "env", "job", "jobs", "steps", "runner", "secrets",
    "strategy", "matrix", "needs", "inputs", "vars", "toJSON",
    "fromJSON", "contains", "startsWith", "endsWith", "format",
    "join", "toJson", "fromJson", "hashFiles", "success", "always",
    "cancelled", "failure",
}

# NOTE: PyYAML (YAML 1.1) parses bare 'on' as Python True.
# We check both 'on' (string) and True (bool) to handle both parsers.
REQUIRED_WORKFLOW_KEYS: set[str] = {"on", "jobs"}
VALID_TRIGGER_EVENTS: set[str] = {
    "push", "pull_request", "pull_request_target", "schedule",
    "workflow_dispatch", "workflow_call", "workflow_run",
    "release", "issue_comment", "issues", "create", "delete",
    "deployment", "deployment_status", "fork", "gollum", "label",
    "milestone", "page_build", "project", "project_card",
    "project_column", "public", "registry_package", "status",
    "watch", "check_run", "check_suite", "discussion",
    "discussion_comment", "merge_group",
}

VALID_PERMISSIONS: set[str] = {
    "actions", "checks", "contents", "deployments", "discussions",
    "id-token", "issues", "packages", "pages", "pull-requests",
    "repository-projects", "security-events", "statuses",
}

VALID_PERMISSION_VALUES: set[str] = {"read", "write", "none"}


# ---------------------------------------------------------------------------
# Tool 1: Validate Workflow Schema
# ---------------------------------------------------------------------------

class ValidateWorkflowSchemaTool(BaseTool):
    """Validates GitHub Actions workflow YAML against the schema spec."""

    name: str = "validate_workflow_schema"
    description: str = (
        "Validate a GitHub Actions workflow YAML file against the GitHub Actions "
        "schema specification. Checks required fields, job structure, step structure, "
        "trigger events, and common configuration issues."
    )
    args_schema: type[BaseModel] = ValidateWorkflowSchemaInput

    def _run(self, yaml_content: str) -> str:  # type: ignore[override]
        errors: list[dict[str, Any]] = []
        warnings: list[dict[str, Any]] = []

        try:
            workflow = yaml.safe_load(yaml_content)
        except yaml.YAMLError as exc:
            return json.dumps({
                "is_valid": False,
                "errors": [{"message": f"YAML parse error: {exc}", "severity": "error"}],
                "warnings": [],
            }, indent=2)

        if not isinstance(workflow, dict):
            return json.dumps({
                "is_valid": False,
                "errors": [{"message": "Workflow must be a YAML mapping", "severity": "error"}],
                "warnings": [],
            }, indent=2)

        # Check required top-level keys.
        # PyYAML (YAML 1.1) parses bare 'on' as Python True boolean.
        has_on = "on" in workflow or True in workflow
        if not has_on:
            errors.append({"field": "on", "message": "Required top-level key 'on' is missing", "severity": "error"})
        if "jobs" not in workflow:
            errors.append({"field": "jobs", "message": "Required top-level key 'jobs' is missing", "severity": "error"})

        # Validate trigger events
        on_triggers = workflow.get("on") or workflow.get(True) or {}
        if isinstance(on_triggers, dict):
            for event in on_triggers:
                if event not in VALID_TRIGGER_EVENTS:
                    errors.append({
                        "field": f"on.{event}",
                        "message": f"Unknown trigger event: '{event}'",
                        "severity": "error",
                    })
        elif isinstance(on_triggers, list):
            for event in on_triggers:
                if event not in VALID_TRIGGER_EVENTS:
                    errors.append({
                        "field": f"on[{event}]",
                        "message": f"Unknown trigger event: '{event}'",
                        "severity": "error",
                    })
        elif isinstance(on_triggers, str):
            if on_triggers not in VALID_TRIGGER_EVENTS:
                errors.append({
                    "field": "on",
                    "message": f"Unknown trigger event: '{on_triggers}'",
                    "severity": "error",
                })

        # Validate jobs
        jobs = workflow.get("jobs", {})
        if not isinstance(jobs, dict):
            errors.append({"field": "jobs", "message": "jobs must be a mapping", "severity": "error"})
        else:
            for job_id, job in jobs.items():
                if not isinstance(job, dict):
                    errors.append({
                        "field": f"jobs.{job_id}",
                        "message": f"Job '{job_id}' must be a mapping",
                        "severity": "error",
                    })
                    continue

                # Check runs-on
                if "runs-on" not in job and "uses" not in job:
                    errors.append({
                        "field": f"jobs.{job_id}.runs-on",
                        "message": f"Job '{job_id}' missing required 'runs-on' field",
                        "severity": "error",
                    })

                # Check steps
                steps = job.get("steps", [])
                if not isinstance(steps, list):
                    errors.append({
                        "field": f"jobs.{job_id}.steps",
                        "message": f"Steps in job '{job_id}' must be a list",
                        "severity": "error",
                    })
                else:
                    for i, step in enumerate(steps):
                        if not isinstance(step, dict):
                            errors.append({
                                "field": f"jobs.{job_id}.steps[{i}]",
                                "message": f"Step {i} in job '{job_id}' must be a mapping",
                                "severity": "error",
                            })
                            continue
                        # Step must have either 'uses' or 'run'
                        if "uses" not in step and "run" not in step:
                            errors.append({
                                "field": f"jobs.{job_id}.steps[{i}]",
                                "message": f"Step {i} in job '{job_id}' must have 'uses' or 'run'",
                                "severity": "error",
                            })

                # Check needs references are valid
                needs = job.get("needs", [])
                if isinstance(needs, str):
                    needs = [needs]
                for needed_job in needs:
                    if needed_job not in jobs:
                        errors.append({
                            "field": f"jobs.{job_id}.needs",
                            "message": f"Job '{job_id}' needs '{needed_job}' which doesn't exist",
                            "severity": "error",
                        })

                # Timeout recommendation
                if "timeout-minutes" not in job:
                    warnings.append({
                        "field": f"jobs.{job_id}.timeout-minutes",
                        "message": f"Job '{job_id}' has no timeout-minutes set. Default is 360 minutes.",
                        "severity": "warning",
                        "recommendation": "Add timeout-minutes: 30 to prevent runaway jobs",
                    })

        return json.dumps({
            "is_valid": len(errors) == 0,
            "errors": errors,
            "warnings": warnings,
            "error_count": len(errors),
            "warning_count": len(warnings),
            "jobs_validated": list(jobs.keys()) if isinstance(jobs, dict) else [],
        }, indent=2)


# ---------------------------------------------------------------------------
# Tool 2: Validate Expressions
# ---------------------------------------------------------------------------

class ValidateExpressionsTool(BaseTool):
    """Validates GitHub Actions expression syntax in workflow YAML."""

    name: str = "validate_expressions"
    description: str = (
        "Validate all GitHub Actions expression syntax (${{ }}) in a workflow YAML. "
        "Checks context references, function calls, and expression structure."
    )
    args_schema: type[BaseModel] = ValidateExpressionsInput

    def _run(self, yaml_content: str) -> str:  # type: ignore[override]
        findings: list[dict[str, Any]] = []
        lines = yaml_content.split("\n")

        expr_pattern = re.compile(r"\$\{\{(.+?)\}\}")

        for line_num, line in enumerate(lines, start=1):
            for m in expr_pattern.finditer(line):
                expr = m.group(1).strip()
                issues = self._validate_expression(expr)
                if issues:
                    for issue in issues:
                        findings.append({
                            "line": line_num,
                            "expression": f"${{{{ {expr} }}}}",
                            "issue": issue,
                            "severity": "warning",
                        })

        return json.dumps({
            "total_expressions_found": len(expr_pattern.findall(yaml_content)),
            "expressions_with_issues": len(findings),
            "findings": findings,
            "is_valid": len([f for f in findings if f["severity"] == "error"]) == 0,
        }, indent=2)

    def _validate_expression(self, expr: str) -> list[str]:
        issues: list[str] = []

        # Check for context references
        parts = expr.split(".")
        if parts:
            context = parts[0].split("(")[0].strip()
            if (
                context not in GITHUB_CONTEXTS
                and not context.startswith("'")
                and not context[0].isdigit()
                and context not in ("true", "false", "null")
            ):
                # Could be a valid function call or variable
                if not re.match(r"^[a-zA-Z_]\w*\(", context):
                    issues.append(f"Unknown context or function: '{context}'")

        # Unbalanced quotes
        single_count = expr.count("'")
        if single_count % 2 != 0:
            issues.append("Unbalanced single quotes in expression")

        # Unbalanced parentheses
        if expr.count("(") != expr.count(")"):
            issues.append("Unbalanced parentheses in expression")

        return issues


# ---------------------------------------------------------------------------
# Tool 3: Check Permissions
# ---------------------------------------------------------------------------

class CheckPermissionsTool(BaseTool):
    """Checks GitHub Actions workflow permissions for security and correctness."""

    name: str = "check_workflow_permissions"
    description: str = (
        "Analyze GitHub Actions workflow permissions configuration. "
        "Identifies missing required permissions, overly broad permissions, "
        "and security concerns with token handling."
    )
    args_schema: type[BaseModel] = CheckPermissionsInput

    def _run(self, yaml_content: str) -> str:  # type: ignore[override]
        findings: list[dict[str, Any]] = []
        recommendations: list[str] = []

        try:
            workflow = yaml.safe_load(yaml_content)
        except yaml.YAMLError as exc:
            return json.dumps({"error": str(exc)}, indent=2)

        # Check top-level permissions
        top_perms = workflow.get("permissions", None)
        if top_perms is None:
            findings.append({
                "scope": "workflow",
                "severity": "warning",
                "message": "No top-level permissions defined. Default: read-all for public, write-all for private repos.",
                "recommendation": "Add 'permissions: read-all' at top level and grant specific write permissions per-job.",
            })
        elif top_perms == "write-all":
            findings.append({
                "scope": "workflow",
                "severity": "high",
                "message": "Top-level permissions set to 'write-all'. This is overly permissive.",
                "recommendation": "Use minimal permissions. Grant only what each job needs.",
            })
        elif isinstance(top_perms, dict):
            for perm, value in top_perms.items():
                if perm not in VALID_PERMISSIONS:
                    findings.append({
                        "scope": "workflow.permissions",
                        "severity": "error",
                        "message": f"Unknown permission: '{perm}'",
                        "recommendation": f"Valid permissions: {', '.join(sorted(VALID_PERMISSIONS))}",
                    })
                if value not in VALID_PERMISSION_VALUES:
                    findings.append({
                        "scope": f"workflow.permissions.{perm}",
                        "severity": "error",
                        "message": f"Invalid permission value '{value}' for '{perm}'",
                        "recommendation": "Use 'read', 'write', or 'none'",
                    })

        # Check job-level permissions
        jobs = workflow.get("jobs", {})
        for job_id, job in (jobs.items() if isinstance(jobs, dict) else []):
            job_perms = job.get("permissions", None)

            # Check if job uses id-token for OIDC
            steps = job.get("steps", [])
            uses_oidc = any(
                "id-token" in str(step.get("with", {})) or
                "configure-aws-credentials" in str(step.get("uses", "")) or
                "auth" in str(step.get("uses", "")).lower()
                for step in (steps if isinstance(steps, list) else [])
            )
            if uses_oidc and isinstance(job_perms, dict):
                if job_perms.get("id-token") != "write":
                    findings.append({
                        "scope": f"jobs.{job_id}.permissions",
                        "severity": "error",
                        "message": f"Job '{job_id}' appears to use OIDC but missing 'id-token: write' permission",
                        "recommendation": "Add 'id-token: write' to job permissions for OIDC authentication",
                    })

            # Check if job creates PRs or writes to repo
            creates_pr = any(
                "create-pull-request" in str(step.get("uses", "")) or
                "gh pr" in str(step.get("run", ""))
                for step in (steps if isinstance(steps, list) else [])
            )
            if creates_pr and isinstance(job_perms, dict):
                if job_perms.get("pull-requests") != "write":
                    findings.append({
                        "scope": f"jobs.{job_id}.permissions",
                        "severity": "high",
                        "message": f"Job '{job_id}' creates PRs but missing 'pull-requests: write' permission",
                        "recommendation": "Add 'pull-requests: write' to job permissions",
                    })

        if not findings:
            recommendations.append("Permissions look well-configured.")

        return json.dumps({
            "findings": findings,
            "total_issues": len(findings),
            "high_severity_count": len([f for f in findings if f.get("severity") in ("high", "error")]),
            "recommendations": recommendations,
        }, indent=2)


# ---------------------------------------------------------------------------
# Tool 4: Validate Runner Labels
# ---------------------------------------------------------------------------

class ValidateRunnerTool(BaseTool):
    """Validates runner labels used in GitHub Actions workflow jobs."""

    name: str = "validate_runner_labels"
    description: str = (
        "Validate the 'runs-on' labels in GitHub Actions workflow jobs. "
        "Identifies invalid or unavailable runner labels and suggests valid alternatives."
    )
    args_schema: type[BaseModel] = ValidateRunnerInput

    def _run(self, yaml_content: str) -> str:  # type: ignore[override]
        findings: list[dict[str, Any]] = []

        try:
            workflow = yaml.safe_load(yaml_content)
        except yaml.YAMLError as exc:
            return json.dumps({"error": str(exc)}, indent=2)

        jobs = workflow.get("jobs", {})
        for job_id, job in (jobs.items() if isinstance(jobs, dict) else []):
            runs_on = job.get("runs-on")
            if runs_on is None:
                continue

            runners = runs_on if isinstance(runs_on, list) else [runs_on]

            for runner in runners:
                if isinstance(runner, str):
                    # Check if it's a matrix expression
                    if "${{" in runner:
                        continue  # Matrix runners validated elsewhere
                    # Check for typos in common runners
                    if runner not in VALID_RUNNERS and not runner.startswith("self-hosted"):
                        similar = [r for r in VALID_RUNNERS if runner.split("-")[0] in r]
                        findings.append({
                            "job": job_id,
                            "runner": runner,
                            "severity": "error" if runner not in VALID_RUNNERS else "info",
                            "message": f"Runner '{runner}' may not be a valid GitHub-hosted runner",
                            "suggestions": similar[:3] if similar else list(VALID_RUNNERS)[:5],
                        })

        return json.dumps({
            "findings": findings,
            "invalid_runners": len(findings),
            "is_valid": len(findings) == 0,
            "valid_runners_reference": sorted(list(VALID_RUNNERS)),
        }, indent=2)


# ---------------------------------------------------------------------------
# Tool 5: Fetch Workflow File
# ---------------------------------------------------------------------------

class FetchWorkflowFileTool(BaseTool):
    """Fetches the content of a workflow YAML file from GitHub."""

    name: str = "fetch_workflow_file"
    description: str = (
        "Fetch the content of a GitHub Actions workflow YAML file from a "
        "repository. Returns the file content and metadata."
    )
    args_schema: type[BaseModel] = FetchWorkflowFileInput

    def _run(self, repo: str, workflow_file: str, ref: str = "HEAD") -> str:  # type: ignore[override]
        import os
        import requests

        token = os.getenv("GITHUB_TOKEN", "")
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github.raw+json",
        }

        # Normalize path
        path = workflow_file.lstrip("/")
        url = f"https://api.github.com/repos/{repo}/contents/{path}"
        if ref != "HEAD":
            url += f"?ref={ref}"

        try:
            resp = requests.get(url, headers=headers, timeout=30)
            resp.raise_for_status()

            # Try raw content first
            if resp.headers.get("Content-Type", "").startswith("application/json"):
                data = resp.json()
                import base64
                content = base64.b64decode(data.get("content", "")).decode("utf-8")
                sha = data.get("sha", "")
            else:
                content = resp.text
                sha = ""

            return json.dumps({
                "success": True,
                "path": workflow_file,
                "content": content,
                "sha": sha,
                "repo": repo,
                "ref": ref,
            }, indent=2)

        except requests.HTTPError as exc:
            if exc.response is not None and exc.response.status_code == 404:
                return json.dumps({
                    "success": False,
                    "error": f"File not found: {workflow_file}",
                    "repo": repo,
                }, indent=2)
            return json.dumps({"success": False, "error": str(exc)}, indent=2)
        except Exception as exc:
            return json.dumps({"success": False, "error": str(exc)}, indent=2)


# ---------------------------------------------------------------------------
# Tool 6: Validate Matrix Configuration
# ---------------------------------------------------------------------------

class ValidateMatrixTool(BaseTool):
    """Validates matrix configuration in GitHub Actions workflow jobs."""

    name: str = "validate_matrix_config"
    description: str = (
        "Validate matrix build configurations in GitHub Actions workflow jobs. "
        "Checks for invalid matrix syntax, missing include/exclude fields, "
        "and overly large matrices."
    )
    args_schema: type[BaseModel] = ValidateMatrixInput

    def _run(self, yaml_content: str) -> str:  # type: ignore[override]
        findings: list[dict[str, Any]] = []

        try:
            workflow = yaml.safe_load(yaml_content)
        except yaml.YAMLError as exc:
            return json.dumps({"error": str(exc)}, indent=2)

        jobs = workflow.get("jobs", {})
        for job_id, job in (jobs.items() if isinstance(jobs, dict) else []):
            strategy = job.get("strategy", {})
            if not strategy:
                continue

            matrix = strategy.get("matrix", {})
            if not isinstance(matrix, dict):
                findings.append({
                    "job": job_id,
                    "severity": "error",
                    "message": "Matrix must be a mapping",
                })
                continue

            # Count matrix combinations
            dims = {k: v for k, v in matrix.items() if k not in ("include", "exclude")}
            total_combos = 1
            for values in dims.values():
                if isinstance(values, list):
                    total_combos *= len(values)

            if total_combos > 256:
                findings.append({
                    "job": job_id,
                    "severity": "warning",
                    "message": f"Matrix generates {total_combos} combinations. GitHub limits to 256.",
                    "total_combinations": total_combos,
                })

            # Validate include entries reference valid matrix dimensions
            includes = matrix.get("include", [])
            if includes and not isinstance(includes, list):
                findings.append({
                    "job": job_id,
                    "severity": "error",
                    "message": "matrix.include must be a list",
                })

            # Check fail-fast default
            if "fail-fast" not in strategy:
                findings.append({
                    "job": job_id,
                    "severity": "info",
                    "message": "fail-fast not set. Default is true. Consider 'fail-fast: false' for better debugging.",
                    "recommendation": "Add 'fail-fast: false' to see all matrix failures",
                })

        return json.dumps({
            "findings": findings,
            "total_issues": len(findings),
            "is_valid": len([f for f in findings if f.get("severity") == "error"]) == 0,
        }, indent=2)


# ---------------------------------------------------------------------------
# Public exports
# ---------------------------------------------------------------------------

__all__ = [
    "ValidateWorkflowSchemaTool",
    "ValidateExpressionsTool",
    "CheckPermissionsTool",
    "ValidateRunnerTool",
    "FetchWorkflowFileTool",
    "ValidateMatrixTool",
    "VALID_RUNNERS",
    "VALID_PERMISSIONS",
]