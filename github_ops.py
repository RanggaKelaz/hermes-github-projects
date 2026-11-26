"""GitHub CLI helpers for the Hermes GitHub Projects plugin."""

from __future__ import annotations

import re
import subprocess
import json
import secrets
from pathlib import Path
from typing import Callable


def check_gh_auth(run: Callable = subprocess.run) -> tuple[bool, str]:
    """Check GitHub CLI login without returning command output or credentials."""
    try:
        result = run(
            ["gh", "auth", "status"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return False, "GitHub CLI is unavailable or could not be checked. Run `gh auth login` in a terminal."

    if result.returncode == 0:
        return True, "GitHub CLI authentication is available."
    return False, "GitHub CLI is not authenticated. Run `gh auth login` in a terminal."


def resolve_project_dir(session_cwd: Path, project_path: str) -> Path:
    """Resolve an existing project directory strictly inside the session cwd."""
    root = Path(session_cwd).resolve(strict=True)
    relative = Path(project_path)
    if relative.is_absolute() or not project_path.strip() or ".." in relative.parts:
        raise ValueError("project_path must be a relative child of the session workspace")

    candidate = root
    for part in relative.parts:
        candidate = candidate / part
        if candidate.is_symlink():
            raise ValueError("project_path must not contain symlinks")

    try:
        project = candidate.resolve(strict=True)
    except (FileNotFoundError, OSError, RuntimeError) as exc:
        raise ValueError("project_path must name an existing directory") from exc

    if project == root or root not in project.parents or not project.is_dir():
        raise ValueError("project_path must be a child directory inside the session workspace")
    return project


def repo_slug(project_name: str) -> str:
    """Normalize a project name into a safe GitHub repository slug."""
    slug = re.sub(r"[^a-z0-9]+", "-", project_name.strip().lower()).strip("-")
    if not slug or len(slug) > 80:
        raise ValueError("project_name must normalize to 1–80 lowercase letters, numbers, or hyphens")
    return slug


def project_repo_name(project_name: str) -> str:
    return f"hermes-{repo_slug(project_name)}"


_SECRET_FILE_NAMES = {"credentials.json", "secrets.json", "id_rsa", "id_ed25519"}
_MAX_GITHUB_FILE_SIZE = 100 * 1024 * 1024


class OperationError(RuntimeError):
    pass


def _run(run: Callable, args: list[str], timeout: int = 60):
    try:
        return run(args, capture_output=True, text=True, timeout=timeout, check=False)
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError) as exc:
        raise OperationError("Required command was unavailable or timed out.") from exc


def preflight_project(project_dir: Path) -> None:
    """Reject risky project contents and repositories with an existing remote."""
    project = Path(project_dir).resolve(strict=True)
    if not project.is_dir():
        raise ValueError("Project path must be a directory.")
    if not any(project.iterdir()):
        raise ValueError("Cannot publish an empty project directory.")

    if (project / ".git").exists():
        raise ValueError("Existing Git metadata is refused to avoid publishing old commit history.")

    unsafe: list[str] = []
    oversized: list[str] = []
    empty_dirs: list[str] = []
    for item in project.rglob("*"):
        if item.name == ".git":
            unsafe.append(str(item.relative_to(project)))
            continue
        if item.is_symlink():
            unsafe.append(str(item.relative_to(project)))
            continue
        if item.is_dir():
            try:
                if not any(item.iterdir()):
                    empty_dirs.append(str(item.relative_to(project)))
            except OSError as exc:
                raise ValueError("Could not inspect project directories safely.") from exc
            continue
        if not item.is_file():
            continue
        name = item.name.lower()
        if (
            name == ".env"
            or name.startswith(".env.")
            or name in _SECRET_FILE_NAMES
            or name.endswith((".pem", ".key", ".p12", ".pfx"))
        ):
            unsafe.append(str(item.relative_to(project)))
        try:
            if item.stat().st_size > _MAX_GITHUB_FILE_SIZE:
                oversized.append(str(item.relative_to(project)))
        except OSError as exc:
            raise ValueError("Could not read project file metadata safely.") from exc

    if unsafe:
        display = ", ".join(unsafe[:5])
        raise ValueError(f"Refusing to publish symlinks or common secret files: {display}")
    if oversized:
        display = ", ".join(oversized[:5])
        raise ValueError(f"GitHub rejects files larger than 100 MiB: {display}")
    if empty_dirs:
        display = ", ".join(empty_dirs[:5])
        raise ValueError(f"GitHub cannot preserve empty directories; add a placeholder file: {display}")


def _state_file(state_dir: Path | None) -> Path:
    if state_dir is None:
        from plugins.plugin_storage import plugin_data_dir

        state_dir = plugin_data_dir("hermes-github-projects")
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    return state_dir / "pending-cleanups.json"


def _load_pending(state_path: Path) -> dict:
    try:
        return json.loads(state_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, json.JSONDecodeError) as exc:
        raise OperationError("Cleanup state is unreadable; refusing to overwrite it.") from exc


def _save_pending(state_path: Path, pending: dict) -> None:
    import os
    import tempfile

    fd, temp_name = tempfile.mkstemp(prefix="pending-", suffix=".json", dir=state_path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(pending, stream, indent=2, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temp_name, 0o600)
        os.replace(temp_name, state_path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)


def _git(run: Callable, project: Path, *args: str, timeout: int = 120):
    return _run(run, ["git", "-C", str(project), *args], timeout=timeout)


def _checked_git(run: Callable, project: Path, *args: str, timeout: int = 120) -> str:
    result = _git(run, project, *args, timeout=timeout)
    if result.returncode != 0:
        raise OperationError("Git operation failed; local files were kept.")
    return (result.stdout or "").strip()


def _verified_github_url(url: str, owner: str, repo: str) -> bool:
    from urllib.parse import urlsplit

    parsed = urlsplit(url.strip())
    return (
        parsed.scheme == "https"
        and parsed.netloc.lower() == "github.com"
        and parsed.path.rstrip("/") == f"/{owner}/{repo}"
        and not parsed.query
        and not parsed.fragment
    )


def publish_project(
    session_cwd: Path,
    project_path: str,
    project_name: str,
    run: Callable = subprocess.run,
    state_dir: Path | None = None,
) -> dict:
    """Create and verify a private GitHub repo; never delete the local project."""
    ok, message = check_gh_auth(run=run)
    if not ok:
        return {"success": False, "error": message}

    try:
        project = resolve_project_dir(session_cwd, project_path)
        preflight_project(project)
        repo = project_repo_name(project_name)
        user_result = _run(run, ["gh", "api", "user", "--jq", ".login"], timeout=20)
        if user_result.returncode != 0:
            return {"success": False, "error": "Could not identify the authenticated GitHub account."}
        owner = (user_result.stdout or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9-]{1,39}", owner) or owner.startswith("-") or owner.endswith("-"):
            return {"success": False, "error": "GitHub returned an invalid account name."}

        create = _run(
            run,
            ["gh", "repo", "create", f"{owner}/{repo}", "--private", "--description", "Project archived by Hermes"],
            timeout=90,
        )
        if create.returncode != 0:
            return {"success": False, "error": "Could not create the private repo (it may already exist or auth may lack permission). Local files were kept."}

        view = _run(run, ["gh", "repo", "view", f"{owner}/{repo}", "--json", "url", "--jq", ".url"], timeout=30)
        repo_url = (view.stdout or "").strip()
        if view.returncode != 0 or not _verified_github_url(repo_url, owner, repo):
            return {"success": False, "error": "Repo was created, but its GitHub URL could not be verified. Local files were kept."}

        if not (project / ".git").exists():
            _checked_git(run, project, "init", "--initial-branch=main")
        branch = _checked_git(run, project, "branch", "--show-current")
        if branch != "main":
            raise OperationError("Only a fresh main branch is supported; local files were kept.")

        for key, default in (("user.name", "Hermes Agent"), ("user.email", "hermes-agent@users.noreply.github.com")):
            config = _git(run, project, "config", "--get", key)
            if config.returncode != 0:
                _checked_git(run, project, "config", "--local", key, default)

        _checked_git(run, project, "add", "--all")
        status = _git(
            run,
            project,
            "status",
            "--porcelain",
            "--ignored=traditional",
            "--untracked-files=all",
        )
        if status.returncode != 0:
            raise OperationError("Could not inspect ignored project files; local files were kept.")
        ignored = [line for line in (status.stdout or "").splitlines() if line.startswith("!!")]
        if ignored:
            raise OperationError("Git is ignoring project files; refusing to omit them from the upload.")

        head = _git(run, project, "rev-parse", "--verify", "HEAD")
        if head.returncode != 0:
            _checked_git(run, project, "commit", "-m", "Initial project upload")
        else:
            staged = _git(run, project, "diff", "--cached", "--quiet")
            if staged.returncode == 1:
                _checked_git(run, project, "commit", "-m", "Update project archive")
            elif staged.returncode != 0:
                raise OperationError("Could not inspect staged files; local files were kept.")

        commit = _checked_git(run, project, "rev-parse", "HEAD")
        if not re.fullmatch(r"[0-9a-fA-F]{40,64}", commit):
            raise OperationError("Git returned an invalid commit id; local files were kept.")

        remote = repo_url + ".git"
        _checked_git(run, project, "remote", "add", "origin", remote)
        _checked_git(run, project, "push", "--set-upstream", "origin", branch, timeout=180)
        pushed = _checked_git(run, project, "ls-remote", "origin", f"refs/heads/{branch}", timeout=30)
        fields = pushed.split()
        if len(fields) < 2 or fields[0] != commit or fields[1] != f"refs/heads/{branch}":
            raise OperationError("GitHub push could not be verified; local files were kept.")

        confirmation = secrets.token_urlsafe(16)
        state_path = _state_file(state_dir)
        pending = _load_pending(state_path)
        pending[confirmation] = {
            "workspace": str(Path(session_cwd).resolve()),
            "project": str(project),
            "repo_url": repo_url,
            "remote_url": remote,
            "commit": commit,
            "branch": branch,
        }
        _save_pending(state_path, pending)
        return {
            "success": True,
            "repo_url": repo_url,
            "commit": commit,
            "cleanup_confirmation": confirmation,
            "message": "Upload verified. Local files remain until the user runs /project-cleanup with this confirmation.",
        }
    except (ValueError, OperationError, OSError) as exc:
        return {"success": False, "error": str(exc)}


def cleanup_published_project(
    confirmation: str,
    session_cwd: Path,
    run: Callable = subprocess.run,
    state_dir: Path | None = None,
) -> str:
    """Delete one recorded project only after an explicit one-time confirmation."""
    try:
        if not confirmation or len(confirmation) > 64 or not re.fullmatch(r"[A-Za-z0-9_-]+", confirmation):
            return "Cleanup confirmation is invalid. No files were deleted."
        state_path = _state_file(state_dir)
        pending = _load_pending(state_path)
        if not isinstance(pending, dict):
            return "Cleanup state is invalid. No files were deleted."
        record = pending.get(confirmation)
        if not isinstance(record, dict):
            return "Cleanup confirmation was not found or was already used. No files were deleted."

        workspace_value = record.get("workspace")
        project_value = record.get("project")
        if not isinstance(workspace_value, str) or not workspace_value or not isinstance(project_value, str) or not project_value:
            return "Cleanup state has invalid paths. No files were deleted."

        root = Path(session_cwd).resolve(strict=True)
        recorded_root = Path(workspace_value).resolve(strict=True)
        if root != recorded_root:
            return "Active workspace does not match the published project. No files were deleted."

        raw_project = Path(project_value)
        if raw_project.is_symlink():
            return "Recorded project is a symlink. No files were deleted."
        recorded_project = raw_project.resolve(strict=True)
        if recorded_project == root or root not in recorded_project.parents:
            return "Recorded project is outside the active workspace. No files were deleted."
        if not recorded_project.is_dir() or recorded_project.is_symlink():
            return "Recorded project folder is missing or unsafe. No files were deleted."

        expected_remote = str(record.get("remote_url", ""))
        repo_url = str(record.get("repo_url", ""))
        if not expected_remote.endswith(".git") or expected_remote != repo_url + ".git":
            return "Saved repository details are invalid. No files were deleted."
        from urllib.parse import urlsplit

        parsed_remote = urlsplit(expected_remote)
        parsed_repo = urlsplit(repo_url)
        if (
            parsed_remote.scheme != "https"
            or parsed_remote.netloc.lower() != "github.com"
            or parsed_repo.query
            or parsed_repo.fragment
            or not re.fullmatch(r"/[A-Za-z0-9-]+/hermes-[a-z0-9-]+", parsed_repo.path)
        ):
            return "Saved remote is not a verified GitHub HTTPS URL. No files were deleted."

        remote = _git(run, recorded_project, "config", "--get", "remote.origin.url")
        head = _git(run, recorded_project, "rev-parse", "HEAD")
        current_branch = _git(run, recorded_project, "branch", "--show-current")
        status = _git(
            run,
            recorded_project,
            "status",
            "--porcelain",
            "--ignored=traditional",
            "--untracked-files=all",
        )
        branch = str(record.get("branch", ""))
        commit = str(record.get("commit", ""))
        if branch != "main" or not re.fullmatch(r"[0-9a-fA-F]{40,64}", commit):
            return "Saved branch or commit details are invalid. No files were deleted."
        pushed = _git(run, recorded_project, "ls-remote", "origin", f"refs/heads/{branch}", timeout=30)
        if (
            remote.returncode != 0
            or (remote.stdout or "").strip() != expected_remote
            or head.returncode != 0
            or (head.stdout or "").strip() != commit
            or current_branch.returncode != 0
            or (current_branch.stdout or "").strip() != branch
            or status.returncode != 0
            or (status.stdout or "").strip()
            or pushed.returncode != 0
            or pushed.stdout.split()[:2] != [commit, f"refs/heads/{branch}"]
        ):
            return "Remote, commit, or working tree verification failed. No files were deleted."

        if raw_project.is_symlink():
            return "Project folder changed during verification. No files were deleted."
        current_project = raw_project.resolve(strict=True)
        if current_project != recorded_project or not current_project.is_dir():
            return "Project folder changed during verification. No files were deleted."

        import shutil

        shutil.rmtree(current_project)
        del pending[confirmation]
        _save_pending(state_path, pending)
        return f"Deleted local project folder. The verified copy remains at {repo_url}; GitHub history was not deleted."
    except (OSError, OperationError, RuntimeError, ValueError) as exc:
        return f"Cleanup failed safely: {exc}. No additional files were intentionally removed."
