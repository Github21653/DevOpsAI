import os
import requests
import time
import logging
import io
import re
import zipfile
import json

from typing import Any
from pydantic import BaseModel, Field
from crewai.tools import BaseTool


logger = logging.getLogger(__name__)
class FetchWorkflowRunInput(BaseModel):
    repo: str
    run_id: int

class FetchWorkflowLogsInput(BaseModel):
    repo: str
    run_id: int

class ParseLogsInput(BaseModel):
    log_content: str = Field(
        default="",
        description="Raw log content to parse"
    )
    failure_context : str

class ExtractedStackTraceInput(BaseModel):
    log_content: str = Field(
        default="",
        description="Raw log content to search for stack traces"
    )

class GithubAPIClient:
    BASE_URL = "https://api.github.com"

    def __init__(self, token:str | None = None) -> None:
        self.token = token or os.getenv("GITHUB_TOKEN")
        self.session = requests.Session()
        self.session.headers.update({
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github.v3+json",
            "X-GitHub-Api-Version": "2022-11-28",
        })
    
    def get(self, path:str, **kwargs: Any) -> dict[str, Any]:
        url = f"{self.BASE_URL}{path}"
        for attempt in range(3):
            try:
                resp = self.session.get(url, timeout=30, **kwargs)
                if resp.status_code == 429:
                    retry_after = int(resp.headers.get("Retry-After", 60))
                    logger.warning(f"Rate Limit exceeded, retrying after {retry_after} secs")
                    time.sleep(retry_after)
                    continue
                resp.raise_for_status()
                return resp.json()
            except requests.RequestException as e:
                if attempt == 2:
                    raise
                logger.warning(f"Request attempt failed after {attempt + 1}")
                return {}
            
    def get_raw(self, path:str, **kwargs:Any) -> bytes:
        url = f"{self.BASE_URL}{path}"
        resp = self.session.get(url, timeout=30, **kwargs)
        resp.raise_for_status()
        return resp.content
    

"""     Tool 1: Fetch Worflow Run   """

class FetchWorkflowRunTool(BaseTool):
    """fetches metadata for specific Github Actions workflow run"""
    name: str = "fetch_workflow_run"
    description: str = {
        "Fetch detailed metadata for a GitHub Actions worflow run including "
        "status, conclusion, jibs, stepsm and timing information. "
        "Input: repo (owner/repo) and run_id (integer)"
    }
    args_schema: type[BaseModel] = FetchWorkflowRunInput

    def _run(self, repo: str, run_id: int) -> str:
            """Fetch workflow run details from GitHub API."""
            client = GithubAPIClient()
            try:
                run_data = client.get(f"/repos/{repo}/actions/runs/{run_id}")
                jobs_data = client.get(f"/repos/{repo}/actions/runs/{run_id}/jobs")
    
                failed_jobs = []
                for job in jobs_data.get("jobs", []):
                    if job.get("conclusion") in ("failure", "timed_out", "cancelled"):
                        failed_steps = []
                        for step in job.get("steps", []):
                            if step.get("conclusion") in ("failure", "timed_out"):
                                failed_steps.append({
                                    "name": step.get("name"),
                                    "number": step.get("number"),
                                    "conclusion": step.get("conclusion"),
                                    "started_at": step.get("started_at"),
                                    "completed_at": step.get("completed_at"),
                                })
                        failed_jobs.append({
                            "id": job.get("id"),
                            "name": job.get("name"),
                            "conclusion": job.get("conclusion"),
                            "runner_name": job.get("runner_name"),
                            "runner_group_name": job.get("runner_group_name"),
                            "labels": job.get("labels", []),
                            "failed_steps": failed_steps,
                            "started_at": job.get("started_at"),
                            "completed_at": job.get("completed_at"),
                        })
    
                result = {
                    "workflow_run_id": run_id,
                    "workflow_name": run_data.get("name"),
                    "workflow_path": run_data.get("path"),
                    "status": run_data.get("status"),
                    "conclusion": run_data.get("conclusion"),
                    "branch": run_data.get("head_branch"),
                    "commit_sha": run_data.get("head_sha"),
                    "commit_message": run_data.get("head_commit", {}).get("message", ""),
                    "triggered_by": run_data.get("event"),
                    "actor": run_data.get("actor", {}).get("login"),
                    "created_at": run_data.get("created_at"),
                    "updated_at": run_data.get("updated_at"),
                    "run_attempt": run_data.get("run_attempt", 1),
                    "failed_jobs": failed_jobs,
                    "total_jobs": len(jobs_data.get("jobs", [])),
                    "failed_jobs_count": len(failed_jobs),
                    "html_url": run_data.get("html_url"),
                    "repo": repo,
                }
                return json.dumps(result, indent=2)
    
            except Exception as exc:
                return json.dumps({"error": str(exc), "repo": repo, "run_id": run_id})


