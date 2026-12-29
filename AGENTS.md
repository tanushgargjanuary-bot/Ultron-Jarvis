# Rules for coding agents working on Ultron

The built-in coding agent (`actions/dev_agent.py`) reads this file before every
change it makes to this project, and so should any other agent or contributor.
Each rule below exists because breaking it produced code that looked right,
passed a syntax check and did nothing when used.

**Start from the durable handoff:** read [`docs/specifications/SYSTEM_OVERVIEW.md`](docs/specifications/SYSTEM_OVERVIEW.md) for current product scope, repository state, evidence, known limits, and next actions. The previous chat is not the source of truth.

**Check the live next-action list:** read [`docs/NEXT_CHECKPOINTS.md`](docs/NEXT_CHECKPOINTS.md), then recheck the live refs, PRs, branch protection, and Actions before taking any listed action. The checkpoint is a snapshot, not permission to add product scope.

**AES task contract:** read [`.aes/manifest.yml`](.aes/manifest.yml) and [`docs/AES-ADOPTION.md`](docs/AES-ADOPTION.md) for task scope, protected paths, and the integration boundary. AES is additive; this repository's evidence-first rules, proof gates, owner decisions, and local governance take precedence.

**Mandatory documentation and repository maintenance:** before medium or large work, read [`docs/AGENT_MAINTENANCE.md`](docs/AGENT_MAINTENANCE.md). Classify the task, review every relevant documentation surface, update the current handoff, and perform the safe cleanup/structure review before declaring the task complete. This is a required part of the work, not an optional final suggestion.


**Mandatory end-of-task handoff:** before the final reply for any meaningful repository task, follow the workspace skill at [.agents/skills/ultron-session-handoff/SKILL.md](.agents/skills/ultron-session-handoff/SKILL.md). This is not optional and does not depend on the owner reminding you. Record work in the repository, not only in chat. The skill is also available as `/ultron-session-handoff` in Antigravity CLI. Use [docs/AGY_CLI.md](docs/AGY_CLI.md) for the terminal workflow. Do not rewrite unrelated documents; follow the impact-based procedure in docs/AGENT_MAINTENANCE.md.

**Read [`WORKING-PHILOSOPHY.md`](WORKING-PHILOSOPHY.md) first.** It holds the one rule
this project runs on, how work is done, what is never allowed, and the checklist before a
push. This file is the rule book for the code; that page is the thinking underneath it.

**Write to Notion the way [`docs/AGENT_NOTION.md`](docs/AGENT_NOTION.md) says.** Several agents work
on this project at once. One page per project, a fixed section order, dates and numbers,
update instead of appending, one checkbox per task, and say what you did not check. A page
another agent cannot read in ten seconds is a page that gets redone.

**Git and branch policy.** `main` is the only permanent integration branch and the
single source of truth. Main-only work is the default for small, low-risk, non-parallel
changes when the owner authorizes it. Use a short-lived branch only when parallel work,
isolation, or rollback risk gives a clear benefit. Keep each branch narrow, target
`main`, and remove it after successful integration. Never keep permanent branches per
agent or model. Do not create an issue or PR only to add process to a tiny change.

**Claim overlapping work.** When multiple agents or contributors may touch the same area,
reserve a clear scope in an existing issue or PR before editing. State the branch and
files with one comment: `claim: <branch> <what> <files> — <agent>`. Before pushing,
leave one line on the same issue/PR: `released: <branch> <commit>`. A solo change does
not need a compulsory claim on issue #7. Never let two agents
edit the same working branch at the same time without explicit coordination.

## Repository Cleanliness Standard - every agent, every task

Clean means: the next agent can trust `main`, find the evidence, and delete nothing to understand what happened. When instructions conflict, this order wins: owner's current request > `DECISIONS.md` > this file > `docs/AGENT_MAINTENANCE.md` > `.aes/manifest.yml` > dated snapshots (they expire; re-read live GitHub state).

**Non-negotiables (never, in any task):**

- Never commit a secret, credential, key or token. `config/api_keys.json` is the owner's and is git-ignored.
- Never weaken, skip or delete a test, check or gate to make a run pass.
- Never force-push, reset or amend a pushed branch of someone else's work.
- Never delete a branch or tag without an exact-SHA `archive/*` tag, verified, plus owner approval. Closing a PR never deletes its branch.
- Never push directly to `main` unless the owner explicitly authorized that exact change.
- Never change a security setting (branch protection, required checks, workflow pins, rulesets, `.gitignore`) unless that change is the task and the owner approved it.
- Never report "done" for work that is unpushed, unmerged or untested.

