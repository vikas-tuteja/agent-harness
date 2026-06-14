# Two-folder model: dedicate this `-private` folder to the friend's GitHub repo

## Goal
Make this `-private` folder the **single, dedicated working copy** for
`github.com/vikas-tuteja/agent-harness`. Push branch `harness-on-acr-v0.1`,
open a PR Vikas reviews, and set up the reverse flow (fetch + review his PRs
locally). The Siemens GitLab working copy stays in its own folder, untouched.

## Facts established this session
- This `-private` folder is **a copy of the Siemens repo**, not a fresh clone of
  the friend's repo: `origin` → Siemens GitLab, branch `feat/otel-observability`,
  carries 15 otel commits + Siemens provenance in history.
- Friend repo `vikas-tuteja/agent-harness` is **public**; default branch `develop`;
  `master` and `develop` both at `5108371` (history unrelated to ours).
- `gh` CLI is **not installed**.
- You confirmed the content is **non-confidential / OK to publish**.

---

## ⚠️ Step 0 — Location (decide before anything else)
This folder lives **inside** `OneDrive - Siemens Energy\...`. That root syncs to
Siemens-controlled cloud storage. A "private" GitHub folder that lives here still
uploads its contents to Siemens OneDrive — defeating the separation.

**Recommended:** move this folder out of OneDrive before proceeding, e.g.
`C:\dev\agent-harness-private\`. Everything below works the same from the new path.

If you keep it here, understand the contents still sync to Siemens OneDrive.

---

## Step 1 — Install GitHub CLI (`gh`)
Elevated PowerShell (Run as Administrator):
```
choco install gh -y
```
No admin? Standalone MSI from https://github.com/cli/cli/releases/latest
(`gh_*_windows_amd64.msi`), run it, reopen terminal.

Verify:
```
gh --version
```

## Step 2 — Authenticate `gh`
```
gh auth login
```
GitHub.com → HTTPS → Login with a web browser. Paste the one-time code.
```
gh auth status
```
> Need push access to `vikas-tuteja/agent-harness` (Vikas adds you as collaborator),
> or use the **Fork variant** at the end.

## Step 3 — Sever Siemens, point this folder at GitHub only
This is what makes the two-folder model real: this clone gets **exactly one**
remote (GitHub). No accidental Siemens push possible from here.
```
git remote remove origin                  # drop Siemens GitLab
git remote add origin https://github.com/vikas-tuteja/agent-harness.git
git remote -v                             # expect ONLY github, named origin
git fetch origin
```

## Step 4 — Give this folder a clean history (drop Siemens provenance)
Current history has 15 otel commits + Siemens lineage. For a clean import, replace
history with a single orphan snapshot of the current files.
```
git checkout --orphan harness-base        # new branch, no parent history
git rm -r --cached . >/dev/null 2>&1       # unstage everything (files stay on disk)
git commit --allow-empty -m "chore: initialize harness-on-acr base"
git push -u origin harness-base
```
Base = empty seed commit → PR diff will be your whole import, clean.

## Step 5 — Decide what files to import
Untracked docs in the tree (`docs/plans/*.md`, `docs/agentse-with-ac.drawio`,
preview png) — include if they're real project docs. **Skip the stray backup**
`docs/.$agentse-with-ac.drawio.bkp` (delete it; don't import).

## Step 6 — Build & push `harness-on-acr-v0.1`
```
git checkout -b harness-on-acr-v0.1 harness-base
git add -A                                 # snapshot current working tree
git reset -- "docs/.\$agentse-with-ac.drawio.bkp"   # exclude stray backup
git status                                 # SANITY-CHECK file list before commit
git commit -m "feat: import agent harness (ACR v0.1)"
git push -u origin harness-on-acr-v0.1
```

## Step 7 — Open the PR
```
gh pr create \
  --repo vikas-tuteja/agent-harness \
  --base harness-base \
  --head harness-on-acr-v0.1 \
  --title "Agent harness — ACR v0.1" \
  --body "Initial import of the agent harness for review. Base is an empty seed branch so the diff is the full import."
```
Send Vikas the printed PR URL. (Browser fallback: "Compare & pull request" banner,
set base = `harness-base`.)

---

## Reverse direction — review Vikas's changes locally
When Vikas pushes a branch / opens a PR:
```
git fetch origin
gh pr list --repo vikas-tuteja/agent-harness
gh pr checkout <PR-number>        # check out his branch locally
# ...run / test it...
gh pr review <PR-number> --approve   # or --comment / --request-changes
```
Without the PR command:
```
git fetch origin
git checkout -b review/<his-branch> origin/<his-branch>
```

## Fork variant (only if no push access)
```
gh repo fork vikas-tuteja/agent-harness --clone=false --remote=false
git remote set-url origin https://github.com/<your-gh-user>/agent-harness.git
# Steps 4–6 against your fork, then:
gh pr create --repo vikas-tuteja/agent-harness --base develop \
  --head <your-gh-user>:harness-on-acr-v0.1 --title "..." --body "..."
```

---

## Verification checklist
1. `gh --version` + `gh auth status` → installed + logged in.
2. `git remote -v` → **only** `origin` → GitHub (no Siemens remote in this folder).
3. GitHub shows branches `harness-base` and `harness-on-acr-v0.1`.
4. PR opens with a clean file-addition diff (not "unrelated histories").
5. `git fetch origin` + `gh pr list` work (reverse flow).
6. **Secret scan before merge** — confirm no `.env`, credentials, internal Siemens
   URLs/account IDs rode along in the import.
