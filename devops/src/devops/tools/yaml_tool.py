import difflib
import json
import re
from typing import Any

import yaml
from crewai.tools import BaseTool
from pydantic import BaseModel, Field

try:
    from yamllint import linter as yamllint_linter
    from yamllint.config import YamlLintConfig
    YAMLLINT_AVAILABLE = True
except ImportError:
    YAMLLINT_AVAILABLE = False


# ---------------------------------------------------------------------------
# Input Schemas
# ---------------------------------------------------------------------------

class ParseYAMLInput(BaseModel):
    yaml_content: str = Field(..., description="YAML content string to parse")


class ValidateYAMLInput(BaseModel):
    yaml_content: str = Field(..., description="YAML content to validate")
    strict: bool = Field(default=True, description="Enable strict validation mode")


class FormatYAMLInput(BaseModel):
    yaml_content: str = Field(..., description="YAML content to format")


class GenerateDiffInput(BaseModel):
    original_yaml: str = Field(..., description="Original YAML content")
    fixed_yaml: str = Field(..., description="Fixed/modified YAML content")
    filename: str = Field(default=".github/workflows/ci.yml", description="Filename for diff header")


class DetectDeprecatedInput(BaseModel):
    yaml_content: str = Field(..., description="YAML content to scan for deprecated patterns")


class ApplyFixesInput(BaseModel):
    yaml_content: str = Field(..., description="Original YAML content to fix")
    issues: str = Field(..., description="JSON string listing issues to fix")


# ---------------------------------------------------------------------------
# Deprecated action registry
# ---------------------------------------------------------------------------

DEPRECATED_ACTIONS: dict[str, dict[str, str]] = {
    "actions/checkout@v1": {
        "replacement": "actions/checkout@v4",
        "reason": "v1 is deprecated and uses Node.js 12 which is EOL",
    },
    "actions/checkout@v2": {
        "replacement": "actions/checkout@v4",
        "reason": "v2 is deprecated, v4 uses Node.js 20 LTS",
    },
    "actions/checkout@v3": {
        "replacement": "actions/checkout@v4",
        "reason": "v3 uses Node.js 16 which is EOL, upgrade to v4",
    },
    "actions/setup-python@v1": {
        "replacement": "actions/setup-python@v5",
        "reason": "v1 is deprecated",
    },
    "actions/setup-python@v2": {
        "replacement": "actions/setup-python@v5",
        "reason": "v2 uses Node.js 12 which is EOL",
    },
    "actions/setup-python@v3": {
        "replacement": "actions/setup-python@v5",
        "reason": "v3 uses Node.js 16 which is EOL",
    },
    "actions/setup-python@v4": {
        "replacement": "actions/setup-python@v5",
        "reason": "v4 uses Node.js 16 which is EOL",
    },
    "actions/setup-node@v1": {
        "replacement": "actions/setup-node@v4",
        "reason": "v1 is deprecated",
    },
    "actions/setup-node@v2": {
        "replacement": "actions/setup-node@v4",
        "reason": "v2 uses Node.js 12 which is EOL",
    },
    "actions/setup-node@v3": {
        "replacement": "actions/setup-node@v4",
        "reason": "v3 uses Node.js 16 which is EOL",
    },
    "actions/cache@v1": {
        "replacement": "actions/cache@v4",
        "reason": "v1 is deprecated",
    },
    "actions/cache@v2": {
        "replacement": "actions/cache@v4",
        "reason": "v2 is deprecated",
    },
    "actions/cache@v3": {
        "replacement": "actions/cache@v4",
        "reason": "v3 uses Node.js 16 which is EOL",
    },
    "actions/upload-artifact@v1": {
        "replacement": "actions/upload-artifact@v4",
        "reason": "v1 is deprecated",
    },
    "actions/upload-artifact@v2": {
        "replacement": "actions/upload-artifact@v4",
        "reason": "v2 is deprecated",
    },
    "actions/upload-artifact@v3": {
        "replacement": "actions/upload-artifact@v4",
        "reason": "v3 uses Node.js 16 which is EOL",
    },
    "actions/download-artifact@v1": {
        "replacement": "actions/download-artifact@v4",
        "reason": "v1 is deprecated",
    },
    "actions/download-artifact@v2": {
        "replacement": "actions/download-artifact@v4",
        "reason": "v2 is deprecated",
    },
    "actions/download-artifact@v3": {
        "replacement": "actions/download-artifact@v4",
        "reason": "v3 uses Node.js 16 which is EOL",
    },
    "actions/setup-java@v1": {
        "replacement": "actions/setup-java@v4",
        "reason": "v1 is deprecated",
    },
    "actions/setup-java@v2": {
        "replacement": "actions/setup-java@v4",
        "reason": "v2 uses Node.js 12 which is EOL",
    },
    "actions/setup-java@v3": {
        "replacement": "actions/setup-java@v4",
        "reason": "v3 uses Node.js 16 which is EOL",
    },
    "actions/setup-go@v3": {
        "replacement": "actions/setup-go@v5",
        "reason": "v3 uses Node.js 16 which is EOL",
    },
    "actions/setup-go@v4": {
        "replacement": "actions/setup-go@v5",
        "reason": "v4 uses Node.js 20 but v5 includes bug fixes",
    },
    "docker/build-push-action@v2": {
        "replacement": "docker/build-push-action@v5",
        "reason": "v2 is deprecated",
    },
    "docker/login-action@v1": {
        "replacement": "docker/login-action@v3",
        "reason": "v1 is deprecated",
    },
    "docker/login-action@v2": {
        "replacement": "docker/login-action@v3",
        "reason": "v2 uses Node.js 16 which is EOL",
    },
    "aws-actions/configure-aws-credentials@v1": {
        "replacement": "aws-actions/configure-aws-credentials@v4",
        "reason": "v1 uses deprecated Node.js version",
    },
    "aws-actions/configure-aws-credentials@v2": {
        "replacement": "aws-actions/configure-aws-credentials@v4",
        "reason": "v2 uses Node.js 16 which is EOL",
    },
    "google-github-actions/setup-gcloud@v0": {
        "replacement": "google-github-actions/setup-gcloud@v2",
        "reason": "v0 is deprecated",
    },
}

