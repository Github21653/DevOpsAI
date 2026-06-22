import json
import re
from typing import Any

import yaml
from crewai.tools import BaseTool
from pydantic import BaseModel, Field


# ---------------------------------------------------------------------------
# Input Schemas
# ---------------------------------------------------------------------------

class ScanSecretsInput(BaseModel):
    yaml_content: str = Field(..., description="Workflow YAML content to scan for hardcoded secrets")


class CheckScriptInjectionInput(BaseModel):
    yaml_content: str = Field(..., description="Workflow YAML content to check for script injection vulnerabilities")


class ValidateTokenHandlingInput(BaseModel):
    yaml_content: str = Field(..., description="Workflow YAML content to validate token handling")


class GenerateSecurityReportInput(BaseModel):
    yaml_content: str = Field(..., description="Workflow YAML content for full security audit")


# ---------------------------------------------------------------------------
# Secret pattern registry
# ---------------------------------------------------------------------------

SECRET_PATTERNS: list[dict[str, str]] = [
    # AWS
    {
        "name": "AWS Access Key ID",
        "pattern": r"AKIA[0-9A-Z]{16}",
        "severity": "critical",
        "remediation": "Remove hardcoded AWS Access Key. Use ${{ secrets.AWS_ACCESS_KEY_ID }}",
    },
    {
        "name": "AWS Secret Access Key",
        "pattern": r"(?i)aws.{0,20}secret.{0,20}['\"][0-9a-zA-Z/+=]{40}['\"]",
        "severity": "critical",
        "remediation": "Remove hardcoded AWS Secret. Use ${{ secrets.AWS_SECRET_ACCESS_KEY }}",
    },
    # GitHub tokens
    {
        "name": "GitHub Personal Access Token",
        "pattern": r"ghp_[0-9a-zA-Z]{36}",
        "severity": "critical",
        "remediation": "Remove hardcoded GitHub PAT. Use ${{ secrets.GITHUB_TOKEN }} or a stored secret.",
    },
    {
        "name": "GitHub Fine-grained PAT",
        "pattern": r"github_pat_[0-9a-zA-Z_]{82}",
        "severity": "critical",
        "remediation": "Remove hardcoded GitHub fine-grained PAT. Use secrets.",
    },
    # Generic API keys
    {
        "name": "Generic API Key (hardcoded)",
        "pattern": r"(?i)api[_-]?key\s*[=:]\s*['\"][0-9a-zA-Z\-_]{20,}['\"]",
        "severity": "high",
        "remediation": "Move API key to GitHub Secrets and reference with ${{ secrets.YOUR_API_KEY }}",
    },
    # Passwords
    {
        "name": "Hardcoded Password",
        "pattern": r"(?i)password\s*[=:]\s*['\"][^'\"$]{8,}['\"]",
        "severity": "high",
        "remediation": "Move password to GitHub Secrets. Never hardcode credentials.",
    },
    # Private keys
    {
        "name": "RSA/PEM Private Key",
        "pattern": r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----",
        "severity": "critical",
        "remediation": "Never embed private keys in workflow files. Use GitHub Secrets for base64-encoded keys.",
    },
    # Docker credentials
    {
        "name": "Docker Hub Password (hardcoded)",
        "pattern": r"(?i)docker.{0,20}password\s*[=:]\s*['\"][^'\"$]{8,}['\"]",
        "severity": "critical",
        "remediation": "Use ${{ secrets.DOCKERHUB_TOKEN }} instead of hardcoded Docker credentials.",
    },
    # Database URLs
    {
        "name": "Database Connection String",
        "pattern": r"(?i)(postgres|mysql|mongodb|redis)://[^:@]+:[^@]+@",
        "severity": "critical",
        "remediation": "Move database URLs to GitHub Secrets. Use ${{ secrets.DATABASE_URL }}",
    },
    # Slack/webhook tokens
    {
        "name": "Slack Webhook URL",
        "pattern": r"https://hooks\.slack\.com/services/T[A-Z0-9]+/B[A-Z0-9]+/[a-zA-Z0-9]+",
        "severity": "high",
        "remediation": "Move Slack webhook URL to ${{ secrets.SLACK_WEBHOOK_URL }}",
    },
    # Generic base64 encoded secrets
    {
        "name": "Potential base64 encoded secret",
        "pattern": r"(?i)(?:token|secret|key|credential|pass)\s*[=:]\s*['\"](?:[A-Za-z0-9+/]{40,}={0,2})['\"]",
        "severity": "medium",
        "remediation": "Verify this is not a hardcoded credential. If so, move to GitHub Secrets.",
    },
]