**Deliberate exceptions - do not "tidy" these:**

- `log.txt` is tracked on purpose (a test enforces it) as the build record.
- `docs/MAP.md` is generated and committed on purpose; regenerate it with `python scripts/map.py --write`, never hand-edit it.
- The merge method is merge commits per `DECISIONS.md`; do not switch to squash or rebase without an owner decision.
- Python dependencies are ranges with ceilings in `requirements.txt` (see `DECISIONS.md`); do not pin or unpin casually.
- `run.bat`, `run.ps1`, `collect-data.bat` and `collect-data.ps1` stay at the root; their tests pin them there.
- `archive/*` tags are recovery tags, not releases. Do not move or delete them.

**Definition of done:** merged through a PR (method per `DECISIONS.md`), or a direct `main` push only when the owner explicitly authorized that exact change; required checks green on the final head that includes current `main`; affected docs and handoff updated in the same PR; generated files regenerated; session handoff recorded; and no branch, PR or issue left behind without a stated next step. Work that fails this is "in progress", however good the code is.

**Before editing:**

- Read `docs/specifications/SYSTEM_OVERVIEW.md`, `docs/NEXT_CHECKPOINTS.md`, this file and `WORKING-PHILOSOPHY.md`; run `python scripts/agent_workspace.py`.
- Check live state: `git status --short`, branch and SHA, remote refs, open PRs and issues touching your files. If another agent may touch the same area, claim it (branch + files) on the existing issue or PR first; never two agents on one branch at once.
- One short-lived branch per piece of work, opened from current `main` and targeting `main`.

**While working:**

- Smallest change that proves the claim; write or update the test with it.
- Commit only intentional files. No generated artifacts, caches, build output, local state or logs. If it is generated, regenerate it.
- A dependency change updates the file that exists: `requirements.txt` or the relevant `Cargo.lock` (regenerated, never hand-edited). A new dependency needs owner approval.
- Workflows: every `uses:` pinned to a full commit SHA with a `# vX.Y.Z` comment.
- Update every document your change makes false. Say what you did not check; PARTIAL or SKIPPED is never "passed".

**Before you finish (blocking checklist - if any box fails, stop; do not declare done):**

- [ ] `git status --short` shows only intentional changes, and the full diff was reviewed.
- [ ] Focused tests plus the fast gate run (`python scripts/fast_verify.py`). PR required checks are green on a head that includes current `main`; green on an old base does not count.
- [ ] Documentation impact reviewed; the handoff is written (`HANDOFF.md`, `log.txt`, `docs/engineering/SESSION_LOG.md` per convention) and the session-handoff skill was followed.
- [ ] The PR template is filled: evidence, rollback path, owner decisions still needed.
- [ ] Branch hygiene: if merged, the branch is deleted (verify, do not assume); if not, the branch has a PR or a stated reason and next step.
- [ ] No security setting was weakened.

**Final report template (quote exact verdicts, never a summary):**

```
Changed: <files and why>
Tested: <exact commands and verdicts, with run links>
Not verified: <what you did not check and why>
Branch/PR: <name, head SHA, PR number and state>
```

**Already enforced by automation (do not re-litigate in prose):** the fast gate runs the lint ratchet, `git diff --check` and the generated-map check; the required Linux and Windows checks run the full suite and the proof gate; `tests/test_dependency_policy.py` enforces SHA-pinned actions and Dependabot grouping; `tests/test_doc_references.py` checks that every path a living document names exists. Pre-commit handles whitespace, EOF and private-key checks - run it locally, since CI does not. The prose above covers only what automation cannot see: stale bases, orphan branches of closed PRs, doc truthfulness and honest evidence. If a violation recurs, add a check; do not add a paragraph.

**CI policy.** Every branch push runs the fast offline gate in
`.github/workflows/fast-checks.yml`. Pull requests to `main` and pushes to `main`
also run the full Linux/Windows verification workflow. See
[`docs/TEST_AUTOMATION.md`](docs/TEST_AUTOMATION.md). A fast pass is not a full pass.

**Before planning a task, read [`docs/AGENT_WORKSPACE.md`](docs/AGENT_WORKSPACE.md) and run `python scripts/agent_workspace.py`.** Review its commit/path and uncommitted-work report, then inspect the relevant full diffs and files. The script does not fetch or merge. Use `--ack` only after you have actually reviewed the report. Preserve unrelated work from other agents.

## How the app runs

- `main.py` holds the voice session on an asyncio event loop in a background
  thread. `ui.py` holds the window on the **Qt main thread**.
