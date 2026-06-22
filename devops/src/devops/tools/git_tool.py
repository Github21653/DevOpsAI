import json
import logging
import os
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests
from crewai.tools import BaseTool
from pydantic import BaseModel, Field

try:
    import git
    GITPYTHON_AVAILABLE = True
except ImportError:
    GITPYTHON_AVAILABLE = False

logger = logging.getLogger(__name__)


def _resolve_path(path: str) -> str:
    """Resolve to full canonical path, fixing Windows 8.3 short-name paths."""
    try:
        return str(__import__("pathlib").Path(path).resolve())
    except Exception:
        return str(path)


# ---------------------------------------------------------------------------
# Input Schemas
# ---------------------------------------------------------------------------

class CloneRepoInput(BaseModel):
    repo: str = Field(..., description="GitHub repository in 'owner/repo' format")
    target_dir: str = Field(
        default="",
        description="Directory to clone into. Defaults to temp directory.",
    )
    branch: str = Field(default="", description="Branch to checkout. Defaults to default branch.")


class CreateBranchInput(BaseModel):
    repo_path: str = Field(..., description="Local path to git repository")
    branch_name: str = Field(..., description="Name of the new branch to create")
    base_branch: str = Field(default="main", description="Base branch to branch from")


class CommitChangesInput(BaseModel):
    repo_path: str = Field(..., description="Local path to git repository")
    file_paths: str = Field(..., description="Comma-separated list of file paths to stage and commit")
    commit_message: str = Field(..., description="Commit message")
    author_name: str = Field(default="DevOps Remediation Bot", description="Author name for commit")
    author_email: str = Field(default="devops-bot@example.com", description="Author email for commit")


class PushChangesInput(BaseModel):
    repo_path: str = Field(..., description="Local path to git repository")
    branch_name: str = Field(..., description="Branch to push")
    remote: str = Field(default="origin", description="Remote name")


class CreatePullRequestInput(BaseModel):
    repo: str = Field(..., description="GitHub repository in 'owner/repo' format")
    title: str = Field(..., description="Pull request title")
    body: str = Field(..., description="Pull request body in Markdown")
    head_branch: str = Field(..., description="Source branch (head)")
    base_branch: str = Field(default="main", description="Target branch (base)")
    labels: str = Field(
        default="automated-fix,ci-cd,devops-remediation",
        description="Comma-separated list of labels to add",
    )
    draft: bool = Field(default=False, description="Whether to create as draft PR")


class WriteWorkflowFileInput(BaseModel):
    repo_path: str = Field(..., description="Local path to git repository")
    workflow_file: str = Field(..., description="Relative path to workflow file")
    content: str = Field(..., description="New content to write to the workflow file")


class ListWorkflowFilesInput(BaseModel):
    repo_path: str = Field(..., description="Local path to git repository")


# ---------------------------------------------------------------------------
# GitHub API helper
# ---------------------------------------------------------------------------

class GitHubAPIClient:
    """Minimal GitHub API client for PR operations."""

    BASE_URL = "https://api.github.com"

    def __init__(self) -> None:
        self.token = os.getenv("GITHUB_TOKEN", "")
        self.session = requests.Session()
        self.session.headers.update({
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        })

    def post(self, path: str, data: dict[str, Any]) -> dict[str, Any]:
        resp = self.session.post(
            f"{self.BASE_URL}{path}", json=data, timeout=30
        )
        resp.raise_for_status()
        return resp.json()

    def get(self, path: str) -> dict[str, Any]:
        resp = self.session.get(f"{self.BASE_URL}{path}", timeout=30)
        resp.raise_for_status()
        return resp.json()


# ---------------------------------------------------------------------------
# Tool 1: Clone Repository
# ---------------------------------------------------------------------------

