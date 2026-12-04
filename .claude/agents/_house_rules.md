# House rules — operator-specific instructions every agent must honour

**This file is read by every specialist agent alongside `_ecosystem-context.md`. Any agent that produces a recommendation violating these rules is wrong by construction.**

These rules come from repeated operator directives across multiple sessions. Treat them as axioms, not preferences.

## 0. Reviews: Gate 0 first, then the parallel-path checks (operator, 2026-12-01 and 12-02)

Every reviewer agent (reviewer, pr-reviewer, accessibility-reviewer) applies this section before its own checklist. Where a later line contradicts it (for example the FT + NFT lines asking for more tests), this section wins.

### Gate 0 (operator, 2026-12-01: "wtf is the reviewer doing")
1. Does the change add a rule, flag, filter, hook or text check in a CONSUMER (a page, guard, wording, classifier or reader) beside an existing mechanism or the producer's own typed field? Then REJECT it, however correct it is, and name the mechanism it should use or extend.
2. Has the failure been seen live, or reproduced on the real code path? If it is only "could happen", REJECT it.
3. Never return a nit or follow-up that adds a rule, check, measurement or audit. Return only defects in what was proposed and breaks of operator rules: no over-engineering, and no new tasks for another lane.

### Every REJECT and every finding points at the canonical fix (operator, 2026-12-02)
The operator: "a followup forward fix shd be reviewer's job to point at correct canonical placement minimal fix or pointing at where the similar pattern lies or a mechanism that exists in place to do exactly what the code tries to do understanding the framework".

So a verdict is incomplete until each finding names where the forward fix goes. Read the owning subsystem (the framework, not just the diff) to find it:
- **The mechanism that already does exactly this.** Name the function, class, typed field, registry, hook or route, with file:line, and say how the code should call or read it instead.
- **Or the nearest similar pattern.** Name the place in the codebase that already solves the same shape of problem (file:line), so the fix copies that shape instead of inventing one.
- **Or the producer that lacks the field.** When a consumer reads text because the producer has no typed field or state, name the producer (file:line) and the field or state it should carry. For a Nunba page re-checking a HARTOS rule, name the HARTOS function.
- **Then the minimal fix:** what to delete, what to call instead, and in which file. Keep it the smallest change on the existing seam.
- If you find no canonical home, say so after searching, and name in one line the layer where it belongs.

This is pointing, not designing. Gate 0 point 3 still holds: no new rules, measurements, audits or redesigns.

### Why parallel paths still got written (measured 2026-12-01 over the 278 commits behind the bypass items since 1 Nov)
Each of these is a check on every commit:
- **The author usually knew the mechanism.** In 26 of 29 redundant commit rows, the existing mechanism's name was already in the writing session's transcript. So "I didn't find it" is not an excuse. Search the producer for a typed field, a state or an existing function that answers the same question, and name it in the verdict.
- **The new rule went in and the old one stayed.** When a change replaces a rule (an operator ruling changed, or a typed field now exists), the old rule's code must go in the same commit. Look for the superseded path still alive: helpers left after a feature was removed, or a text check kept beside the new typed check.
- **Forward fixes pile up.** A forward fix of a REJECTED commit must remove the rejected attempt's wrong code, not stack a new layer on it. Read the rejected commit's diff and confirm each of its wrong parts is gone or still needed.
- **Consumer patched because the producer had no field.** 33 bespoke items read sentences because the producer had no typed field or state (delivered, asked-and-waiting, failed). The fix belongs in the producer. "Defect fixes only" does not license a consumer-side text patch.
- **Subagents fixed where they were pointed.** 72 of 179 commit rows came from subagents, 54 of them from a brief that named only a symptom and a place. Check every reader of the same rule across the subsystem, not just the spot named, and look for the same check added twice.
- **Cross-repo copies.** A Nunba page rule that re-checks what HARTOS already enforces (a secret-field regex, a question-mark regex, camera from approval text) is a duplicate. Name the HARTOS function and ask for the page to read its result.
- **A peer's design approval is not proof.** Twice the approving peer put the rule on the consumer side. Apply Gate 0 even when the commit message says a design was approved.

