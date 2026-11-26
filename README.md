# Hermes GitHub Projects

A standalone Hermes plugin that publishes one project folder per private GitHub repository. It uses your existing `gh` CLI login; it never accepts a GitHub token in chat.

## Install

Recommended:

```bash
hermes plugins install RanggaKelaz/hermes-github-projects --enable
```

From a downloaded source folder, install manually:

```bash
mkdir -p ~/.hermes/plugins/hermes-github-projects
cp -R /path/to/hermes-github-projects/. ~/.hermes/plugins/hermes-github-projects/
hermes plugins enable hermes-github-projects
```

Restart or reload plugins if your Hermes session does not discover it immediately.

## Authenticate safely

```bash
gh auth login
gh auth setup-git
```

Then run `/ranztoken` in Hermes. It reports login status only. If GitHub CLI login is present but Git push still fails, rerun `gh auth setup-git`. **Do not pass a token to `/ranztoken` or paste one into chat.** A token previously pasted into a conversation should be revoked and replaced.

## Publish a project

1. Create project output in a dedicated child folder of the active Hermes session workspace (for example `projects/telegram-bot/`).
2. Ask Hermes to publish that folder to GitHub. The `publish_project` tool creates a private repo named `hermes-<project-name>`, commits/pushes the folder, and verifies the remote commit.
3. Review the returned private repo URL and files. Local files are retained until you explicitly run the returned one-time confirmation:

```text
/project-cleanup <one-time-confirmation>
```

Cleanup only works from the same active workspace, for the exact verified remote and unchanged local commit. It is a normal filesystem deletion—not a forensic secure erase—and does not remove the remote repository or its history.

## Safety behavior and limits

- Only relative project paths inside the active session workspace are accepted; the workspace root itself is never publishable.
- Existing Git metadata/remotes, symlinks, `.env*`, common private-key/credential filenames, and files over 100 MiB are refused.
- Git-ignored files are refused rather than silently omitted from the upload; empty directories need a placeholder file (Git stores files, not empty directories).
- Repositories are private by default. A failed or unverifiable upload never returns a cleanup confirmation and never deletes local files.
- GitHub keeps uploaded copies and history after local cleanup. Review sensitive project contents before publishing.
- Requires `gh` and `git` installed and a GitHub account authorized to create private repositories.

## Local validation

```bash
python -m unittest discover -s tests -v
hermes plugins doctor . --ci
```