"""     Tool 2: Fetch Workflow Logs   """
class FetchWorkflowLogsTool(BaseTool):
    """Downloads and extracts Github Actions workflow run logs"""
    name: str = "fetch_workflow_logs"
    description: str = {
        "Downloads and extracts GitHub Actions workflow run logs"
        "for all jobs and steps. Returns structured log content with"
        "per-job and per-step log sections"
        "Input: repo (owner/repo) and run_id (integer)."
    }
    args_schema: type[BaseModel] = FetchWorkflowLogsInput

    def _run(self, repo: str, run_id: int) -> str:  # type: ignore[override]
        """Download and parse workflow run logs from GitHub."""
        client = GithubAPIClient()
        try:
            # Download logs as zip archive
            log_bytes = client.get_raw(f"/repos/{repo}/actions/runs/{run_id}/logs")
 
            # Extract logs from zip
            logs_by_file: dict[str, str] = {}
            with zipfile.ZipFile(io.BytesIO(log_bytes)) as zf:
                for name in zf.namelist():
                    if name.endswith(".txt"):
                        content = zf.read(name).decode("utf-8", errors="replace")
                        logs_by_file[name] = content
 
            # Structure log output
            structured_logs = []
            combined_log = ""
 
            for file_path, content in sorted(logs_by_file.items()):
                structured_logs.append({
                    "file": file_path,
                    "size_bytes": len(content),
                    "line_count": content.count("\n"),
                    "preview": content[:500],
                })
                combined_log += f"\n{'='*80}\n"
                combined_log += f"LOG FILE: {file_path}\n"
                combined_log += f"{'='*80}\n"
                combined_log += content
 
            result = {
                "repo": repo,
                "run_id": run_id,
                "total_log_files": len(logs_by_file),
                "log_files": structured_logs,
                "combined_log": combined_log[:50000],  # Cap at 50k chars for context
                "combined_log_truncated": len(combined_log) > 50000,
                "total_log_size_bytes": len(combined_log),
            }
            return json.dumps(result, indent=2)
 
        except requests.HTTPError as exc:
            if exc.response is not None and exc.response.status_code == 410:
                return json.dumps({
                    "error": "Logs have expired (GitHub deletes logs after 90 days)",
                    "repo": repo,
                    "run_id": run_id,
                })
            return json.dumps({"error": str(exc), "repo": repo, "run_id": run_id})
        except Exception as exc:
            return json.dumps({"error": str(exc), "repo": repo, "run_id": run_id})
        