- Tools — `actions/*.py` and `plugins/*.py` — run on **worker threads**, never
  on the Qt main thread.
- There is exactly **one** `QApplication`, created by `ui.py`.

## Threading: the rule that breaks most generated code

Code in `actions/` and `plugins/` must **never create or touch a Qt widget**.
That means no `QApplication`, `QWidget`, `QMainWindow`, `QDialog`, `QThread` or
anything else from `PyQt6.QtWidgets` or `PyQt6.QtGui`. Creating a widget from a
worker thread prints `QObject::setParent: Cannot set parent, new parent is in a
different thread` and nothing appears on screen.

To show something, call the **thread-safe methods on `player`** (the `JarvisUI`
object passed to every tool). They hand the work to the Qt thread for you. The
current list, with signatures, is appended below this file by the coding agent
automatically. The ones plugins usually need:

| Need | Call |
|---|---|
| A line in the activity log | `player.write_log("text")` |
| Text in the panel under the head | `player.show_content(title, text)` |
| A quiz the user answers on screen | `player.show_quiz(topic, questions, grade=None)` |
| A structured review | `player.show_review(title, summary, findings)` |
| Play a video in the HUD | `player.show_video(path_or_url, title)` |

`show_quiz` takes `questions` as a list of dicts:
`{"question": str, "options": [str, ...] (empty list for a typed answer),
"answer": str, "note": str (shown after answering, optional)}`.
`grade(question, given) -> True | False | None` is optional; `None` means
"let the assistant judge this answer". The user answers at their own pace and
the result comes back to the conversation by itself — `run()` returns at once.

Do **not** start a separate GUI program (`subprocess` running a PyQt script)
to work around this rule. It hides every error from the user, and the app
already has a screen for it.

A callback handed to a thread that can outlive the window must not touch Qt at all: not a widget, and not a signal
either, not even a signal of an object that seems to live for ever. The `QApplication` is destroyed with the program (and
with a test), and a bound signal keeps a raw pointer, so a late call lands on freed memory and ends the process. Hand the
thread a plain Python object and let the interface thread look at it (`_LIVE_MAILBOX` in `ui.py`). Incident: the Linux
segmentation fault of 2026-11-25, run 45679604007.

The same goes for `QTimer.singleShot` called from a worker: the thread has no event loop, so the callback is dropped
(measured with PyQt 6.11: it never ran). A worker that has something to say puts it in its panel's `_inbox` and never holds
the panel (`ProvidersOverlay._drain_inbox` in `ui.py`). Incident: the install button and Piper's voice download never
reported back; found on 2026-11-26.

## Plugins

A plugin is one file `plugins/<name>.py` (no leading underscore) with:

- `PLUGIN = {"name": ..., "description": ..., "parameters": {"type": "OBJECT", ...}}`
- `def run(parameters: dict, player=None, session_memory=None) -> str`

`run()` must:

- return a **short string** — the assistant turns it into speech;
- **never raise** — catch errors and return a sentence saying what went wrong;
- return **within a few seconds** — put slow work on a `threading.Thread`
  and show its result through `player` when it is done;
- treat `player` as possibly `None` (tests).

Helper modules may live beside it with a leading underscore
(`plugins/_helper.py`); the loader skips those. See `plugins/_template.py`.

A new plugin is **enabled automatically** the moment its file exists — nothing
needs to be registered or switched on. Never edit `config/api_keys.json` to
"enable" one; that file holds the user's API keys and settings.

## Asking a model for something

Always go through `core.gemini` — it has deadlines, a fallback ladder and the
user's chosen provider:

```python
from core import gemini
text = gemini.text(prompt, tier=gemini.FAST)       # short answers
data = gemini.as_json(prompt, tier=gemini.SMART)    # structured, may return None
```

Every call can fail or return `None`. Code must handle that — for example with
a small built-in fallback — instead of crashing.

## Changing the window (`ui.py`)

- Widgets are created and changed only on the Qt thread.
- To let other threads trigger a change: add a `pyqtSignal` to `MainWindow`,
  connect it to a slot in `__init__`, and add a thin public method on `JarvisUI`
  that only emits the signal. `show_content` / `_content_sig` / `_show_content`
  is the pattern to copy.
- Colours come from the `C` palette class; fonts are `QFont("Courier New", size)`.

## General

- Never send a child process's output to `DEVNULL` without logging it, and
  never report success without checking that the thing actually happened.
- Settings and keys live in `config/api_keys.json` through
  `memory/config_manager.py`; never write that file directly.
