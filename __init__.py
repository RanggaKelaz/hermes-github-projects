"""Hermes plugin entry point."""

import json
from pathlib import Path


PUBLISH_SCHEMA = {
    "name": "publish_project",
    "description": (
        "Publish a completed project created for the user's GitHub Projects workflow to a new private "
        "hermes-<project-name> repository. Use the dedicated project child folder, never the workspace root "
        "or unrelated files. Call after project creation; deletion is a separate user command."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "project_path": {
                "type": "string",
                "description": "Relative child folder inside the active session workspace.",
            },
            "project_name": {
                "type": "string",
                "description": "Short project name used to form the hermes-<slug> repo name.",
            },
        },
        "required": ["project_path", "project_name"],
        "additionalProperties": False,
    },
}


def register(ctx):
    def publish_handler(args, **kwargs):
        del kwargs
        try:
            from agent.runtime_cwd import resolve_agent_cwd
            from .github_ops import publish_project

            result = publish_project(
                Path(resolve_agent_cwd()),
                args.get("project_path", ""),
                args.get("project_name", ""),
            )
        except Exception as exc:
            result = {"success": False, "error": str(exc)}
        return json.dumps(result)

    def ranztoken_command(raw_args: str, **kwargs) -> str:
        del kwargs
        if raw_args.strip():
            return "Do not paste a token here; slash commands can be stored in chat history. Run `gh auth login` in a terminal, then `/ranztoken` to check status."
        from .github_ops import check_gh_auth

        ok, message = check_gh_auth()
        return message if ok else f"{message} I do not receive or store your token."

    def cleanup_command(raw_args: str, **kwargs) -> str:
        del kwargs
        confirmation = raw_args.strip()
        if not confirmation or len(confirmation.split()) != 1:
            return "Usage: /project-cleanup <one-time-confirmation> — run this only after checking the repository URL and uploaded files."
        from agent.runtime_cwd import resolve_agent_cwd
        from .github_ops import cleanup_published_project

        return cleanup_published_project(confirmation, Path(resolve_agent_cwd()))

    ctx.register_tool(
        name="publish_project",
        toolset="github_projects",
        schema=PUBLISH_SCHEMA,
        handler=publish_handler,
    )
    ctx.register_command(
        "ranztoken",
        handler=ranztoken_command,
        description="Check GitHub CLI login status; never accepts tokens in chat",
    )
    ctx.register_command(
        "project-cleanup",
        handler=cleanup_command,
        description="Delete a locally published project after explicit confirmation",
    )