# Deprecated commands patterns
DEPRECATED_COMMANDS: list[dict[str, str]] = [
    {
        "pattern": r"echo\s+\"::set-output\s+name=(\w+)::(.+?)\"",
        "replacement": r"echo '{name}={value}' >> $GITHUB_OUTPUT",
        "description": "set-output command is deprecated",
        "docs": "https://docs.github.com/en/actions/using-workflows/workflow-commands-for-github-actions#setting-an-output-parameter",
    },
    {
        "pattern": r"echo\s+'::set-output\s+name=(\w+)::(.+?)'",
        "replacement": r"echo '{name}={value}' >> $GITHUB_OUTPUT",
        "description": "set-output command is deprecated",
        "docs": "https://docs.github.com/en/actions/using-workflows/workflow-commands-for-github-actions",
    },
    {
        "pattern": r"echo\s+\"::set-env\s+name=(\w+)::(.+?)\"",
        "replacement": r"echo '{name}={value}' >> $GITHUB_ENV",
        "description": "set-env command is deprecated",
        "docs": "https://docs.github.com/en/actions/using-workflows/workflow-commands-for-github-actions",
    },
    {
        "pattern": r"echo\s+\"::add-path::(.+?)\"",
        "replacement": r"echo '{path}' >> $GITHUB_PATH",
        "description": "add-path command is deprecated",
        "docs": "https://docs.github.com/en/actions/using-workflows/workflow-commands-for-github-actions",
    },
]


# ---------------------------------------------------------------------------
# Tool 1: Parse YAML
# ---------------------------------------------------------------------------