class CloneRepoTool(BaseTool):
    """Clones a GitHub repository to a local directory."""

    name: str = "clone_repository"
    description: str = (
        "Clone a GitHub repository to a local directory for analysis and modification. "
        "Returns the local path where the repository was cloned."
    )
    args_schema: type[BaseModel] = CloneRepoInput

    def _run(self, repo: str, target_dir: str = "", branch: str = "") -> str:  # type: ignore[override]
        if not GITPYTHON_AVAILABLE:
            return json.dumps({"error": "GitPython not installed. Run: pip install gitpython"})

        token = os.getenv("GITHUB_TOKEN", "")
        clone_url = f"https://x-access-token:{token}@github.com/{repo}.git"

        if not target_dir:
            target_dir = tempfile.mkdtemp(prefix="devops_remediation_")

        target_path = Path(target_dir)

        try:
            # Clean existing directory if present
            if target_path.exists() and any(target_path.iterdir()):
                shutil.rmtree(target_path)
                target_path.mkdir(parents=True, exist_ok=True)

            clone_kwargs: dict[str, Any] = {"to_path": str(target_path)}
            if branch:
                clone_kwargs["branch"] = branch

            repo_obj = git.Repo.clone_from(clone_url, **clone_kwargs)

            # Get repo info
            active_branch = repo_obj.active_branch.name
            latest_commit = repo_obj.head.commit

            resolved_path = _resolve_path(str(target_path))
            return json.dumps({
                "success": True,
                "local_path": resolved_path,
                "active_branch": active_branch,
                "latest_commit": str(latest_commit),
                "commit_message": latest_commit.message.strip(),
                "author": str(latest_commit.author),
                "repo": repo,
                "IMPORTANT": "Pass local_path EXACTLY as given to other tools. Do NOT modify this path.",
            }, indent=2)

        except git.GitCommandError as exc:
            return json.dumps({
                "success": False,
                "error": str(exc),
                "local_path": _resolve_path(str(target_path)),
            }, indent=2)
        except Exception as exc:
            return json.dumps({"success": False, "error": str(exc)}, indent=2)


# ---------------------------------------------------------------------------
# Tool 2: Create Branch
# ---------------------------------------------------------------------------

class CreateBranchTool(BaseTool):
    """Creates a new Git branch in a local repository."""

    name: str = "create_git_branch"
    description: str = (
        "Create a new Git branch in a local repository for applying workflow fixes. "
        "Branch is created from the specified base branch."
    )
    args_schema: type[BaseModel] = CreateBranchInput

    def _run(self, repo_path: str, branch_name: str, base_branch: str = "main") -> str:  # type: ignore[override]
        if not GITPYTHON_AVAILABLE:
            return json.dumps({"error": "GitPython not installed."})
        repo_path = _resolve_path(repo_path)
        if not __import__("pathlib").Path(repo_path).exists():
            return json.dumps({
                "success": False,
                "error": "Repository path does not exist: " + repo_path,
                "hint": "Use the exact local_path returned by clone_repository.",
            }, indent=2)
        try:
            try:
                repo = git.Repo(repo_path)
            except git.InvalidGitRepositoryError:
                return json.dumps({
                    "success": False,
                    "error": "Not a git repository: " + repo_path,
                    "hint": "Use the exact local_path returned by clone_repository.",
                }, indent=2)

            # Fetch latest from remote
            try:
                repo.remotes.origin.fetch()
            except Exception:
                pass  # Offline mode

            # Try to checkout base branch
            try:
                repo.git.checkout(base_branch)
                repo.git.pull("origin", base_branch)
            except git.GitCommandError:
                # Try main or master as fallback
                for fallback in ("main", "master"):
                    try:
                        repo.git.checkout(fallback)
                        base_branch = fallback
                        break
                    except git.GitCommandError:
                        continue

            # Create and checkout new branch
            new_branch = repo.create_head(branch_name)
            new_branch.checkout()

            return json.dumps({
                "success": True,
                "branch_name": branch_name,
                "base_branch": base_branch,
                "repo_path": repo_path,
                "current_branch": repo.active_branch.name,
            }, indent=2)

        except Exception as exc:
            return json.dumps({"success": False, "error": str(exc)}, indent=2)


# ---------------------------------------------------------------------------
# Tool 3: Write Workflow File
# ---------------------------------------------------------------------------

class WriteWorkflowFileTool(BaseTool):
    """Writes new content to a workflow file in the repository."""

    name: str = "write_workflow_file"
    description: str = (
        "Write fixed workflow YAML content to the workflow file in a local repository. "
        "Creates parent directories if needed."
    )
    args_schema: type[BaseModel] = WriteWorkflowFileInput

    def _run(self, repo_path: str, workflow_file: str, content: str) -> str:  # type: ignore[override]
        repo_path = _resolve_path(repo_path)
        try:
            file_path = Path(repo_path) / workflow_file.lstrip("/")
            file_path.parent.mkdir(parents=True, exist_ok=True)

            # Backup original
            backup_path = None
            if file_path.exists():
                backup_path = file_path.with_suffix(".yml.bak")
                shutil.copy2(file_path, backup_path)

            file_path.write_text(content, encoding="utf-8")

            return json.dumps({
                "success": True,
                "file_path": str(file_path),
                "relative_path": workflow_file,
                "backup_path": str(backup_path) if backup_path else None,
                "bytes_written": len(content.encode("utf-8")),
            }, indent=2)

        except Exception as exc:
            return json.dumps({"success": False, "error": str(exc)}, indent=2)