"""     Tool 3: Parse Logs   """
class ParseLogsTool(BaseTool):
    """ Parses raw CI/CD log content and extracts structured failure information """
    name: str = "parse_ci_logs"
    description: str = {
        "Parse raw GitHub Actions log content to extract error messages"
        "failing commands, exit codes, and strcutured failure information"
        "Identifies patterns for common failure categories"
    }
    args_schema: type[BaseModel] = ParseLogsInput

    FAILURE_PATTERNS: list[tuple[str, str, str]] = [
        (r"ModuleNotFoundError: No module named '([^']+)'", "DEPENDENCY_FAILURE",
         "Missing Python module: {match}"),
        (r"npm ERR! 404 Not Found.*'([^']+)'", "DEPENDENCY_FAILURE",
         "NPM package not found: {match}"),
        (r"Error: Input required and not supplied: (\w+)", "MISSING_SECRET",
         "Required input not supplied: {match}"),
        (r"Unable to locate credentials", "CLOUD_AUTH_FAILURE",
         "AWS credentials not configured"),
        (r"ERROR: \(gcloud\.\S+\) You do not currently have an active account", "CLOUD_AUTH_FAILURE",
         "GCP authentication failure"),
        (r"The `set-output` command is deprecated", "DEPRECATED_SYNTAX",
         "Deprecated set-output command"),
        (r"The `set-env` command is deprecated", "DEPRECATED_SYNTAX",
         "Deprecated set-env command"),
        (r"Error: Process completed with exit code (\d+)", "PROCESS_FAILURE",
         "Process failed with exit code: {match}"),
        (r"ERROR: YAML parsing error", "YAML_SYNTAX_ERROR", "YAML parsing error"),
        (r"yaml.scanner.ScannerError", "YAML_SYNTAX_ERROR", "YAML scanner error"),
        (r"Permission denied", "PERMISSION_DENIED", "Permission denied"),
        (r"EACCES: permission denied", "PERMISSION_DENIED", "Node permission denied"),
        (r"docker: Error response from daemon", "DOCKER_BUILD_FAILURE", "Docker daemon error"),
        (r"Error response from daemon: pull access denied", "DOCKER_BUILD_FAILURE",
         "Docker pull access denied - missing Docker Hub credentials"),
        (r"unauthorized: authentication required", "DOCKER_BUILD_FAILURE",
         "Docker registry authentication required"),
        (r"Could not find or load main class", "MISSING_RUNTIME", "Java class not found"),
        (r"python: command not found", "MISSING_RUNTIME", "Python runtime not found"),
        (r"node: command not found", "MISSING_RUNTIME", "Node.js runtime not found"),
        (r"TESTS FAILED", "UNIT_TEST_FAILURE", "Unit tests failed"),
        (r"pytest.*FAILED", "UNIT_TEST_FAILURE", "Pytest failure"),
        (r"FAIL.*jest", "UNIT_TEST_FAILURE", "Jest test failure"),
        (r"timeout.*exceeded", "NETWORK_FAILURE", "Operation timed out"),
        (r"Connection refused", "NETWORK_FAILURE", "Network connection refused"),
        (r"Cache not found for input keys", "CACHE_FAILURE", "Cache miss - no matching cache key"),
        (r"Error: HttpError: Not Found.*actions", "INVALID_ACTION", "Invalid or missing action"),
        (r"##\[error\](.+)", "GENERAL_ERROR", "GitHub Actions error: {match}"),
    ]
 
    def _run(self, log_content: str, failure_context: str = "") -> str:  # type: ignore[override]
        """Parse log content and extract structured failure information."""
        matches_found: list[dict[str, str]] = []
        error_lines: list[str] = []
        exit_codes: list[str] = []
 
        for pattern, category, template in self.FAILURE_PATTERNS:
            for m in re.finditer(pattern, log_content, re.IGNORECASE | re.MULTILINE):
                group = m.group(1) if m.lastindex else m.group(0)
                message = template.format(match=group)
                if not any(x["message"] == message for x in matches_found):
                    matches_found.append({
                        "category": category,
                        "message": message,
                        "raw_match": m.group(0),
                        "position": m.start(),
                    })
 
        # Extract error lines
        for line in log_content.split("\n"):
            stripped = line.strip()
            if any(
                kw in stripped.lower()
                for kw in ["error:", "error ", "failed", "failure", "exception", "fatal", "##[error]"]
            ):
                if stripped and len(stripped) > 5:
                    error_lines.append(stripped[:300])
 
        # Extract exit codes
        for m in re.finditer(r"exit code[:\s]+(\d+)", log_content, re.IGNORECASE):
            exit_codes.append(m.group(1))
        for m in re.finditer(r"Process completed with exit code (\d+)", log_content):
            exit_codes.append(m.group(1))
 
        # Determine primary failure category
        primary_category = "UNKNOWN"
        if matches_found:
            # Use first non-general match
            for match in matches_found:
                if match["category"] != "GENERAL_ERROR":
                    primary_category = match["category"]
                    break
            if primary_category == "UNKNOWN":
                primary_category = matches_found[0]["category"]
 
        result = {
            "primary_failure_category": primary_category,
            "all_detected_issues": matches_found,
            "error_lines": error_lines[:50],  # Cap at 50 error lines
            "exit_codes_found": list(set(exit_codes)),
            "total_lines": log_content.count("\n"),
            "log_size_bytes": len(log_content),
            "failure_context": failure_context,
        }
        return json.dumps(result, indent=2)
    