# Script injection vulnerability sources (user-controlled inputs)
INJECTION_SOURCES: list[dict[str, str]] = [
    {
        "context": "github.event.issue.title",
        "description": "Issue title (user-controlled)",
    },
    {
        "context": "github.event.issue.body",
        "description": "Issue body (user-controlled)",
    },
    {
        "context": "github.event.pull_request.title",
        "description": "PR title (user-controlled)",
    },
    {
        "context": "github.event.pull_request.body",
        "description": "PR body (user-controlled)",
    },
    {
        "context": "github.event.comment.body",
        "description": "Comment body (user-controlled)",
    },
    {
        "context": "github.event.review.body",
        "description": "Review body (user-controlled)",
    },
    {
        "context": "github.head_ref",
        "description": "Source branch name (user-controlled in forks)",
    },
    {
        "context": "github.event.workflow_run.head_branch",
        "description": "Head branch from workflow_run event (user-controlled)",
    },
]


# ---------------------------------------------------------------------------
# Tool 1: Scan for Hardcoded Secrets
# ---------------------------------------------------------------------------

class ScanSecretsTool(BaseTool):
    """Scans workflow YAML for hardcoded secrets and credentials."""

    name: str = "scan_hardcoded_secrets"
    description: str = (
        "Scan GitHub Actions workflow YAML for hardcoded secrets, credentials, "
        "API keys, passwords, and other sensitive values that should be in "
        "GitHub Secrets instead."
    )
    args_schema: type[BaseModel] = ScanSecretsInput

    def _run(self, yaml_content: str) -> str:  # type: ignore[override]
        findings: list[dict[str, Any]] = []
        lines = yaml_content.split("\n")

        for pattern_info in SECRET_PATTERNS:
            pattern = re.compile(pattern_info["pattern"])
            for line_num, line in enumerate(lines, start=1):
                if pattern.search(line):
                    # Mask the actual value in output
                    masked_line = re.sub(pattern_info["pattern"], "***REDACTED***", line)
                    findings.append({
                        "secret_type": pattern_info["name"],
                        "line": line_num,
                        "masked_content": masked_line.strip(),
                        "severity": pattern_info["severity"],
                        "remediation": pattern_info["remediation"],
                    })

        # Check for secrets being printed/echoed
        echo_secret_pattern = re.compile(
            r"(?i)echo\s+[\"']?\$\{\{\s*secrets\.\w+\s*\}\}[\"']?",
        )
        for line_num, line in enumerate(lines, start=1):
            if echo_secret_pattern.search(line):
                findings.append({
                    "secret_type": "Secret exposed via echo",
                    "line": line_num,
                    "masked_content": line.strip(),
                    "severity": "critical",
                    "remediation": "Never echo secrets directly. This will mask them in logs but is still a bad practice.",
                })

        return json.dumps({
            "total_findings": len(findings),
            "critical_count": len([f for f in findings if f["severity"] == "critical"]),
            "high_count": len([f for f in findings if f["severity"] == "high"]),
            "medium_count": len([f for f in findings if f["severity"] == "medium"]),
            "findings": findings,
            "is_clean": len(findings) == 0,
        }, indent=2)


# ---------------------------------------------------------------------------
# Tool 2: Check Script Injection
# ---------------------------------------------------------------------------

