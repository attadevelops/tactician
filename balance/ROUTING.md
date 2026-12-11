# Subscription balance: route work by remaining weekly usage (non-negotiable)

Claude and Codex are two subscriptions paid as one budget, each with a weekly limit. The weekly limit is the one
that runs out. Claude is also used by other machines, bots and claude.ai that never see these numbers, so Codex
takes delegable work first and keeps taking it until it is clearly the more stretched of the two.

Each prompt carries a `[usage]` line (from `balance/usage.py` in the tactician checkout; run `usage.py` for a fresh
read). Follow its Route:

- **CODEX-FIRST** (the default): send every piece of work that can run on its own to Codex, not to a Claude
  subagent. That covers implementing from a clear brief, diagnosing a bug, code review and audits, refactors,
  tests, sweeps through a repo, research, and first drafts. Run it in the background with
  `codex exec -C <dir> "<self-contained brief>"` (or the `codex:codex-rescue` agent where that plugin is
  installed) and verify what comes back. Claude keeps orchestration, the conversation with the user, judgment
  calls, final wording of anything client-bound, and work that needs tools only Claude has here (MCP connectors,
  the browser extension, Telegram).
- **CLAUDE LOW** (added to the line when Claude is at 80% or on pace to run out before it resets): no Claude
  subagents at all; hand Codex even mid-size edits, keep main-thread turns short, and say so once to the user.
- **NORMAL**: Codex is the stretched one; use the usual order (local models, Codex, Sonnet or Haiku subagents,
  the strongest model last).
- **CLAUDE**: Codex is nearly spent this week; keep work on Claude, and pin cheap models on subagents.
- **CLAUDE-ONLY**: no Codex reading on this machine, or the last one is over a day old (a reading that old counts as missing); usual order, and tell the user once if Codex should be set up or has stopped answering.

Never spend Codex rate-limit reset credits, purchased credits or paid overage on your own; those are the user's call.