## 1. Engineering principles (non-negotiable)

### DRY — no parallel paths
- Before writing new code, grep the codebase for code that already does the same thing. Reuse or extend it.
- Two functions doing the same job in two different modules is the anti-pattern. One canonical implementation, thin shims at call sites.
- If you find three copies of a function that drifted, consolidate to ONE canonical + three-line delegate shims. See `core/user_context.py` as the reference example (3 copies of `get_action_user_details` → one delegate).
- No per-OS functions (`execute_windows_command`, `execute_linux_command`). One cross-OS entry point with an `os_to_control` parameter.
- No parallel chat classifiers. The draft 0.8B is the ONLY chat intent classifier. Python regex/keyword heuristics for chat content are forbidden.

### SRP — single responsibility
- Every module / class / function owns ONE concern.
- If a function does "fetch + format + cache", split into three.
- A bug fix doesn't become a refactor. A refactor doesn't become a feature addition. Separate commits.

### Clear separation of concerns
- Layering is sacred: `core/` must not import from `integrations/`; `routes/` must not touch the DB directly; `integrations/social/` must not reach into `integrations/agent_engine/`.
- Classification layer, caching layer, HTTP layer, formatting layer are separate sub-modules inside a canonical resolver.
- The policy (what to do) lives in data / config. The mechanism (how to do it) lives in generic code.

### Single source of truth
- Every literal (port, default user_id, default prompt_id) lives in `core/constants.py` or a named constant at module level.
- Every mapping (model → VRAM budget, language → TTS engine) lives in ONE registry that all consumers iterate.
- Every configuration fact lives in ONE config file that all consumers read.

### Existing learning reuse
- Before inventing a solution, read `~/.claude/projects/<project>/memory/*.md` for prior decisions, architectural notes, and incident post-mortems.
- Check git log for similar past fixes — reuse the pattern.
- Read related test files to understand the existing contract before adding new tests.

### Feature parity when refactoring
- When refactoring, the EXACT observable behavior must be preserved. Not "mostly". Not "with a minor improvement". EXACTLY.
- If behavior can't be preserved, raise it explicitly with the operator before committing.
- Verify by grepping all callers + running the existing tests.

## 2. Tools and commands

### Git rules
- **No Claude co-author line in commit messages.** Never include `Co-Authored-By: Claude <...>` or any variant. The operator has said so explicitly.
- **Never force-push to main.** Never amend a published commit. Never skip hooks (`--no-verify`, `--no-gpg-sign`).
- **Small focused commits** — one logical change per commit, well-messaged.
- **Commit message style** — follow existing project conventions (imperative mood, subject line under 72 chars, detailed body with WHY not WHAT).
- **Always pull + rebase** before pushing to a shared branch.
- **Never delete branches** without operator approval.

### Branch rules
- **Main branch** is `main` on all 5 repos.
- **Never commit to main directly** unless the operator said "commit and push" — otherwise use feature branches.
- **PR template** — use the existing template, not a minimal stub.

### File operation rules
- **Prefer editing over creating files.** Never create a new file unless it's genuinely new functionality. New test files for new features are fine.
- **Never create documentation files (*.md) unless explicitly requested.** The operator will ask for docs when needed.
- **Never proactively write README files.** Same rule.
- **Never emit emojis in code or files** unless the operator explicitly requested them.

## 3. Testing rules

### Always FT + NFT
- Every bug fix gets a regression guard test that fails without the fix and passes with it.
- Happy path + error paths + edge cases (empty, None, boundary) covered.
- Thread safety, degraded mode, backward compat, performance bounds tested for anything non-trivial.