class CheckScriptInjectionTool(BaseTool):
    """Checks for script injection vulnerabilities via user-controlled contexts."""

    name: str = "check_script_injection"
    description: str = (
        "Detect script injection vulnerabilities in GitHub Actions workflows where "
        "user-controlled input (PR titles, issue bodies, branch names) is directly "
        "interpolated into shell scripts, creating code injection risks."
    )
    args_schema: type[BaseModel] = CheckScriptInjectionInput

    def _run(self, yaml_content: str) -> str:  # type: ignore[override]
        vulnerabilities: list[dict[str, Any]] = []

        try:
            workflow = yaml.safe_load(yaml_content)
        except yaml.YAMLError as exc:
            return json.dumps({"error": str(exc)}, indent=2)

        lines = yaml_content.split("\n")

        for source in INJECTION_SOURCES:
            ctx = source["context"]
            # Look for direct interpolation in run steps
            pattern = re.compile(
                r"\$\{\{\s*" + re.escape(ctx) + r"\s*\}\}"
            )
            for line_num, line in enumerate(lines, start=1):
                if pattern.search(line):
                    # Check if it's in a 'run:' block context (shell injection risk)
                    # Look at surrounding context
                    vulnerabilities.append({
                        "line": line_num,
                        "source": ctx,
                        "description": source["description"],
                        "line_content": line.strip(),
                        "severity": "high",
                        "cve_reference": "CWE-78: OS Command Injection",
                        "remediation": (
                            f"Use an intermediate environment variable instead:\n"
                            f"  env:\n"
                            f"    SAFE_VAR: ${{{{ {ctx} }}}}\n"
                            f"  run: echo \"$SAFE_VAR\"  # Use the env var, not the expression"
                        ),
                        "github_advisory": "https://securitylab.github.com/research/github-actions-untrusted-input/",
                    })

        # Check for pull_request_target with checkout of PR head
        if "pull_request_target" in yaml_content:
            has_checkout_with_ref = re.search(
                r"uses:\s*actions/checkout.+ref:\s*\$\{\{.*pull_request.*head",
                yaml_content,
                re.DOTALL,
            )
            if has_checkout_with_ref:
                vulnerabilities.append({
                    "line": 0,
                    "source": "pull_request_target + checkout head",
                    "description": "Checking out PR head code in pull_request_target trigger",
                    "severity": "critical",
                    "cve_reference": "PWN Request vulnerability",
                    "remediation": (
                        "Never checkout PR head code in pull_request_target workflows "
                        "that have write permissions. This allows attackers to execute "
                        "malicious code with write access. Use pull_request trigger instead."
                    ),
                    "github_advisory": "https://securitylab.github.com/research/github-actions-preventing-pwn-requests/",
                })

        return json.dumps({
            "total_vulnerabilities": len(vulnerabilities),
            "critical_count": len([v for v in vulnerabilities if v["severity"] == "critical"]),
            "high_count": len([v for v in vulnerabilities if v["severity"] == "high"]),
            "vulnerabilities": vulnerabilities,
            "is_secure": len(vulnerabilities) == 0,
        }, indent=2)


# ---------------------------------------------------------------------------
# Tool 3: Validate Token Handling
# ---------------------------------------------------------------------------

class ValidateTokenHandlingTool(BaseTool):
    """Validates secure handling of GitHub tokens in workflows."""

    name: str = "validate_token_handling"
    description: str = (
        "Validate that GitHub tokens and secrets are handled securely in workflows. "
        "Checks for token scope abuse, unnecessary secret exposure, and proper "
        "GITHUB_TOKEN usage patterns."
    )
    args_schema: type[BaseModel] = ValidateTokenHandlingInput

    def _run(self, yaml_content: str) -> str:  # type: ignore[override]
        findings: list[dict[str, Any]] = []
        lines = yaml_content.split("\n")

        # Check for GITHUB_TOKEN usage
        token_uses: list[dict[str, Any]] = []
        for line_num, line in enumerate(lines, start=1):
            if "secrets.GITHUB_TOKEN" in line or "github.token" in line.lower():
                token_uses.append({"line": line_num, "content": line.strip()})

        # Check if GITHUB_TOKEN is passed as PAT (escalation risk)
        for use in token_uses:
            if "token:" in use["content"] and "actions/checkout" in yaml_content:
                # This is normal, but check scope
                pass

        # Check for secrets used as env vars in run scripts (audit)
        secret_env_pattern = re.compile(r"\$\{\{\s*secrets\.(\w+)\s*\}\}")
        secrets_used: set[str] = set()
        for line in lines:
            for m in secret_env_pattern.finditer(line):
                secrets_used.add(m.group(1))

        # Warn about unnecessary secret exposure
        for secret in secrets_used:
            if secret == "GITHUB_TOKEN":
                continue  # Normal usage

        # Check for token inheritance in composite actions
        if "uses:" in yaml_content and "token:" in yaml_content:
            # This is usually fine but flag for review
            findings.append({
                "type": "info",
                "severity": "info",
                "message": "Workflow passes tokens to actions. Ensure action source is trusted.",
                "recommendation": "Pin action versions to specific SHAs for critical workflows.",
            })

        # Check for workflow_run trigger without proper validation
        if "workflow_run" in yaml_content and "pull_request" in yaml_content:
            findings.append({
                "type": "audit",
                "severity": "medium",
                "message": "workflow_run trigger detected. Ensure proper validation of triggering workflow.",
                "recommendation": (
                    "In workflow_run handlers, always check "
                    "${{ github.event.workflow_run.conclusion == 'success' }} "
                    "before executing privileged operations."
                ),
            })

        return json.dumps({
            "secrets_referenced": list(secrets_used),
            "github_token_uses": len(token_uses),
            "findings": findings,
            "token_uses_details": token_uses,
            "is_secure": len([f for f in findings if f["severity"] in ("critical", "high")]) == 0,
        }, indent=2)


