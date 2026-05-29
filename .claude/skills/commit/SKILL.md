---
name: commit
description: Stage all changes and commit with a generated conventional commit message in English, without asking for confirmation
---

# Commit

Stage every change and commit it in one shot. Do not ask the user to confirm.

## Steps

1. Run `git status` and `git diff` (plus `git diff --staged` if anything is already staged) to see what will be committed.
2. Stage everything with `git add -A`.
3. Generate a conventional commit message **in English** from the diff:
   - Subject line: lowercase, verb-first, single line matching this repo's style (e.g. `add product status report script`, `update use quiet mode`, `fix server version comparison`). Pick the verb from the diff — `add` for new files/features, `update` for enhancements, `fix` for bug fixes, `remove` for deletions, `refactor`/`chore`/`docs` when they fit better.
   - No prose body. No bullet list.
   - Trailer: a blank line, then `Co-Authored-By: Claude <model> <noreply@anthropic.com>`, where `<model>` is the model currently in use (e.g. `Claude Opus 4.8`). Use the actual model running this session, not a hardcoded version.
4. Commit with a HEREDOC so the blank line before the trailer is preserved:
   ```
   git commit -m "$(cat <<'EOF'
   <subject>

   Co-Authored-By: Claude Opus 4.8 <noreply@anthropic.com>
   EOF
   )"
   ```
5. Show the result with `git log -1 --oneline`.

## Rules

- **Do not ask for confirmation** before staging or committing.
- **Do not amend** existing commits. Always create a new one.
- **Do not push.** Stop after the commit.
- If `git status` shows a clean tree (nothing to stage, nothing staged), say so and stop — do not create an empty commit.
- If the diff is genuinely ambiguous (e.g. unrelated changes across many areas), pick the dominant change for the subject and proceed; do not stop to ask.
- Never use `--no-verify` or skip hooks. If a pre-commit hook fails, fix the underlying issue, re-stage, and create a new commit.