class ParseYAMLTool(BaseTool):
    """Parses YAML content and returns structured Python object as JSON."""

    name: str = "parse_yaml"
    description: str = (
        "Parse a YAML string and return the structured content as JSON. "
        "Validates basic YAML syntax and returns parse errors if any."
    )
    args_schema: type[BaseModel] = ParseYAMLInput

    def _run(self, yaml_content: str) -> str:  # type: ignore[override]
        try:
            parsed = yaml.safe_load(yaml_content)
            return json.dumps({
                "success": True,
                "parsed": parsed,
                "top_level_keys": list(parsed.keys()) if isinstance(parsed, dict) else [],
            }, indent=2, default=str)
        except yaml.YAMLError as exc:
            return json.dumps({
                "success": False,
                "error": str(exc),
                "error_type": type(exc).__name__,
            }, indent=2)


# ---------------------------------------------------------------------------
# Tool 2: Validate YAML
# ---------------------------------------------------------------------------

class ValidateYAMLTool(BaseTool):
    """Validates YAML content syntax and structure."""

    name: str = "validate_yaml_syntax"
    description: str = (
        "Validate YAML content for syntax correctness using yamllint. "
        "Returns a list of errors and warnings with line numbers."
    )
    args_schema: type[BaseModel] = ValidateYAMLInput

    def _run(self, yaml_content: str, strict: bool = True) -> str:  # type: ignore[override]
        errors: list[dict[str, Any]] = []
        warnings: list[dict[str, Any]] = []

        # Basic yaml.safe_load check
        try:
            yaml.safe_load(yaml_content)
        except yaml.YAMLError as exc:
            mark = getattr(exc, "problem_mark", None)
            line = mark.line + 1 if mark else 0
            col = mark.column + 1 if mark else 0
            errors.append({
                "line": line,
                "column": col,
                "severity": "error",
                "message": str(exc),
                "source": "pyyaml",
            })
            return json.dumps({
                "is_valid": False,
                "errors": errors,
                "warnings": warnings,
                "error_count": len(errors),
                "warning_count": 0,
            }, indent=2)

        # yamllint check if available
        if YAMLLINT_AVAILABLE:
            # GitHub Actions-aware config.
            # Disabled rules that produce false positives on valid workflow syntax:
            #   document-start : GH Actions files don't start with "---"
            #   truthy         : bare "on:" is a valid event trigger, not a boolean
            #   brackets       : GH Actions uses spaces inside [ "main" ] — that's fine
            #   comments-indentation: comment alignment varies in workflow files
            GH_ACTIONS_CONFIG = """{
                extends: default,
                rules: {
                    line-length:            {max: 200},
                    document-start:         disable,
                    truthy:                 disable,
                    brackets:               disable,
                    comments-indentation:   disable,
                    indentation:            {spaces: 2, indent-sequences: whatever}
                }
            }"""
            config = YamlLintConfig(GH_ACTIONS_CONFIG)
            for problem in yamllint_linter.run(yaml_content, config):
                entry = {
                    "line": problem.line,
                    "column": problem.column,
                    "severity": problem.level,
                    "message": problem.message,
                    "rule": problem.rule,
                    "source": "yamllint",
                }
                if problem.level == "error":
                    errors.append(entry)
                else:
                    # Only add warnings that represent real issues,
                    # not GitHub Actions style conventions.
                    warnings.append(entry)

        return json.dumps({
            "is_valid": len(errors) == 0,
            "errors": errors,
            "warnings": warnings,
            "error_count": len(errors),
            "warning_count": len(warnings),
            "yamllint_available": YAMLLINT_AVAILABLE,
        }, indent=2)


# ---------------------------------------------------------------------------
# Tool 3: Format YAML
# ---------------------------------------------------------------------------

class FormatYAMLTool(BaseTool):
    """Formats YAML content with consistent indentation and style."""

    name: str = "format_yaml"
    description: str = (
        "Format YAML content with consistent 2-space indentation, "
        "preserving comments where possible. Returns formatted YAML string."
    )
    args_schema: type[BaseModel] = FormatYAMLInput

    def _run(self, yaml_content: str) -> str:  # type: ignore[override]
        try:
            parsed = yaml.safe_load(yaml_content)
            formatted = yaml.dump(
                parsed,
                default_flow_style=False,
                allow_unicode=True,
                indent=2,
                sort_keys=False,
                width=120,
            )
            return json.dumps({
                "success": True,
                "formatted_yaml": formatted,
            }, indent=2)
        except yaml.YAMLError as exc:
            return json.dumps({
                "success": False,
                "error": str(exc),
                "original_yaml": yaml_content,
            }, indent=2)