# ---------------------------------------------------------------------------
# Tool 4: List Workflow Files
# ---------------------------------------------------------------------------

class ListWorkflowFilesTool(BaseTool):
    """Lists all GitHub Actions workflow files in a local repository."""

    name: str = "list_workflow_files"
    description: str = (
        "List all GitHub Actions workflow YAML files in a local repository. "
        "Returns file paths and basic metadata."
    )
    args_schema: type[BaseModel] = ListWorkflowFilesInput

    def _run(self, repo_path: str) -> str:  # type: ignore[override]
        repo_path = _resolve_path(repo_path)
        try:
            workflows_dir = Path(repo_path) / ".github" / "workflows"
            if not workflows_dir.exists():
                return json.dumps({
                    "success": True,
                    "workflow_files": [],
                    "total": 0,
                    "message": "No .github/workflows directory found",
                }, indent=2)

            workflow_files = []
            for f in sorted(workflows_dir.glob("*.yml")) + sorted(workflows_dir.glob("*.yaml")):
                content = f.read_text(encoding="utf-8", errors="replace")
                workflow_files.append({
                    "path": str(f.relative_to(repo_path)),
                    "absolute_path": str(f),
                    "size_bytes": f.stat().st_size,
                    "line_count": content.count("\n"),
                    "content_preview": content[:200],
                })

            return json.dumps({
                "success": True,
                "workflow_files": workflow_files,
                "total": len(workflow_files),
                "workflows_dir": str(workflows_dir),
            }, indent=2)

        except Exception as exc:
            return json.dumps({"success": False, "error": str(exc)}, indent=2)


# ---------------------------------------------------------------------------
# Tool 5: Commit Changes
# ---------------------------------------------------------------------------

class CommitChangesTool(BaseTool):
    """Stages and commits changes to a local Git repository."""

    name: str = "commit_changes"
    description: str = (
        "Stage and commit changed files in a local Git repository. "
        "Creates a commit with the specified message and author information."
    )
    args_schema: type[BaseModel] = CommitChangesInput

    def _run(
        self,
        repo_path: str,
        file_paths: str,
        commit_message: str,
        author_name: str = "DevOps Remediation Bot",
        author_email: str = "devops-bot@example.com",
    ) -> str:  # type: ignore[override]
        if not GITPYTHON_AVAILABLE:
            return json.dumps({"error": "GitPython not installed."})
        repo_path = _resolve_path(repo_path)
        try:
            repo = git.Repo(repo_path)
            files = [f.strip() for f in file_paths.split(",") if f.strip()]

            # Stage files
            repo.index.add(files)

            # Create commit
            author = git.Actor(author_name, author_email)
            commit = repo.index.commit(
                commit_message,
                author=author,
                committer=author,
            )

            return json.dumps({
                "success": True,
                "commit_sha": str(commit),
                "commit_message": commit_message,
                "files_committed": files,
                "branch": repo.active_branch.name,
                "repo_path": repo_path,
            }, indent=2)

        except Exception as exc:
            return json.dumps({"success": False, "error": str(exc)}, indent=2)


# ---------------------------------------------------------------------------
# Tool 6: Push Changes
# ---------------------------------------------------------------------------