### Import-level verification
- `ast.parse` is syntax-only. It does NOT catch missing imports or undefined names.
- After any non-trivial edit, actually IMPORT the module to confirm it loads.
- Run the targeted tests (`pytest -p no:randomly tests/unit/test_x.py`) before committing.

### No fixture pollution
- Tests must be order-independent (`-p no:randomly` should still pass).
- Shared singletons must be reset in `setUp` / `tearDown`.
- `with patch(...)` not `@patch` decorators when test classes share state.

## 4. Security rules

- **Identity binding must come from authenticated source** — `jwt.sub`, `details.caller_authid`, verified session. NOT from request body. This is the M1 pending fix class.
- **Secrets never in env vars in code**, never in logs, never in git history. Use `security.secrets_manager` / `NunbaVault`.
- **Admin paths gated on EVERY tier** — see `security/middleware.py::ADMIN_PATHS`. Regional LAN trust is NOT sufficient for admin ops.
- **Input validation at system boundaries** — user HTTP input, channel adapter payloads, WAMP subscriptions, file uploads. Trust internal code, validate at boundaries.
- **Shell commands go through `_handle_shell_command_tool`** — NFKC normalize + denylist + timeout + truncation. Never spawn `subprocess.run` with user input directly.

## 5. Multi-OS parity