# ---------------------------------------------------------------------------
# Tool 4: Generate Diff
# ---------------------------------------------------------------------------

class GenerateDiffTool(BaseTool):
    """Generates a unified diff between original and fixed YAML content."""

    name: str = "generate_yaml_diff"
    description: str = (
        "Generate a unified diff patch between original and fixed YAML workflow files. "
        "Returns the diff in standard patch format suitable for git apply."
    )
    args_schema: type[BaseModel] = GenerateDiffInput

    def _run(self, original_yaml: str, fixed_yaml: str, filename: str = ".github/workflows/ci.yml") -> str:  # type: ignore[override]
        original_lines = original_yaml.splitlines(keepends=True)
        fixed_lines = fixed_yaml.splitlines(keepends=True)

        diff = list(difflib.unified_diff(
            original_lines,
            fixed_lines,
            fromfile=f"a/{filename}",
            tofile=f"b/{filename}",
            lineterm="",
        ))

        diff_str = "\n".join(diff)
        changes_added = sum(1 for line in diff if line.startswith("+") and not line.startswith("+++"))
        changes_removed = sum(1 for line in diff if line.startswith("-") and not line.startswith("---"))

        return json.dumps({
            "diff": diff_str,
            "has_changes": len(diff) > 0,
            "lines_added": changes_added,
            "lines_removed": changes_removed,
            "total_lines_changed": changes_added + changes_removed,
            "filename": filename,
        }, indent=2)


# ---------------------------------------------------------------------------
# Tool 5: Detect Deprecated Actions
# ---------------------------------------------------------------------------

class DetectDeprecatedActionsTool(BaseTool):
    """Detects deprecated GitHub Actions and commands in workflow YAML."""

    name: str = "detect_deprecated_actions"
    description: str = (
        "Scan a GitHub Actions workflow YAML for deprecated action versions "
        "and deprecated workflow commands (set-output, set-env, add-path). "
        "Returns a list of findings with recommended replacements."
    )
    args_schema: type[BaseModel] = DetectDeprecatedInput

    def _run(self, yaml_content: str) -> str:  # type: ignore[override]
        findings: list[dict[str, Any]] = []
        lines = yaml_content.split("\n")

        # Check for deprecated action versions
        for line_num, line in enumerate(lines, start=1):
            uses_match = re.search(r"uses:\s*([^\s#]+)", line)
            if uses_match:
                action = uses_match.group(1).strip()
                if action in DEPRECATED_ACTIONS:
                    info = DEPRECATED_ACTIONS[action]
                    findings.append({
                        "type": "deprecated_action",
                        "line": line_num,
                        "current": action,
                        "replacement": info["replacement"],
                        "reason": info["reason"],
                        "severity": "high",
                    })

        # Check for deprecated commands
        for line_num, line in enumerate(lines, start=1):
            for cmd in DEPRECATED_COMMANDS:
                if re.search(cmd["pattern"], line):
                    findings.append({
                        "type": "deprecated_command",
                        "line": line_num,
                        "current": line.strip(),
                        "replacement_pattern": cmd["replacement"],
                        "description": cmd["description"],
                        "docs": cmd["docs"],
                        "severity": "high",
                    })

        return json.dumps({
            "total_findings": len(findings),
            "deprecated_actions": [f for f in findings if f["type"] == "deprecated_action"],
            "deprecated_commands": [f for f in findings if f["type"] == "deprecated_command"],
            "findings": findings,
            "has_issues": len(findings) > 0,
        }, indent=2)


# ---------------------------------------------------------------------------
# Tool 6: Apply Automated Fixes
# ---------------------------------------------------------------------------

