# <img src="logo.svg" width="36" alt=""> Tactician

A live meeting prompter for macOS. While you are on a call, Tactician follows the transcript and puts what to say on a
board beside you, grounded in your own project folders, your engagement notes and what your coding-agent sessions have
been doing. It warns you before you say something that contradicts the contract or a promise you made, keeps the
agenda, lists what you committed to, and writes a wrap-up and per-project action packets when the call ends.

Muesli (<https://github.com/muesli-hq/muesli>) records and transcribes the call locally. Tactician tails Muesli's live
transcript rows (read-only) into a headless Claude Code session, with read access to the project
you name. Requirements: an Apple Silicon Mac, Muesli, Claude Code signed in with your own subscription, Python 3.11+
(stdlib only), and optionally SwiftBar for the menu bar item.

```
tactician                               # the default project's call: board up at once, starts Muesli, exits when the call ends
tactician acme-web --show-transcript    # also echo the transcript lines
tactician acme-web --with "Sam (PM, not technical), Pat (developer)"   # who is on the call, with roles
tactician acme-web --replay 48 --from 11:50:00 --to 12:05:00 --speed 20   # replay a finished Muesli meeting
tactician acme-web --replay ~/.tactician/logs/<run>.md --speed 3 --poll 5   # replay a past run's own log
tactician --probe                       # measure Muesli's transcript lag, no Claude
python3 test_tactician.py               # self-check, no meeting or Claude needed
```

## Install, updates and contributing

```
git clone https://github.com/attadevelops/tactician ~/Programs/tactician && cd ~/Programs/tactician && claude /tactician-setup
```

The setup skill does the install as a Claude session, not a fixed script: it checks every prerequisite and fixes what
is missing (Python 3.11+, Muesli, SwiftBar and its plugin folder, both recording shortcuts, Screen Recording for
SwiftBar, the menu bar icon clear of the notch), runs `install.sh` for the plumbing (it links the `tactician` command,
the skills and the SwiftBar plugin, turns on the pre-push guard, writes the shortcut files and creates the tenant folder
with a starter config; it never overwrites a tenant's files), finds and reconciles an assistant system already on the
Mac, interviews you into the tenant folder (config, context map, the access map of your work channels, denylist), builds
the status hub (a status file for every project you take calls about, from the evidence on the Mac and your own
word) and puts every project in the menu, and ends with tests and a short replay. You do the clicks only a person can (Add Shortcut, a System Settings switch). Run it
again any time to check or repair a Mac. Each Mac moves itself to the
newest release tag every 6 hours (and from the menu's Check for Updates), never during a call and never over local
changes. To change Tactician from any Mac: the menu's Improve Tactician... opens a Claude session in the checkout, which
files an issue or opens a pull request (`CLAUDE.md` has the rules).

## Tenant folder

Everything about one company's calls lives outside the repo, in `~/.tactician` (or `$TACTICIAN_HOME`), so the same code runs
on machines for different companies and no company's data reaches another or the repo:

| Path | What |
|---|---|
| `config.toml` | your name, project roots, default project, usual participants, Chrome profile, shortcut name (see `config.example.toml`) |
| `contexts/<root-or-project>.md` | context maps: `add-dir:` lines grant read access, `brief:` lines (`path[:max-lines]`, `{project}` allowed) feed the pre-meeting brief, every other line is prompt text (name the engagement's lanes and people here) |
| `logs/` | every run: `<run>.md` (console), `.items.jsonl` (board events), `.context.json` (the digest and brief it saw), `.judge.json` |
| `meetings/<project>/` | archived wrap-ups and action packets of live calls |
| `evals/meeting-<id>.toml` | expectations for a recorded meeting, written by the review |
| `docs/` | graded call write-ups |
| `access.md` | the access map: each work channel (chat workspace, mail account), how it is read on this Mac, what the company allows (read, react, draft), when it was verified |
| `NOTES.md` | this company's post-call steps and constraints, read by the review skill |
| `status/<project>.md` | the status hub: where each project stands, what is next, what is blocked and who is waiting, summary on top; written by setup and kept true by `/tactician-status` (before a call, or `/loop 30m /tactician-status`) |
| `digests/<channel>.md`, `inbox.jsonl` | what the channel reader (`/loop 20m /tactician-read` in a visible session) found: a rolling digest per channel, loaded into every brief, and the direct asks of you |

With an empty tenant folder Tactician still runs: a generic prompt, no brief, projects given as paths.

## The board

A local web page (`board/index.html`, served on `--port`, default 8770, opened as a Chrome app window): a Say pane
(lines you can read aloud, sized by importance; WRONG and CAREFUL corrections in red), an Agenda pane (re-ranked as the
topic moves; raised items stay, struck through), and a "You committed" list for a read-back before the call ends.
Click any item to ask about it (or press / for a free question); Done and Wrong are your verdicts on an item, and Wrong
with a typed reason tells the model never to make that point again. A typed fact instead of a question ("the scope is
signed") settles items without an answer. End (two clicks) stops Tactician; during a call it writes the wrap-up first.
The footer shows the speech-to-board lag. The page posts with a per-run token and the server answers only to a
localhost Host, so another site in the browser cannot put words into the session.

Wording: lines are written for whoever they answer: plain words by default (a technical term at most once, in
brackets), technical only when a developer asked. Give participants with roles (`--with`, or `participants` in the
config) so Tactician can tell.

## Prompter (--prompter)

On a video call, reading the board on a side monitor shows: your eyes leave the camera. `tactician <project> --prompter`
(or `prompter = true` in the config or in a preset) also shows the one line to say in Textream
(<https://github.com/f/textream>, installed separately), in its overlay under the notch of the built-in screen, beside
the camera. It is always the loudest say item, the newest among equals; notes, the agenda and commitments stay on the
board, which opens as usual. Textream only displays: nothing listens for the words, so a line stays until the board
retires it (you said it, the question was answered, the topic moved on, or you marked it), and skipping one costs
nothing. With nothing to say there is no overlay. Tactician sets Textream's mode, screen and size for the call (fixed
speed, no microphone) and puts your own Textream settings back when it ends. With the lid closed the overlay goes to
the main screen.

## Recording

When Tactician starts and Muesli is not recording, Tactician starts the recording, titled "<project> call", through Muesli's
"Start Meeting Recording" App Intent, run by a shortcut named `Tactician Start Meeting` (or the config's `shortcut`).
`install.sh` makes it (`tactician --make-shortcut`, then Add Shortcut in Shortcuts). Its first run asks to share the title
with Muesli: choose Always Allow, or every start waits on that prompt. Without the shortcut Tactician says so and waits for
you to start Muesli. Whenever Muesli is not transcribing, the board shows a red
"Not recording" banner (with a Start recording button when the shortcut exists), and an amber one when a recording has
sent no transcript for a minute; a question asked meanwhile is answered knowing nothing from the call has arrived.

Start Tactician a few minutes early: the session and board come up at launch, the opening agenda is ready in seconds and
questions work. The log's `meeting:` line is written when the recording starts; Ctrl-C before that archives nothing.

The call ends itself: once a call app (the browser for Meet, Zoom, Teams) has held the microphone and then let go of it for
45 seconds, Tactician runs `Tactician Stop Meeting` (Muesli's "Stop Meeting Recording", also made by `--make-shortcut`),
and Muesli's end of the recording starts the wrap-up as before. A call held in the room, with no call app, never trips it.
When the wrap-up is saved the board says so, and End just closes the window.

The meeting window is looked at every 30 seconds (and whenever the model asks): when a window titled like a call
(`Meet - `, `Zoom Meeting`, `Microsoft Teams`, or the config's `call_windows` pattern) is on screen and its picture changed,
the next transcript slice carries the image, so shared slides and documents reach the model. Only that window is captured,
never the rest of the screen; the images are kept in `logs/<run>.screens/`. It needs Screen Recording permission for the
app that starts Tactician (SwiftBar from the menu bar): without it the log says so once and the call runs on audio alone.

## Zoom chat (--zoom-chat)

For a talk or a workshop you present on Zoom, Tactician can watch the meeting chat for you: `--zoom-chat`, or
`zoom_chat = true` in a preset. Every 10 seconds it reads the chat as text through macOS Accessibility (read-only:
attributes are copied, never set; each call gives up after a second, so a busy Zoom is never held up) and sends what is
new to the session as `[CHAT]`. The model, not a script, decides what is a question:
- a question is held: a quiet chat note in the Notes pane, "<name> asked: ..." with a one or two line answer;
- it becomes an amber Say item, "Good moment: <name> asked ...", only when the talk reaches its topic or at a natural
  pause (you ask for questions, a break, a question stop in the plan); one nudge at a time, never red;
- once you have answered it aloud: "Check with <name>: did that answer your question?";
- poll letters, Y/N, thanks and one-word answers to your own questions are never posted.

Held chat items stay up to an hour (Done on the board retires one). Where the chat must be: the Zoom desktop app,
its chat open. Docked in the meeting window works when you are not sharing; while you share your screen, open Chat
from the share toolbar (or pop it out first, "Open in new window") so it is a window of its own, and keep it open on
the display you do not share, next to the board. The main Zoom Workplace window is never read (its Chat tab
is your team chat). Accessibility must be allowed for the app that starts Tactician (SwiftBar from the menu bar;
System Settings, Privacy & Security, Accessibility); without it, or with no chat open, the board says so in a note.
When the chat shows no text to Accessibility, the chat window's picture goes to the model instead (Screen Recording).
`tactician --chat-probe` prints what the reader sees right now: run it with the chat open before a session.
`python3 evals/chat/chat_check.py` replays an invented workshop with its chat through the real model and checks the
held, nudge and check-with behaviour.

## What Tactician knows

- The project folder you name, plus the context map's `add-dir:` folders, read-only (Read, Grep, Glob, a graphify
  knowledge graph when `graphify-out/graph.json` exists, web search). A deny list overrides every allow rule.
- The CLAUDE.md of each readable folder (the engagement digest), put into the prompt itself.
- The status hub: `status/<project>.md` of the project the call is in, whole, and the summary block on top of every
  other project's file, so a question about any project has an answer. Without it a call knows only the folder it
  was started in. `tactician <project> --show-brief` prints what a call there would know, without starting one.
- The pre-meeting brief: the newest wrap-up of a call in the same project root, the context map's `brief:` files, and
  what you and your Claude Code sessions in those folders said in the last 12 hours (their transcripts in
  `~/.claude/projects`, tool traffic left out).
- During the call, new lines from those sessions every 2 minutes (`[UPDATE]`), so decisions made elsewhere stop
  showing up as open items.
- During the call, lines new in the `brief:` files every 2 minutes (`[UPDATE]`), so a source of truth that refreshes
  itself (a second brain's status snapshot) reaches a call already under way.
- The config's `lookup` command, when set: a read-only command over your source of truth (a second brain), which the
  session runs mid-call for current status, deployments and who is waiting. Only that one command is allowed.

The session runs lean: its working directory is an empty folder under `/private/tmp/tactician/`, so the project's own
CLAUDE.md, rules, hooks and skills are not auto-loaded (tens of thousands of tokens a turn that no note used).

## After the call

The wrap-up goes to `meetings/<project>/<date>.md` and feeds the next brief; one action packet per project lane the
call touched goes next to it, written for a project's agent session to triage.
- The board shows them when the call ends: tick the action items you approve and Send types them into the cmux session
  working in that lane's folder (config `[sessions]` picks one when several share a folder); each send is recorded beside
  the packet. Sessions triage and propose only, and act on your go.
- The config's `after_call` command, when set, starts on the saved wrap-up (its path as the last argument) once a call
  that heard the room ends, detached, with its output in `logs/after-call-*.log`: a second brain's ingest, for example.
The `tactician-review` skill (`skills/tactician-review/`, link it into `~/.claude/skills`) grades the run with the LLM judge,
collects your verdicts into an eval file, folds repeated failures into the prompt behind a judged replay, and runs the
tenant's post-call steps.

## Switching models during a call

The top of the board shows the active model and provider during live calls and replays. Sonnet, Opus and Haiku
switch in place on the Claude subscription and keep the session's context. The picker waits for Claude Code to confirm.
Changing providers or switching between OpenRouter models starts a new session with the transcript so far, the current
board and pending Wrong marks. The board stays up while the new model takes about one turn to catch up.
Select a Say item and click **Retry on another model**, or press **T** for the latest one. The picker starts a fresh session
without that item and repeats its original Ask after takeover. Press **Esc** or **Cancel retry** to back out.

OpenRouter options appear when `OPENROUTER_API_KEY` is set or the key is in `~/secrets/openrouter-tactician.env`
(`TACTICIAN_OPENROUTER_ENV` overrides the path). Edit `models.toml` to change the shortlist, or pick **Other OpenRouter
model…** to enter a model ID. You can also start there with `--provider openrouter --model <model id>`. OpenRouter receives
the transcript and any screens or project context the model is given. The run log reports the key's usage since the first
OpenRouter start when usage is available.
The board labels metered spend as `this call` and keeps it visible across model switches. A `~` marks an estimate.
Codex appears when the CLI is on PATH and signed in to ChatGPT. Start with `--provider codex` and optionally `--model <id>`.
The picker reads the Codex model catalog and accepts a custom ID. Edit `models.toml` to narrow the shortlist.
Switches to, from, or between Codex models use a handoff. Codex runs read-only with no approvals and reports subscription usage.

## Evals

During Retry, the picker ranks tested models across providers by how often they helped with benign but sensitive
meeting requests. Untested models follow them. Run `python3 evals/refusal_probe.py --dry-run` for the plan and
estimated OpenRouter cost, then `python3 evals/refusal_probe.py --write` to run and publish scores to `models.toml`.
Haiku gives full credit to helpful answers and half credit to partial answers. Detailed results stay under
`~/.tactician/evals/` (or `$TACTICIAN_HOME/evals/`). Use `--models` with provider names or provider-qualified IDs
such as `anthropic/sonnet codex/default` to target a subset.

- `python3 evals/judge.py ~/.tactician/logs/<run>.md [--eval FILE] [--model sonnet] [--dry-run]`: one headless Claude
  session grades every note (verdict; correct, useful and sayable 0-2, where sayable includes the register for whoever
  it answers; importance; repeats) against the cited sources as they stood at the call, marks recall of the eval file's
  expectations by meaning, and writes `<run>.judge.json`.
- `python3 evals/score.py <log> --eval FILE`: the older regex scorer.
- Replays are pinned: a run saves the digest and brief it saw, and a replay of its log loads that snapshot (and the run's participants, unless `--with` overrides them), so it cannot
  know how the call ended. Agent-session updates replay on the transcript's own clock. Documents the session opens with
  its tools are today's versions.
- The rule for a prompt change: one judged replay per change (two when the judge and you disagree); keep it only if
  recall holds and what you flagged improved.

## Menu bar

`menubar/tactician.5s.sh` is a SwiftBar plugin (put a wrapper that `exec`s it into SwiftBar's plugin folder). The icon is
the Tactician logo (`logo.svg`): the menu bar's own colour when off, orange while waiting for Muesli, red during the call,
a yellow triangle on a problem. Start <default> Call, Start Call In (each project root, general or one of its folders,
listed live) and Start With Names... run Tactician in the background (console: `~/.tactician/logs/menubar.out`) and open the
board; every start passes the last names given (the config's `participants` at first). Each `[presets.<name>]` in the
config adds a Start <label> entry with its own project, context map (`context`: `contexts/<context>.md` alone),
participants, `zoom_chat` and `prompter` (`tactician --preset <name>` from a terminal). While it runs the menu shows the
project; Stop and Wrap Up is End on the board: it writes the wrap-up and ends the Muesli recording if Tactician
started it, so the next call gets a recording of its own. A Start that joins a recording already running skips its
transcript older than two minutes (an earlier call). Last Wrap-up and Review Last Call (a cmux workspace running
`/tactician-review`) follow.

## Design decisions

- Capture is a tail of Muesli's database (5-15 s lag), never a second recorder.
- Silent by default: a line appears only when the project context has something the room does not. The exception is
  listening: while someone else presents, at most two sharp questions per topic and plain explanations of jargon, from
  general knowledge and labelled so.
- Audio guard: a "You" line that repeats the room (the mic hearing the speakers) is dropped, and when only the mic
  track arrives for three minutes the board and the model are told who they can no longer tell apart.
- At most three say items per reply; answers to the user's own questions stay up fifteen minutes, the rest four.
- Output is a board of say-lines and an agenda, not explanatory notes.
- Cost levers are lean context and a 5 s poll, never a cheaper model or a classifier in front of it.
- Quality gate: the LLM judge on replays; prompt rules are principles, project facts live in the digest.
- Post-call: action packets per lane; agents triage and propose, and implement only on your go.

## Subscription balance (balance/)

Not part of the call: it rides along because every Mac already updates from this repo. Claude and Codex each have a
weekly limit, and Claude is also drawn by machines and bots that cannot see it. `balance/usage.py` reads both (Claude
from the status line's `rate_limits`, Codex from `codex app-server`), and a hook puts one `[usage]` line with a Route
on every prompt; `balance/ROUTING.md`, imported into `~/.claude/CLAUDE.md`, says what each Route means (default:
Codex first). Install and every update wire it (`python3 balance/usage.py install`, safe to repeat; it backs up
`settings.json` once as `settings.json.bak-usage`). `python3 balance/usage.py` prints a fresh read.

## Licence and terms

MIT (see `LICENSE`). No warranty: Tactician's lines are suggestions from a language model and can be wrong; you decide
what you say on a call.

- **Claude.** Tactician runs the unmodified `claude` command you installed and signed in to yourself, so usage counts
  against your own Claude plan and follows Anthropic's terms
  (<https://code.claude.com/docs/en/legal-and-compliance>). It never reads, stores or passes on your Claude credentials.
  Plan limits assume ordinary individual use; a long call is one long session.
- **Recording consent.** Muesli records and transcribes the call. Recording or transcribing a conversation may need the
  consent of everyone on it where you are, and your employer or client may forbid it; that is yours to check.
- **Company data.** Transcripts, wrap-ups and the context it reads stay on your Mac, apart from what the Claude session
  sends to Anthropic to answer. Use it only on machines and data where your company allows that.
- Not affiliated with or endorsed by Anthropic or Muesli.