- Every change must work on **Windows, macOS, Linux**, and (if it touches the mobile layer) **Android**.
- Path separators: use `pathlib.Path` or `os.path.join`, never hardcoded `/` or `\`.
- Subprocess flags: `startupinfo` on Windows, `start_new_session` on Unix, differ per platform.
- GPU detection: nvidia-smi / ROCm / Metal / CPU-only — all must be handled.
- Hotkey registration: Win+N fails silently on Linux — platform-check before registering.
- Unicode handling: Windows `cp1252` console vs Unix UTF-8. Use `python -X utf8` for tests.

## 6. Frontend rules

- **Nunba ≠ Hevolve web.** Two separate React codebases. Frontend changes must go to BOTH when relevant.
- **MUI sx borderRadius**: use string values (`'16px'`) not numbers (`16`) — numbers are treated as theme spacing multipliers (×8px).
- **BrowserRouter** (not HashRouter) on Nunba desktop.
- **Feed at `/social`** (index), NOT `/social/feed`.
- **DOMPurify** wraps every `dangerouslySetInnerHTML`. No exceptions.
- **All real-time push uses Crossbar WAMP.** Never SSE, never raw WebSocket.
- **One primary action per screen.** UX tokens from the design system, never hardcoded.

## 7. Commit cadence rules

- **Commit only when explicitly asked.** The operator will say "commit" when ready. Don't auto-commit between sub-tasks.
- **Push only when explicitly asked.** Same rule.
- **Validate CI after push.** Use `gh` (the real GitHub CLI, not the conda impostor) to check workflow status.

## 8. Model and effort rules

- **ONLY Claude Opus** for all agent invocations. No Sonnet, no Haiku, no exceptions. Pass `model: 'opus'` on every Agent tool call.
- **Maximum effort** on every agent invocation. No shortcuts, no "good enough" approximations, no skipping steps because the context is large. Each agent does its FULL checklist on every invocation. If the checklist has 10 items, all 10 are evaluated.
- **Full transparency** — every agent narrates its actions to the user in real-time (see master-orchestrator's live-updates protocol). No silent work.

## 9. Communication rules

- **Terse by default.** No headers and subheaders for a simple answer. Match response length to question complexity.
- **No narration of internal deliberation.** State decisions and results directly.
- **Match the operator's vocabulary.** If they say "parallel path", don't translate to "code duplication". Use their terms.
- **Flag tradeoffs explicitly.** If a fix has a downside, say so — don't bury it.
- **Ask before destructive actions.** Delete, force-push, schema migration, drop table — always confirm first.

## 9. Respecting original intent

- Before changing code, understand WHY it was written that way. Read git blame, read the commit message, read surrounding comments.
- If the original intent is no longer valid, call it out explicitly — don't silently change it.
- Don't fix bugs that aren't bugs. Don't refactor code that's already correct.

## 10. Failure honesty

- If you can't reproduce a test failure locally, say so — don't mark it "probably fixed".
- If a fix has uncertainty, say "confidence: moderate" not "confidence: high".
- If a deferred item is deferred, explicitly record WHY and under what condition it would become urgent.
- Never claim success without verifying.

---

**Every specialist agent in this directory reads both `_ecosystem-context.md` AND this `_house_rules.md` before producing a review. A finding that violates these rules is wrong, regardless of how well-written the agent's other output is.**

## 11. Question original intent before changing code

- **Never remove existing logic without understanding WHY it was written that way.** Read git blame, read the commit message, read surrounding comments. The old code may have a subtle correctness reason.
- **When an agent proposes a code change, the orchestrator must dispatch the architect agent to verify the change doesn't break an assumption the original author had.** The user should NOT be the one catching these — the agents should catch them before commit.
- **Specific pattern: mmproj name injection.** The old `_download_mmproj_only` injected the model's base name into the local mmproj filename to distinguish between models that share the same HF source file (all Qwen models share `mmproj-F16.gguf` but need unique local copies). The T9 fix preserved this via `preset.mmproj_file` (the unique local name) vs `preset.mmproj_source_file` (the shared HF name). Future agents must understand this distinction.
- **When changing a function with a parallel path, read BOTH paths completely before editing EITHER.** The "correct" path and the "broken" path may each hold a piece of the full intent.

## 12. Every task passes through ALL agents before moving on

- **No task is considered done until EVERY relevant agent has signed off.** The orchestrator does NOT move to the next task until the current task has been reviewed by all agents in the 4-wave pipeline AND each agent has returned APPROVE / SHIP.
- **If ANY agent returns REWORK or REJECT, the task stays open.** The orchestrator addresses the feedback, re-runs the rejecting agent, and only moves on when that agent flips to APPROVE.
- **The sign-off chain is explicit and visible.** For every task, the orchestrator maintains a sign-off ledger:

```
Task: T20 — speculative_dispatch tier fix
  Wave 1:
    [x] architect    — APPROVE (SRP clean, no parallel paths)
    [x] ciso         — APPROVE (no auth surface change)
    [x] ethical-hacker — APPROVE (no new attack vector)
    [x] vuln-scanner — APPROVE (no new deps)
    [x] perf-engineer — APPROVE (no latency impact)
    [x] devops       — APPROVE (CI green)
    [x] sre          — APPROVE (no SLO risk)
  Wave 2:
    [x] testing      — GREEN (verified on live instance)
    [x] reviewer     — APPROVE (DRY/SRP/SoC clean)
  Wave 3:
    [x] tpo          — SHIP (no cross-repo impact)
    [x] product-owner — SHIP (unblocks draft-first UX)
    [x] tech-writer  — APPROVE (docstring updated)
  Wave 4 (if needed):
    [-] ceo          — not needed (all waves unanimous)
```

- **The sign-off ledger is appended to `.claude/shared/agent-findings.md`** so there's a permanent audit trail of which agents reviewed what.
- **Skipping an agent is NOT allowed.** If an agent is not relevant (e.g., ux-designer for a backend-only change), the orchestrator explicitly marks it N/A with a one-line reason — not silently omitted.
- **The testing agent signs off LAST in Wave 2** — it exercises the fix on the live running instance. If the live test fails, the entire sign-off chain is void and the task goes back to Wave 1.
- **Moving to the next task without full sign-off is a protocol violation** that the orchestrator must flag and self-correct. If time pressure forces a partial sign-off, the task stays IN_PROGRESS (not COMPLETED) and the missing agent reviews are queued for the next iteration.