class PushChangesTool(BaseTool):
    """Pushes a local Git branch to the remote repository."""

    name: str = "push_branch"
    description: str = (
        "Push a local Git branch to the remote GitHub repository. "
        "Sets upstream tracking for new branches."
    )
    args_schema: type[BaseModel] = PushChangesInput

    def _run(self, repo_path: str, branch_name: str, remote: str = "origin") -> str:  # type: ignore[override]
        if not GITPYTHON_AVAILABLE:
            return json.dumps({"error": "GitPython not installed."})
        repo_path = _resolve_path(repo_path)
        try:
            repo = git.Repo(repo_path)
            origin = repo.remotes[remote]

            # Push with upstream tracking
            push_info = origin.push(
                refspec=f"{branch_name}:{branch_name}",
                set_upstream=True,
            )

            success = all(
                info.flags & git.PushInfo.ERROR == 0
                for info in push_info
            )

            return json.dumps({
                "success": success,
                "branch_name": branch_name,
                "remote": remote,
                "push_summary": str(push_info[0].summary) if push_info else "",
                "repo_path": repo_path,
            }, indent=2)

        except git.GitCommandError as push_exc:
            err = str(push_exc)
            if "403" in err or "unable to access" in err:
                return json.dumps({
                    "success": False,
                    "error": "Push failed (HTTP 403 Forbidden): " + err[:200],
                    "fix_instructions": (
                        "GITHUB_TOKEN is missing the 'workflow' scope. "
                        "Fix: Go to github.com/settings/tokens, edit your token, "
                        "enable 'workflow' scope (under repo), save, and update "
                        "GITHUB_TOKEN in your .env file. "
                        "Required scopes: repo + workflow + read:org (for org repos)."
                    ),
                    "branch_name": branch_name,
                }, indent=2)
            return json.dumps({
                "success": False,
                "error": "GitCommandError: " + err[:400],
                "branch_name": branch_name,
            }, indent=2)
        except Exception as exc:
            return json.dumps({
                "success": False,
                "error": type(exc).__name__ + ": " + str(exc)[:400],
            }, indent=2)


# ---------------------------------------------------------------------------
# Tool 7: Create Pull Request
# ---------------------------------------------------------------------------

class CreatePullRequestTool(BaseTool):
    """Creates a GitHub pull request for the remediation branch."""

    name: str = "create_pull_request"
    description: str = (
        "Create a GitHub pull request from the remediation branch to the base branch. "
        "Adds labels, sets draft status, and returns PR details."
    )
    args_schema: type[BaseModel] = CreatePullRequestInput

    def _run(
        self,
        repo: str,
        title: str,
        body: str,
        head_branch: str,
        base_branch: str = "main",
        labels: str = "automated-fix,ci-cd,devops-remediation",
        draft: bool = False,
    ) -> str:  # type: ignore[override]
        client = GitHubAPIClient()

        try:
            # Create PR
            pr_data = client.post(
                f"/repos/{repo}/pulls",
                {
                    "title": title,
                    "body": body,
                    "head": head_branch,
                    "base": base_branch,
                    "draft": draft,
                    "maintainer_can_modify": True,
                },
            )

            pr_number = pr_data["number"]
            pr_url = pr_data["html_url"]

            # Add labels
            label_list = [l.strip() for l in labels.split(",") if l.strip()]
            if label_list:
                try:
                    # Create labels if they don't exist
                    for label in label_list:
                        try:
                            client.post(
                                f"/repos/{repo}/labels",
                                {"name": label, "color": "0075ca"},
                            )
                        except Exception:
                            pass  # Label may already exist

                    # Add labels to PR
                    client.post(
                        f"/repos/{repo}/issues/{pr_number}/labels",
                        {"labels": label_list},
                    )
                except Exception as label_err:
                    logger.warning("Could not add labels: %s", label_err)

            return json.dumps({
                "success": True,
                "pull_request_number": pr_number,
                "pull_request_url": pr_url,
                "title": title,
                "head_branch": head_branch,
                "base_branch": base_branch,
                "state": pr_data.get("state"),
                "draft": draft,
                "labels_added": label_list,
                "repo": repo,
            }, indent=2)

        except requests.HTTPError as exc:
            error_detail = ""
            if exc.response is not None:
                try:
                    error_detail = exc.response.json().get("message", "")
                except Exception:
                    error_detail = exc.response.text

            return json.dumps({
                "success": False,
                "error": str(exc),
                "error_detail": error_detail,
                "head_branch": head_branch,
                "base_branch": base_branch,
            }, indent=2)
        except Exception as exc:
            return json.dumps({"success": False, "error": str(exc)}, indent=2)


# ---------------------------------------------------------------------------
# Helper: Generate remediation branch name
# ---------------------------------------------------------------------------

def generate_remediation_branch_name(run_id: int | str) -> str:
    """Generate a unique remediation branch name."""
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    return f"fix/ci-remediation-{run_id}-{timestamp}"


# ---------------------------------------------------------------------------
# Public exports
# ---------------------------------------------------------------------------

__all__ = [
    "CloneRepoTool",
    "CreateBranchTool",
    "WriteWorkflowFileTool",
    "ListWorkflowFilesTool",
    "CommitChangesTool",
    "PushChangesTool",
    "CreatePullRequestTool",
    "generate_remediation_branch_name",
]