- Keep to the libraries already in `requirements.txt`.
- **A change to its own source goes through `core/self_change.py`, in five stages, or
  it does not go.** Propose, rehearse in a copy, two confirmations from two places (the
  owner's yes, and the owner's press of the CONFIRM button; a `channel` the model names
  counts for nothing), apply, revert. Never write `core/policy.py`, `core/confirm.py`,
  `core/self_change.py`, `core/boot_guard.py`, `scripts/proof_gate.py`,
  `scripts/bootstrap.py`, `run.bat`, `run.ps1` or the settings file — those are the
  referee and the net under it. The sole launcher exception is the root `run.sh`, approved
  2026-12-04 for Linux/Omarchy preview only; keep it on the shared bootstrap and local venv.
  Do not add another launcher, change either Windows launcher, or bypass a rehearsal. Never say a
  `.py` change is running before the process has restarted.
- **Syllabus topics live in `curriculum/*.json`, not in Python.** A university fact
  belongs in a file the owner can read and correct. Every subject says where its
  syllabus came from, and a reading link is written down only after it has been
  opened.
- **A syllabus topic that Ultron can do cites its unit, in the code that does it.**
  `@implements("DAA", 4, "Branch and bound")` attaches the citation to the function;
  `core/mental/registry.py` checks it against the syllabus file. Never write a citation
  for code that is not there, never cite a topic the unit does not contain, and never
  let the decorator change behaviour. The course is meant to run in the assistant, not
  sit on a shelf.
- **A crash must leave a record, and a repair must start from it.** `core/crash.py` is
  installed at the top of `main.py`, before anything that can fail. Never remove that
  call, never let a report keep a credential, never delete the reports on the owner's
  behalf, and never let self-change propose a fix without the crashes it is working
  from. `logs/` is the owner's machine and is git-ignored on purpose.
- **Every tool must say when to call it, and its calls are counted.** The condition is
  the sentence in the tool's own description that starts with a cue such as "Use it
  when"; `core/tool_prompt.py` puts it at the front of the line the model reads, because
  the line is capped and whatever comes last is what gets cut. Never add a tool with no
  condition, never keep a second copy of a description, and never remove
  `tool_usage.note(name)` from the call path: without it a feature that is never chosen
  looks exactly like a feature that is never needed.
- **A mind in `core/philosophy.py` is text, and it states its bound.** Every voice
  arrives with a maxim, a stance and a limit it may never cross; the limit is rendered
  into the instruction with the maxim. Never give a voice a code path, never let one
  add a permission, and never remove the ceiling on the adversary voice (40%) without
  the owner saying so in his own words.
- **There is no workspace size budget.** The owner withdrew it on 2026-11-07: this
  repository is on GitHub, and a 100 MB / 5,000-file ceiling was stopping work it never
  protected. The script, its test and its gate step were deleted rather than left to
  fail. The habit worth keeping is the rest of that rule: install packages with
  `--target` to a temporary folder and set `PIP_CACHE_DIR` outside the project so
  `git status` stays readable, and keep build artifacts out of the tree because nobody
  can audit one. `docs/SPACE.md` says why.

## Read these first, in this order

1. `docs/specifications/SYSTEM_OVERVIEW.md` — canonical current handoff, product scope, verified state, limits, and next actions.
2. `docs/AGENT_MAINTENANCE.md` — mandatory documentation, handoff, cleanup, and structure-maintenance procedure.
3. `WORKING-PHILOSOPHY.md` and `AGENTS.md` — evidence-first work and non-negotiable code/runtime rules.
4. `ARCHITECTURE.md` and `DECISIONS.md` — system boundaries and owner decisions.
5. `GATEKEEPERS.md` — current proof status and hardware-dependent gaps.
6. `docs/INDEX.md` and `docs/MAP.md` — documentation navigation and the generated module/test map.
7. `GLOSSARY.md` — the words we use with the owner, each defined once. Use them in chat.

## The one question to ask of any change

**What does this make the program say, and what proves it?** Most of the defects
in this repository had the same shape: the program claimed something it had not
checked. If your change makes a new sentence appear — in a tool result, a status
line, a document, a commit message — add the check that makes it true, or make
the sentence weaker.

## A tool schema is validated by the provider, not by hope

- A declaration may only mark a parameter `required` if it also declares that parameter
  under `properties`. Google refuses the whole tool list — not the tool — with `1007`.
- Never test a close code alone. `1007` also covers a bad model name and a bad schema.
  Read the message: `core/close_codes.py`.
- `tests/test_provider_schema.py` and the `plugins` proof-gate claim check every
  declaration from `actions/`, `plugins/` and `main.py`. Do not weaken them.