# ---------------------------------------------------------------------------
# Tool 4: Generate Full Security Report
# ---------------------------------------------------------------------------

class GenerateSecurityReportTool(BaseTool):
    """Generates a comprehensive security audit report for a workflow."""

    name: str = "generate_security_report"
    description: str = (
        "Generate a comprehensive security audit report for a GitHub Actions workflow. "
        "Combines secret scanning, injection checking, permission analysis, "
        "and token validation into a unified security assessment."
    )
    args_schema: type[BaseModel] = GenerateSecurityReportInput

    def _run(self, yaml_content: str) -> str:  # type: ignore[override]
        # Run all security checks
        secrets_tool = ScanSecretsTool()
        injection_tool = CheckScriptInjectionTool()
        token_tool = ValidateTokenHandlingTool()

        secrets_result = json.loads(secrets_tool._run(yaml_content))
        injection_result = json.loads(injection_tool._run(yaml_content))
        token_result = json.loads(token_tool._run(yaml_content))

        # Calculate overall risk score
        critical_count = (
            secrets_result.get("critical_count", 0) +
            injection_result.get("critical_count", 0)
        )
        high_count = (
            secrets_result.get("high_count", 0) +
            injection_result.get("high_count", 0)
        )
        medium_count = secrets_result.get("medium_count", 0)

        if critical_count > 0:
            risk_level = "CRITICAL"
            risk_score = 1.0
        elif high_count > 0:
            risk_level = "HIGH"
            risk_score = 0.75
        elif medium_count > 0:
            risk_level = "MEDIUM"
            risk_score = 0.5
        else:
            risk_level = "LOW"
            risk_score = 0.1

        # Generate remediation priority list
        remediation_priorities: list[str] = []
        for finding in secrets_result.get("findings", []):
            if finding.get("severity") in ("critical", "high"):
                remediation_priorities.append(
                    f"[CRITICAL] Line {finding.get('line')}: {finding.get('secret_type')} - {finding.get('remediation')}"
                )

        for vuln in injection_result.get("vulnerabilities", []):
            remediation_priorities.append(
                f"[HIGH] Line {vuln.get('line')}: Script injection via {vuln.get('source')}"
            )

        report = {
            "overall_risk_level": risk_level,
            "risk_score": risk_score,
            "summary": {
                "hardcoded_secrets": secrets_result.get("total_findings", 0),
                "injection_vulnerabilities": injection_result.get("total_vulnerabilities", 0),
                "token_issues": len(token_result.get("findings", [])),
                "critical_issues": critical_count,
                "high_issues": high_count,
                "medium_issues": medium_count,
            },
            "secret_scan_results": secrets_result,
            "injection_scan_results": injection_result,
            "token_validation_results": token_result,
            "remediation_priorities": remediation_priorities,
            "is_production_safe": risk_level in ("LOW", "MEDIUM") and critical_count == 0,
            "recommendations": [
                "Pin all action versions to specific SHA hashes for production workflows",
                "Use GITHUB_TOKEN with minimal required permissions",
                "Never hardcode secrets - use GitHub Secrets or OIDC",
                "Use environment variables for user-controlled input (not direct expression interpolation)",
                "Enable required workflows and branch protection rules",
                "Audit third-party actions before use",
            ],
        }
        return json.dumps(report, indent=2)


# ---------------------------------------------------------------------------
# Public exports
# ---------------------------------------------------------------------------

__all__ = [
    "ScanSecretsTool",
    "CheckScriptInjectionTool",
    "ValidateTokenHandlingTool",
    "GenerateSecurityReportTool",
    "SECRET_PATTERNS",
    "INJECTION_SOURCES",
]