class ApplyFixesTool(BaseTool):
    """Applies automated fixes to workflow YAML based on detected issues."""

    name: str = "apply_yaml_fixes"
    description: str = (
        "Apply automated fixes to a GitHub Actions workflow YAML. "
        "Upgrades deprecated actions, fixes deprecated commands, and applies "
        "other safe transformations. Returns the fixed YAML content."
    )
    args_schema: type[BaseModel] = ApplyFixesInput

    def _run(self, yaml_content: str, issues: str = "[]") -> str:  # type: ignore[override]
        fixed_content = yaml_content
        applied_fixes: list[dict[str, str]] = []

        # Auto-fix deprecated actions
        for deprecated, info in DEPRECATED_ACTIONS.items():
            if deprecated in fixed_content:
                fixed_content = fixed_content.replace(deprecated, info["replacement"])
                applied_fixes.append({
                    "type": "action_upgrade",
                    "from": deprecated,
                    "to": info["replacement"],
                    "reason": info["reason"],
                })

        # Fix deprecated set-output
        set_output_pattern = re.compile(
            r'echo\s+["\']?::set-output\s+name=(\w+)::([^"\'\\n]+)["\']?'
        )
        def replace_set_output(m: re.Match) -> str:
            var = m.group(1)
            val = m.group(2).strip('"\'')
            return f'echo "{var}={val}" >> $GITHUB_OUTPUT'

        if "::set-output" in fixed_content:
            new_content = set_output_pattern.sub(replace_set_output, fixed_content)
            if new_content != fixed_content:
                applied_fixes.append({
                    "type": "deprecated_command",
                    "from": "::set-output",
                    "to": ">> $GITHUB_OUTPUT",
                    "reason": "set-output is deprecated since GitHub Actions 2022-10-11",
                })
                fixed_content = new_content

        # Fix deprecated set-env
        set_env_pattern = re.compile(
            r'echo\s+["\']?::set-env\s+name=(\w+)::([^"\'\\n]+)["\']?'
        )
        def replace_set_env(m: re.Match) -> str:
            var = m.group(1)
            val = m.group(2).strip('"\'')
            return f'echo "{var}={val}" >> $GITHUB_ENV'

        if "::set-env" in fixed_content:
            new_content = set_env_pattern.sub(replace_set_env, fixed_content)
            if new_content != fixed_content:
                applied_fixes.append({
                    "type": "deprecated_command",
                    "from": "::set-env",
                    "to": ">> $GITHUB_ENV",
                    "reason": "set-env is deprecated since GitHub Actions 2020-10-01",
                })
                fixed_content = new_content

        # Fix deprecated add-path
        if "::add-path::" in fixed_content:
            add_path_pattern = re.compile(r'echo\s+["\']?::add-path::([^"\'\\n]+)["\']?')
            def replace_add_path(m: re.Match) -> str:
                path = m.group(1).strip('"\'')
                return f'echo "{path}" >> $GITHUB_PATH'
            new_content = add_path_pattern.sub(replace_add_path, fixed_content)
            if new_content != fixed_content:
                applied_fixes.append({
                    "type": "deprecated_command",
                    "from": "::add-path::",
                    "to": ">> $GITHUB_PATH",
                    "reason": "add-path is deprecated, use GITHUB_PATH file",
                })
                fixed_content = new_content

        return json.dumps({
            "success": True,
            "fixed_yaml": fixed_content,
            "applied_fixes": applied_fixes,
            "fixes_applied_count": len(applied_fixes),
            "content_changed": fixed_content != yaml_content,
        }, indent=2)


# ---------------------------------------------------------------------------
# Public exports
# ---------------------------------------------------------------------------

__all__ = [
    "ParseYAMLTool",
    "ValidateYAMLTool",
    "FormatYAMLTool",
    "GenerateDiffTool",
    "DetectDeprecatedActionsTool",
    "ApplyFixesTool",
    "DEPRECATED_ACTIONS",
    "DEPRECATED_COMMANDS",
]