"""     Tool 3: Extract Stack Traces  """
class ExtractStackTracesTool(BaseTool):
    """ Extracts stack traces and exception information from log content"""
    name: str = "extract_stack_traces"
    description: str ={
        "Extract stack traces, exception messages, and traceback"
        "information from CI/CD log content. Supports Python, JavaScript,"
        """ Java, Go and generic stack trace formats. """
    }
    args_schema: type[BaseModel] = ExtractedStackTraceInput

    def _run(self, log_content: str) -> str:  # type: ignore[override]
        """Extract all stack traces from log content."""
        traces: list[dict[str, Any]] = []
 
        # Python tracebacks
        python_pattern = re.compile(
            r"(Traceback \(most recent call last\):(?:\n.*?)+?(?:\n[A-Za-z]+Error.*?)?\n)",
            re.MULTILINE,
        )
        for m in python_pattern.finditer(log_content):
            traces.append({"language": "Python", "trace": m.group(0).strip()})
 
        # JavaScript / Node.js errors
        js_pattern = re.compile(
            r"((?:Error|TypeError|ReferenceError|SyntaxError|RangeError): .+?(?:\n\s+at .+)+)",
            re.MULTILINE,
        )
        for m in js_pattern.finditer(log_content):
            traces.append({"language": "JavaScript/Node.js", "trace": m.group(0).strip()})
 
        # Java stack traces
        java_pattern = re.compile(
            r"((?:Exception|Error) in thread.*?(?:\n\tat .+)+(?:\n\t\.\.\. \d+ more)?)",
            re.MULTILINE,
        )
        for m in java_pattern.finditer(log_content):
            traces.append({"language": "Java", "trace": m.group(0).strip()})
 
        # Go panic
        go_pattern = re.compile(
            r"(goroutine \d+ \[running\]:(?:\n.+)+?(?:\nexit status \d+)?)",
            re.MULTILINE,
        )
        for m in go_pattern.finditer(log_content):
            traces.append({"language": "Go", "trace": m.group(0).strip()})
 
        # GitHub Actions error annotations
        ga_pattern = re.compile(r"##\[error\](.+)", re.MULTILINE)
        ga_errors = [m.group(1).strip() for m in ga_pattern.finditer(log_content)]
 
        result = {
            "total_traces_found": len(traces),
            "stack_traces": traces,
            "github_actions_errors": ga_errors,
            "has_python_trace": any(t["language"] == "Python" for t in traces),
            "has_js_trace": any(t["language"] == "JavaScript/Node.js" for t in traces),
            "has_java_trace": any(t["language"] == "Java" for t in traces),
            "has_go_trace": any(t["language"] == "Go" for t in traces),
        }
        return json.dumps(result, indent=2)
 
 
# ---------------------------------------------------------------------------
# Public exports
# ---------------------------------------------------------------------------
 
__all__ = [
    "FetchWorkflowRunTool",
    "FetchWorkflowLogsTool",
    "ParseLogsTool",
    "ExtractStackTracesTool",
    "GitHubAPIClient",
]