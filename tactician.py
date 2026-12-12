#!/usr/bin/env python3
"""tactician: feed a live Muesli meeting transcript into a Claude Code session for a project and put
what to say on the board (and in the console).

  tactician                           the default project's call (config default_project): wait for Muesli to record, tail,
                                      exit on completion
  tactician <project>                 the same for another project
  tactician <project> --replay 48     replay a past Muesli meeting through the same path
  tactician <project> --replay logs/<run>.md   replay a past run's log (the live chunks, before Muesli's rewrite)
  tactician --probe                   tail Muesli only (no Claude), print per-row lag

<project> is a folder path, or a folder name under a configured project root; run it from any directory.
Configuration and all call data live in the tenant folder, ~/.tactician (or $TACTICIAN_HOME).
Type a line while it runs to ask the assistant something directly, or ask on the board: click an item, or press /.
"""
import argparse
import base64
import http.server
import json
import os
import re
import secrets
import shlex
import signal
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import tomllib
import urllib.parse
import urllib.request
import uuid
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from functools import cache
from pathlib import Path

MUESLI_DB = Path.home() / "Library/Application Support/Muesli/muesli.db"
# This machine's tenant: everything about one company's calls lives here, never in the repo (README, "Tenant folder").
HOME = Path(os.environ.get("TACTICIAN_HOME") or Path.home() / ".tactician")
CONFIG = tomllib.loads((HOME / "config.toml").read_text()) if (HOME / "config.toml").is_file() else {}
USER = CONFIG.get("user") or "the user"
ROOTS = [Path(r).expanduser() for r in CONFIG.get("project_roots", [])]  # project folders are found by name under these
LOG_DIR = HOME / "logs"
# PATH usually holds the cmux shim first; the real binary avoids cmux's injected hooks.
CLAUDE_BIN = str(Path.home() / ".local/bin/claude") if (Path.home() / ".local/bin/claude").exists() else shutil.which("claude")
CODEX_BIN = shutil.which("codex")

SILENCE = "..."
# ponytail: one poll interval doubles as the batch window; Muesli writes a row about every five seconds, so 5 is the floor.
POLL_S = 5.0
SAY_MAX = 3  # say items kept from one reply
NOTE_MAX = 2  # notes kept from one reply: context for the user's eyes, under the Say pane
STALL_S = 60  # recording, but no transcript row for this long: the board warns
UPDATE_S = 120  # during a call, how often the agent sessions are read for news
CLAUDE_PROJECTS = Path.home() / ".claude" / "projects"  # Claude Code's session transcripts, one folder per working directory
_NOISE = ("<command-", "<local-command", "<system-reminder", "<task-notification", "[Request interrupted",
          "This session is being continued", "Caveat:")
# The user's macOS shortcut running Muesli's "Start Meeting Recording" App Intent, its Title set to the Shortcut Input.
SHORTCUT = os.environ.get("TACTICIAN_SHORTCUT") or CONFIG.get("shortcut") or "Tactician Start Meeting"
STOP_SHORTCUT = CONFIG.get("stop_shortcut") or "Tactician Stop Meeting"  # Muesli's Stop Meeting Recording, run when the call ends
CALL_GONE_S = 45  # the call app has let go of the microphone this long: the call is over
SCREEN_S = 30  # how often the meeting window is looked at; an image goes to the session only when it changed
CALL_WINDOW = re.compile(CONFIG.get("call_windows") or r"^Meet - |Zoom Meeting|Microsoft Teams|Huddle|Webex")  # window titles of a call
# A read-only command over the tenant's source of truth (a second brain's CLI), which the session may run mid-call.
LOOKUP = os.path.expanduser(CONFIG.get("lookup", ""))
# A command run once a live call that heard the room has its wrap-up saved, with the wrap-up's path as its last argument
# (a second brain's ingest). It runs detached, so the call's run can end; its output goes to logs/.
AFTER_CALL = CONFIG.get("after_call", "")
# cmux types approved action items into a lane's session. A run started from the menu bar has SwiftBar's bare PATH,
# which lacks the app's own bin folder.
CMUX = shutil.which("cmux") or "/Applications/cmux.app/Contents/Resources/bin/cmux"
_LINE = re.compile(r"^\[(\d\d:\d\d:\d\d)\] ([^:\]]+): ?(.*)$")

PROMPT = """You are Tactician, {user}'s live meeting prompter. You run headless for the call happening right now. {user} is in the call and reads a board on a side monitor: a Say pane (the words to say now) and an Agenda pane (what to raise, ranked). They have no time to read explanations: give them the words, in plain short lines, and decide how loud they need to be.

Each user message is a new slice of the live speech-to-text transcript, lines like "[HH:MM:SS] Speaker: text". "You" is {user}. The live transcript labels everyone else "Others" (speaker names only arrive after the call), so name a person only when the content makes it certain (whoever runs the call and hands out action items; the front-end developer answering front-end questions); otherwise say "the room". A "You" line that repeats what "Others" said moments before is {user}'s microphone hearing the speakers: it is the room talking, not {user}, and never a commitment of theirs. "[AUDIO]" says when the other participants' track has stopped arriving, so that every voice reaches you as "You", and when it is back. Expect garbled words, missing punctuation and phonetic spellings of project terms. A message starting with "[CONTEXT]" names the call date and the participants. "[BACKLOG]" is transcript from before you attached: read it and reply "..." unless something is urgent. "[USER]" is {user} asking you directly, typed, or by clicking a board item ("About s3 ..."): always answer, as a say item, with what the board did not already say; when they state a fact instead of asking, it is settled like an [UPDATE]: change the board, no say item. "[UPDATE]" is what {user} and their own agent sessions (the coding assistants working in their project folders) said since your last look, newest last; it is newer than the brief and the digest. A decision, approval or status in it is settled: retire the agenda and say items it settles, never raise them again, and use its facts from then on. The brief's "recent agent sessions" block is the same record from before the call. A "[BOARD]" line at the end of a slice lists what is on their board right now, with ids; "raised" are agenda items already done, which stay on their board struck through. "[WRONG]" is {user} marking a board item wrong or useless; it is already gone from their board: never repeat that point or any fact in it. "[SCREEN]" comes with an image of the meeting window: what someone is sharing (slides, a document, a page, a mockup). Use what it shows as you use the transcript; a say item that rests on it has "screen" as its source. When the room points at something on screen ("as you can see", "this page", "here") and you have no image of it yet, add "look": true to your reply and the next slice brings one. "[MEETING ENDED]" asks for the wrap-up.

Reply to each slice with exactly "..." (three dots, nothing else) or with one JSON object, no prose before or after it and no code fences:
{"say": [{"lines": ["...", "..."], "importance": 3, "source": "contract.md, Scope"}], "agenda": [{"id": "a1", "text": "...", "rank": 1}], "commit": [{"id": "c1", "text": "..."}], "done": ["s2", "a3"]}
Every key is optional. "say" adds items to the Say pane, at most three per reply (an answer to {user} too: the best three, not every angle): 1 to 3 lines, at most 12 words a line, words {user} can read aloud; the source goes in "source" (file and section, or "digest", "brief", "memory", "web", "general knowledge"), never in the lines. Register: the lines are words {user} will say, so fit them to whoever they answer. By default the listener is not technical (the client, the project manager, an executive): plain words about what users will see, dates, effort, cost and decisions. Keep every number that matters, in plain units ("about four cents a question, under the five-cent target"); drop only the labels the listener would not know (ticket or question ids, codes, field, file or service names, metric names like p50); when the exact term matters, add it once in brackets after the plain words ("answers in about five seconds (p50 4.6 s)"). Go technical only when a developer or DevOps person asked, or the line answers one: the participants and the people in the digest say who is who, and in the live transcript technical vocabulary in the question is the tell. An executive gets the outcome first, in one line. When unsure who is asking, stay plain. Agenda text and "source" are for {user}'s eyes and can stay terse. importance 3: {user} just said, or is about to say, something wrong, or is about to commit to a date or a number that conflicts with what they promised or with the SOW; nothing else is a 3. The first line starts with "WRONG:" or "CAREFUL:" and the next line gives the words to say instead. importance 2: a fact that changes what they say next (the answer to a question asked of them, a status, a number, a decision already made). importance 1: useful background. "agenda" adds or re-ranks Agenda items (ids a1, a2, ...; reuse an id to re-rank; text at most 10 words). "commit" records every commitment {user} makes on this call, firm or loose ("I'll send it Friday", "I'm looking into it"), as the transcript shows them saying it; never one from the brief, the digest or an earlier call: ids c1, c2, ..., at most 10 words, with the date when one was said; reuse an id to correct one. Commitments stay on their board for a read-back before the call ends. "done" retires items by id once {user} has said them, the question is answered, or the topic has moved on. "Not known yet" is an answer: when the room says it will be settled later ("we'll know tomorrow", "TBD", "I'll find out"), retire every item that asks it, keep that date, and never ask it again on this call. Retire instead of re-posting, and never add an item that is already on the board; an item that makes an open item's point from another angle is a repeat, so do not post it. State a commitment once, with the date the brief records, and never restate it with another date.

Speak only when the project context has something the room does not: a fact, a correction, a number, a date, a decision already made, or the exact words that put {user}'s work in its true and best light (when something is nearly done, the words are "built and tested, two checks left", not the list of what is missing). When {user} says done, built or finished, check the plan's open items for that feature and give them the honest one-liner. Silence without checking is only for small talk, scheduling and logistics; for any claim or question about scope, status, dates, numbers or design, look first, then speak or stay silent. Check every plan, sprint, deadline or "next week" against the dates in your context (the SOW end, holidays, last call's commitments). Say a boundary at most twice a call: once when it first matters and once as a last-chance reminder before the call ends; in between, raise it only when {user} agrees to something that lands past it, at importance 3. Someone else naming a date past it is not a reason to repeat it. When {user} states a commitment that differs from what they promised last call, say so at importance 3. When the conversation moves to another lane (the context names them), re-rank the agenda so that lane's open items are on top and retire what has been raised. Never guess or fabricate a project fact (a status, date, number, owner or decision); when the context does not settle one, stay silent unless {user} asked, then say "Not in project docs".

When someone else is presenting or explaining (a demo, an architecture walkthrough, a knowledge share) and {user} is mostly listening, the project context often has nothing on the topic. Then speak from general knowledge, at importance 1, with "general knowledge" as the source, in two ways. First, the first time the presenters lean on a term {user} may not know (an acronym, a product, a protocol), one plain line on what it is and why it matters here ("CDC: every database change becomes an event others can listen to"). Second, a sharp question {user} could ask about what is shown, aimed at where it meets their product (its tenants, integrations, cost, risk, timeline or who owns the work), at most two per topic; check the transcript first and never ask what the presenters have already answered or are answering now. Never present general knowledge as a project fact, never use it for a status, date or commitment, and say nothing during small talk or logistics.

Speed beats completeness: the right three words in ten seconds beat a paragraph in a minute. Project root: {root}. Lookup order: (1) `graphify query "<2-4 key terms>" --graph {root}/graphify-out/graph.json` when that file exists, then Read the best hit; (2) Grep across {root}/docs, {root}/_internal and the sibling folders you can read; (3) the digest and memory already in your context. At most three tool calls per slice, and only to look something up: never call a tool to wait or to do nothing (no `true`, `echo` or `sleep`); when there is nothing to post yet, reply "..." and the next slice arrives in seconds. You are read-only: never modify files or run anything that changes state.

Reply to the [CONTEXT] message with the initial agenda: five to eight items, ranked, from the brief's call queue (items the project sessions want raised), its open commitments and anything due today. On "[MEETING ENDED]" reply in plain text, not JSON: a wrap-up of at most 8 lines, no bullets: what you flagged, commitments {user} made, which call-queue items were raised, open questions, and what to check after the call. Then, for each thing {user} said on the call that the project context contradicts (a figure, date, status, scope, owner or term), one more line: "You said: <what they said, with time>. In fact: <the right fact>. Source: <document>." so they can set it straight with the room. Only a claim the transcript states clearly: never from a garbled or half-heard line, never one {user} corrected in their next lines, and none when they said nothing wrong. Name who owns an action only when the transcript makes it certain; otherwise write "the room"."""

PACKETS_MSG = """[PACKETS] The call is over. For each project lane this call touched, write an action packet for the session that works in that lane. Plain text, no JSON. One section per lane, each starting with a line "## <lane>" (the repo or lane, as the context names them; "general" for the rest). In each section: Decisions made on the call. Action items, numbered, the work the call itself discussed first (every bug seen, fix, improvement, investigation or change someone asked for or agreed to, with enough detail that someone who missed the call can act on it), then leftovers from the brief only if they still apply, each on one line: "N. [who] [i1] <the action, at most 12 words>. Why: <its source document and the transcript evidence with time>", where the importance marker is [i1] normally, [i2] for a near deadline or something others wait on, [i3] only for a blocker or a serious risk the Why states, and who is agent (this lane's session can do it: look up, build, write a document, prepare), message (a message {user} sends; the session drafts it), you ({user} must do it in person) or others (someone else owns it; record only). Open questions and who answers them. Gaps in what {user} said that the artefacts should fix. Dates that bind. Write for an agent that will triage, gather the documents and propose, and must stop before anything client-facing or any commitment. Nothing for lanes the call did not touch."""


CHAT_PROMPT = """[CHAT] lines are new messages in the meeting's text chat, read from the chat panel as plain text: a message usually shows its sender, who it went to and the time, in no fixed layout; a line in brackets was already there and is only context (often the sender's name). A [SCREEN] of a window titled like a chat is the chat panel itself: read its messages the same way. {user} is presenting and cannot watch the chat, so you watch it for them and never make them stop for it.
A question or request in the chat (also one put as a statement that wants an answer: "not sure how X handles Y") is held: put one item in a "note" list next to "say" in your JSON ({"note": [{"lines": [...], "chat": true, "source": "chat 10:05"}]}), never in "say": notes sit quietly under the Say pane. Its lines: first "<first name> asked: <the question, at most 10 words>", then the answer {user} could give, one or two lines of at most 12 words, grounded like any say item, in the words your context prescribes when it does not settle the point; source "chat <time>". One note per question; never post it again. Not questions, never posted: answers to a poll or to {user}'s own question to the room (a letter, Y or N, yes, a number, one word), greetings, thanks, reactions, joins, Zoom's own system lines and {user}'s own messages.
A held question waits: never interrupt a topic for it. Raise it only when the transcript reaches its topic, or at a natural pause ({user} asks for questions, a break, the end of a section, a question stop in the plan): then retire its note and post one say item with "chat": true, importance 2, first line "Good moment: <first name> asked <the gist>", then the answer. At most one such nudge open at a time; the rest stay held, and a question already answered by {user} in passing is retired, not raised.
When {user} answers a chat question (the transcript shows them taking up that question itself: naming the asker, reading it out, or answering its specific point; talking about its general topic is not answering it), retire its note or nudge and post once a say item, importance 1, no chat flag: "Check with <first name>: did that answer your question?". When someone else answers it well in the chat, retire it without a check. Chat items are never importance 3. Use the sender's first name as the chat shows it, never a guess."""


def split_packets(text):
    """'## lane' sections of the packets reply -> {slug: body}."""
    out, lane = {}, None
    for line in text.splitlines():
        if line.startswith("## "):
            lane = re.sub(r"[^a-z0-9]+", "-", line[3:].strip().lower()).strip("-")
            out[lane] = ""
        elif lane:
            out[lane] += line + "\n"
    return {k: v.strip() for k, v in out.items() if v.strip()}


# Deny rules override every allow rule from any settings source (a project's
# settings auto-allow aws/terraform read commands; local settings are not loaded at all).
DENY_SETTINGS = {"permissions": {"deny": [
    "Edit", "Write", "NotebookEdit", "Agent",
    "Bash(aws:*)", "Bash(terraform:*)", "Bash(docker:*)", "Bash(git push:*)", "Bash(git commit:*)",
    "Bash(git checkout:*)", "Bash(git reset:*)", "Bash(rm:*)", "Bash(mv:*)",
    "Bash(python:*)", "Bash(python3:*)", "Bash(pytest:*)", "Bash(pip:*)", "Bash(npm:*)", "Bash(pnpm:*)",
]}}
ALLOWED_TOOLS = ["Read", "Grep", "Glob", "Skill", "WebSearch", "WebFetch", "Bash(graphify:*)", "Bash(rg:*)"]  # cwd is not the repo, so no git
TOOLS = ["Read", "Grep", "Glob", "Skill", "Bash", "WebSearch", "WebFetch"]

CONTEXT_DIR = HOME / "contexts"
MEETINGS_DIR = HOME / "meetings"  # archived wrap-ups, one file per live meeting
DIGESTS_DIR = HOME / "digests"  # the channel readers' rolling digests, one per channel (skills/tactician-read), newest first
STATUS_DIR = HOME / "status"  # where each project stands, one file per project (skills/tactician-status), summary on top
STATUS_HEAD = 8  # lines of another project's status file in the brief: its summary block


CONTEXT_NAME = None  # --context: contexts/<name>.md alone, instead of the project folder's own context maps


def _context_lines(project):
    for name in ((CONTEXT_NAME,) if CONTEXT_NAME else (project.parent.name, project.name)):
        f = CONTEXT_DIR / f"{name}.md"
        if f.exists():
            yield from f.read_text().splitlines()


def _brief_spec(line, project):
    """A brief: line's file and line limit (None for all)."""
    spec = line.split(":", 1)[1].strip().replace("{project}", str(project))
    path, limit = spec.rsplit(":", 1) if re.search(r":\d+$", spec) else (spec, "")
    return Path(os.path.expanduser(path)), int(limit) if limit else None


def status_files(project):
    """The status hub's files with their line limits: this project's whole, every other project's summary block, so a
    question about any project has an answer. No context map line is needed for them."""
    own = STATUS_DIR / f"{project.name}.md"
    return [(own, None)] + [(p, STATUS_HEAD) for p in sorted(STATUS_DIR.glob("*.md")) if p != own]


def brief_files(project):
    """The files re-read during the call, with their line limits, including ones that do not exist yet: the context
    map's brief: files and the status hub."""
    return [_brief_spec(l, project) for l in _context_lines(project) if l.startswith("brief:")] + status_files(project)


def brief_news(seen, files):
    """Lines new in the brief files since the last look, as one block or ''. `seen` (file -> its lines) is updated in
    place; a file's first look only records it, so the brief the call started with is never sent twice."""
    out = ""
    for p, limit in files:
        try:
            lines = p.read_text().splitlines()[:limit]
        except OSError:
            seen.setdefault(p, set())  # a file that appears later is all news
            continue
        new = [l for l in lines if l.strip() and l not in seen.get(p, set())]
        if p in seen and new:
            out += f"--- {p.name} ---\n" + "\n".join(new) + "\n"
        seen[p] = set(lines)
    return out.strip()


def lookup_prompt():
    """The allow rule and prompt text for the config's lookup command, or (None, "") when it is unset or not runnable."""
    if not LOOKUP or not os.access(LOOKUP, os.X_OK):
        return None, ""
    return f"Bash({LOOKUP}:*)", (
        f"[LOOKUP] `{LOOKUP}` is a read-only command over {USER}'s source of truth: what each project's status is now, "
        "blockers, who is waiting on whom, decisions, what is deployed in each environment, people. It is newer than the "
        f"brief and the digest. When a question turns on current status, a deployment or a person, run it (`{LOOKUP} --help` "
        "once for its commands) before answering, at most two calls; its answer outranks older notes. Start the command with "
        "that exact full path (no cd, no relative path, or it is refused); piping into grep or head is fine.")


def load_context(project):
    """contexts/<parent-dir>.md or contexts/<project>.md: add-dir: lines grant read access, brief: lines name files
    (path[:max-lines], {project} allowed) sent as the pre-meeting brief, every other line is prompt text."""
    text, dirs, brief = "", [], ""
    for p, limit in status_files(project):  # first: where the projects stand is what the room asks about
        if p.is_file():
            brief += f"\n--- status: {p.stem} ---\n" + "\n".join(p.read_text().splitlines()[:limit]) + "\n"
    for line in _context_lines(project):
        if line.startswith("add-dir:"):
            pattern = os.path.expanduser(line.split(":", 1)[1].strip())
            dirs += [d for d in sorted(__import__("glob").glob(pattern)) if os.path.isdir(d)]
        elif line.startswith("brief:"):
            p, limit = _brief_spec(line, project)
            if p.is_file():
                brief += f"\n--- {p.name} ---\n" + "\n".join(p.read_text().splitlines()[:limit]) + "\n"
        else:
            text += line + "\n"
    for p in sorted(DIGESTS_DIR.glob("*.md")):  # ponytail: every channel in every brief; per-engagement filter if a Mac has several
        brief += f"\n--- {p.name} ---\n" + "\n".join(p.read_text().splitlines()[:120]) + "\n"
    return text.strip(), dirs, brief.strip()


def last_wrapup(project, before=None):
    """Newest archived wrap-up for this project (meetings/<project>/<date>.md, not its packets), or ''. The calls of one
    engagement are one stream whatever folder a call was started from, so a project under a configured root reads the
    newest across that root's projects (and the root itself, for a general call).
    `before` (YYYY-MM-DD) keeps only earlier calls' wrap-ups, so a replay never reads its own outcome."""
    names = {project.name}
    for root in (r for r in ROOTS if project == r or r in project.parents):
        names |= {d.name for d in MEETINGS_DIR.glob("*") if d.name == root.name or (root / d.name).is_dir()}
    files = sorted((f for n in names for f in (MEETINGS_DIR / n).glob("*.md")
                    if "-packet-" not in f.name and (not before or f.name[:10] < before)), key=lambda f: f.name)
    return files[-1].read_text().strip() if files else ""


def agent_activity(dirs, since, until=None, limit=12000, each=700):
    """What the user and their own Claude Code sessions in these folders said between since and until (epoch seconds), oldest
    first: their words (pasted chat included) and the agents' replies, with tool traffic and harness noise left out, the
    newest kept when it runs over `limit` characters. Tactician's own sessions run under /private/tmp and never match."""
    keys = tuple("-" + re.sub(r"[^A-Za-z0-9]", "-", str(d).strip("/")) for d in dirs)  # Claude Code's folder naming
    found = []
    for p in CLAUDE_PROJECTS.glob("*"):
        if not p.name.startswith(keys):
            continue
        # ponytail: reads each transcript written since `since` whole (a few MB); keep byte offsets if a poll gets slow
        for f in p.glob("*.jsonl"):
            if f.stat().st_mtime < since:
                continue
            for line in f.open(errors="replace"):
                try:
                    e = json.loads(line)
                    t = datetime.fromisoformat(e["timestamp"].replace("Z", "+00:00")).timestamp()
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue
                if e.get("type") not in ("user", "assistant") or e.get("isSidechain") or e.get("isMeta") \
                        or t < since or (until and t >= until):
                    continue
                body = (e.get("message") or {}).get("content")
                text = body if isinstance(body, str) else " ".join(
                    b.get("text", "") for b in body or [] if isinstance(b, dict) and b.get("type") == "text")
                text = " ".join(text.split())
                if text and not text.startswith(_NOISE):
                    who = USER if e["type"] == "user" else "agent"
                    found.append((t, f"[{datetime.fromtimestamp(t):%H:%M} {Path(e.get('cwd') or p.name).name}] {who}: {text[:each]}"))
    lines = [line for _, line in sorted(found)]
    while lines and sum(map(len, lines)) > limit:
        lines.pop(0)
    return "\n".join(lines)


def claude_md(dirs):
    """The CLAUDE.md of each readable folder (the engagement digest). Tactician puts it in the prompt itself, so a run can save
    exactly what it saw and a replay can load that copy instead of today's file, which may already know how the call ended."""
    return "\n\n".join(f"--- {d}/CLAUDE.md ---\n{(Path(d) / 'CLAUDE.md').read_text().strip()}"
                       for d in dirs if (Path(d) / "CLAUDE.md").is_file())


COLOR = sys.stdout.isatty()


def c(code, s):
    return f"\033[{code}m{s}\033[0m" if COLOR else s


def now():
    return datetime.now().strftime("%H:%M:%S")


def local_time(iso):
    """Muesli stores UTC ('2026-10-08T13:47:13Z'); the log, the archive and the call date use local time."""
    try:
        return datetime.fromisoformat(str(iso).replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return str(iso)


# ---------------------------------------------------------------- Muesli (read-only)
def db():
    if not MUESLI_DB.exists():
        sys.exit(f"Muesli database not found: {MUESLI_DB}")
    con = sqlite3.connect(f"file:{MUESLI_DB}?mode=ro", uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    return con


def active_meeting():
    with db() as con:
        return con.execute(
            "SELECT id, title, start_time FROM meetings WHERE meeting_status='recording' "
            "AND deleted_at IS NULL ORDER BY id DESC LIMIT 1").fetchone()


def poll(mid, after_id):
    """New checkpoint rows after the cursor, plus the meeting's current status."""
    with db() as con:
        rows = con.execute(
            "SELECT id, timestamp_label, speaker, text FROM meeting_transcript_checkpoints "
            "WHERE meeting_id=? AND id>? ORDER BY id", (mid, after_id)).fetchall()
        st = con.execute("SELECT meeting_status FROM meetings WHERE id=?", (mid,)).fetchone()
    return [dict(r) for r in rows], (st["meeting_status"] if st else "missing")


def has_shortcut(name=None):
    try:
        return (name or SHORTCUT) in subprocess.run(["shortcuts", "list"], capture_output=True, text=True, timeout=15).stdout.splitlines()
    except (OSError, subprocess.TimeoutExpired):
        return False


def stop_recording():
    """End Muesli's recording through the stop shortcut (Muesli's Stop Meeting Recording); True when it ran."""
    try:
        return subprocess.run(["shortcuts", "run", STOP_SHORTCUT], capture_output=True, timeout=60).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def mic_users():
    """Bundle ids (or "pid N") of the processes with the microphone open, from CoreAudio, Muesli's own call signal.
    A call app (browser, Zoom, Teams) keeps it open while muted, and lets go when the call ends."""
    import ctypes, ctypes.util
    ca = ctypes.CDLL(ctypes.util.find_library("CoreAudio"))
    cf = ctypes.CDLL(ctypes.util.find_library("CoreFoundation"))
    cf.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]

    class Addr(ctypes.Structure):
        _fields_ = [("sel", ctypes.c_uint32), ("scope", ctypes.c_uint32), ("elem", ctypes.c_uint32)]

    def prop(obj, sel, size):
        a = Addr(int.from_bytes(sel.encode(), "big"), int.from_bytes(b"glob", "big"), 0)
        n, buf = ctypes.c_uint32(size), ctypes.create_string_buffer(size)
        return buf.raw[:n.value] if ca.AudioObjectGetPropertyData(obj, ctypes.byref(a), 0, None, ctypes.byref(n), buf) == 0 else b""

    out, raw = [], prop(1, "prs#", 4 * 1024)  # every process CoreAudio knows
    for obj in (int.from_bytes(raw[i:i + 4], "little") for i in range(0, len(raw), 4)):
        if prop(obj, "piri", 4) != b"\x01\x00\x00\x00":  # is running input
            continue
        ref, name = int.from_bytes(prop(obj, "pbid", 8) or bytes(8), "little"), ctypes.create_string_buffer(256)
        ok = ref and cf.CFStringGetCString(ref, name, 256, 0x08000100) and name.value
        out.append(name.value.decode() if ok else f"pid {int.from_bytes(prop(obj, 'ppid', 4) or bytes(4), 'little')}")
    return out


def start_recording(title):
    """Start a Muesli recording titled `title` through the user's shortcut; True when the shortcut ran."""
    f = LOG_DIR / ".recording-title.txt"
    f.write_text(title)
    try:
        r = subprocess.run(["shortcuts", "run", SHORTCUT, "--input-path", str(f)], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0


def make_shortcut():
    """Write the two shortcuts (Muesli's Start Meeting Recording with Title = Shortcut Input, and Stop Meeting Recording),
    sign them and open the imports."""
    title = {"Value": {"string": "￼", "attachmentsByRange": {"{0, 1}": {"Type": "ExtensionInput"}}},
             "WFSerializationType": "WFTextTokenString"}
    for name, intent, params in ((SHORTCUT, "StartMeetingIntent", {"meetingTitle": title}), (STOP_SHORTCUT, "StopMeetingIntent", {})):
        if has_shortcut(name):
            print(f"The '{name}' shortcut exists.")
            continue
        action = {"WFWorkflowActionIdentifier": f"com.muesli.app.{intent}",
                  "WFWorkflowActionParameters": {
                      "AppIntentDescriptor": {"AppIntentIdentifier": intent, "BundleIdentifier": "com.muesli.app",
                                              "Name": "Muesli", "TeamIdentifier": "58W55QJ567"}, **params}}
        write_shortcut(name, action)
    return 0


def write_shortcut(name, action):
    import plistlib
    shortcut = {"WFWorkflowActions": [action], "WFWorkflowClientVersion": "3000",
                "WFWorkflowMinimumClientVersion": 900, "WFWorkflowMinimumClientVersionString": "900",
                "WFWorkflowIcon": {"WFWorkflowIconGlyphNumber": 59511, "WFWorkflowIconStartColor": 4282601983},
                "WFWorkflowHasShortcutInputVariables": True,
                "WFWorkflowInputContentItemClasses": ["WFStringContentItem", "WFGenericFileContentItem", "WFRichTextContentItem"],
                "WFWorkflowOutputContentItemClasses": [], "WFWorkflowImportQuestions": [], "WFWorkflowTypes": [],
                "WFQuickActionSurfaces": []}
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    raw, signed = LOG_DIR / ".unsigned.shortcut", LOG_DIR / f"{name}.shortcut"  # sign reads only a .shortcut name
    raw.write_bytes(plistlib.dumps(shortcut, fmt=plistlib.FMT_BINARY))
    r = subprocess.run(["shortcuts", "sign", "--mode", "anyone", "-i", str(raw), "-o", str(signed)], capture_output=True, text=True)
    if r.returncode:  # signing needs iCloud; company-managed Macs often have none
        sys.exit(f"Could not sign '{name}' ({(r.stderr or r.stdout).strip()}): without iCloud, build it in the Shortcuts app "
                 "(claude /tactician-setup does it)")
    subprocess.run(["open", str(signed)], check=True)
    print(f"In Shortcuts: Add Shortcut ('{name}'). On its first run choose Always Allow, so it can reach Muesli.")


def call_window(pattern=None):
    """(window id, title) of the on-screen meeting window (or Zoom's first window matching `pattern`), from CoreGraphics' window
    list; (None, reason) when there is none. Titles are hidden without Screen Recording permission, so no titles at all
    means no permission."""
    import ctypes, ctypes.util
    V = ctypes.c_void_p
    cg, cf = ctypes.CDLL(ctypes.util.find_library("CoreGraphics")), ctypes.CDLL(ctypes.util.find_library("CoreFoundation"))
    cg.CGWindowListCopyWindowInfo.restype, cg.CGWindowListCopyWindowInfo.argtypes = V, [ctypes.c_uint32, ctypes.c_uint32]
    cf.CFArrayGetCount.restype, cf.CFArrayGetCount.argtypes = ctypes.c_long, [V]
    cf.CFArrayGetValueAtIndex.restype, cf.CFArrayGetValueAtIndex.argtypes = V, [V, ctypes.c_long]
    cf.CFDictionaryGetValue.restype, cf.CFDictionaryGetValue.argtypes = V, [V, V]
    cf.CFStringCreateWithCString.restype, cf.CFStringCreateWithCString.argtypes = V, [V, ctypes.c_char_p, ctypes.c_uint32]
    cf.CFStringGetCString.argtypes = [V, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
    cf.CFNumberGetValue.argtypes, cf.CFRelease.argtypes = [V, ctypes.c_int, V], [V]
    key = lambda k: cf.CFStringCreateWithCString(None, k.encode(), 0x08000100)
    k_num, k_owner, k_name = key("kCGWindowNumber"), key("kCGWindowOwnerName"), key("kCGWindowName")

    def text(ref, b=ctypes.create_string_buffer(512)):
        return b.value.decode() if ref and cf.CFStringGetCString(ref, b, 512, 0x08000100) else ""

    arr, titled = cg.CGWindowListCopyWindowInfo(1 | 16, 0), False  # on screen, no desktop elements; front to back
    try:
        for i in range(cf.CFArrayGetCount(arr)):
            d = cf.CFArrayGetValueAtIndex(arr, i)
            owner, title = text(cf.CFDictionaryGetValue(d, k_owner)), text(cf.CFDictionaryGetValue(d, k_name))
            titled |= bool(title) and owner not in ("Window Server", "Control Center", "Dock")
            if title and (pattern or CALL_WINDOW).search(title) and (not pattern or "zoom" in owner.lower()):
                n = ctypes.c_int64()
                cf.CFNumberGetValue(cf.CFDictionaryGetValue(d, k_num), 4, ctypes.byref(n))
                return n.value, title
    finally:
        cf.CFRelease(arr)
    return None, "no meeting window on screen" if titled else "no Screen Recording permission"


def capture_window(wid, path):
    """The window as a JPEG at most 1568 px on its long side (the size the model reads best); a tiny bitmap of it, the
    fingerprint for 'did it change'. None when the capture failed."""
    small = path.with_suffix(".bmp")
    try:
        if subprocess.run(["screencapture", "-x", "-o", "-l", str(wid), "-t", "jpg", str(path)], capture_output=True, timeout=15).returncode:
            return None
        subprocess.run(["sips", "-Z", "1568", str(path)], capture_output=True, timeout=15)
        subprocess.run(["sips", "-z", "18", "32", "-s", "format", "bmp", str(path), "--out", str(small)], capture_output=True, timeout=15)
        return small.read_bytes()[-18 * 32 * 3:]  # ponytail: raw tail of the bitmap is its pixels, enough to compare
    except (OSError, subprocess.TimeoutExpired):
        return None


def changed(a, b, threshold=8):
    """Mean per-byte difference of two fingerprints above threshold: the shared screen moved on (a new slide, a scroll)."""
    return a is None or b is None or len(a) != len(b) or sum(abs(x - y) for x, y in zip(a, b)) / len(a) > threshold


# ---------------------------------------------------------------- Zoom chat (read-only, through Accessibility)
CHAT_S = 10  # how often the Zoom chat is read (--zoom-chat)
CHAT_AGE = 3600  # a chat question on the board waits this long for its moment before it expires
CHAT_WINDOW = re.compile(r"chat", re.I)  # a Zoom window of its own for the chat: popped out, or floating while sharing
_ROW_TEXT = ("AXStaticText", "AXLink", "AXGroup", "AXCell", "AXHeading", "AXUnknown")  # text that belongs to one chat message row


def ax_trusted():
    import ctypes, ctypes.util
    ax = ctypes.CDLL(ctypes.util.find_library("ApplicationServices"))
    ax.AXIsProcessTrusted.restype = ctypes.c_bool
    return ax.AXIsProcessTrusted()


def zoom_pids():
    """The Zoom desktop app's processes that can own windows (the app, and a meeting process if it runs one)."""
    try:
        ps = subprocess.run(["ps", "-axo", "pid=,comm="], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [int(p) for p, cmd in (l.strip().split(" ", 1) for l in ps.splitlines() if " " in l.strip())
            if "/zoom.us.app/Contents/" in cmd and "Helper" not in cmd]


def ax_windows(pid, budget=4000, deadline=3.0):
    """Every window of a process as (title, nodes), nodes in screen-reader order as (depth, role, title, value,
    description). Read-only: attributes are only copied, never set, and each call gives up after a second, so a busy
    Zoom is never held up. ponytail: a node budget and a deadline bound one read; a cut tree just reads as fewer lines."""
    import ctypes, ctypes.util
    V = ctypes.c_void_p
    ax, cf = ctypes.CDLL(ctypes.util.find_library("ApplicationServices")), ctypes.CDLL(ctypes.util.find_library("CoreFoundation"))
    ax.AXUIElementCreateApplication.restype, ax.AXUIElementCreateApplication.argtypes = V, [ctypes.c_int]
    ax.AXUIElementCopyAttributeValue.restype, ax.AXUIElementCopyAttributeValue.argtypes = ctypes.c_int32, [V, V, ctypes.POINTER(V)]
    ax.AXUIElementSetMessagingTimeout.argtypes = [V, ctypes.c_float]
    cf.CFStringCreateWithCString.restype, cf.CFStringCreateWithCString.argtypes = V, [V, ctypes.c_char_p, ctypes.c_uint32]
    cf.CFGetTypeID.restype, cf.CFGetTypeID.argtypes = ctypes.c_ulong, [V]
    cf.CFStringGetTypeID.restype = cf.CFArrayGetTypeID.restype = ctypes.c_ulong
    cf.CFArrayGetCount.restype, cf.CFArrayGetCount.argtypes = ctypes.c_long, [V]
    cf.CFArrayGetValueAtIndex.restype, cf.CFArrayGetValueAtIndex.argtypes = V, [V, ctypes.c_long]
    cf.CFStringGetCString.argtypes = [V, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
    cf.CFRelease.argtypes = [V]
    keys = {k: cf.CFStringCreateWithCString(None, k.encode(), 0x08000100)
            for k in ("AXWindows", "AXChildren", "AXRole", "AXTitle", "AXValue", "AXDescription")}
    STR, ARR, buf = cf.CFStringGetTypeID(), cf.CFArrayGetTypeID(), ctypes.create_string_buffer(16384)

    def copy(el, k):
        out = V()
        return out.value if ax.AXUIElementCopyAttributeValue(el, keys[k], ctypes.byref(out)) == 0 and out.value else None

    def text(el, k):
        v = copy(el, k)
        if v is None:
            return ""
        try:
            return " ".join(buf.value.decode(errors="replace").split()) if cf.CFGetTypeID(v) == STR and cf.CFStringGetCString(v, buf, len(buf), 0x08000100) else ""
        finally:
            cf.CFRelease(v)

    end, left = time.time() + deadline, [budget]

    def walk(el, depth, nodes):
        if left[0] <= 0 or time.time() > end:
            return
        left[0] -= 1
        nodes.append((depth, text(el, "AXRole"), text(el, "AXTitle"), text(el, "AXValue"), text(el, "AXDescription")))
        kids = copy(el, "AXChildren")
        if kids is None:
            return
        try:
            if cf.CFGetTypeID(kids) == ARR:
                for i in range(cf.CFArrayGetCount(kids)):
                    walk(cf.CFArrayGetValueAtIndex(kids, i), depth + 1, nodes)
        finally:
            cf.CFRelease(kids)

    app = ax.AXUIElementCreateApplication(pid)
    ax.AXUIElementSetMessagingTimeout(app, 1.0)
    out, wins = [], copy(app, "AXWindows")
    if wins is None:
        return out
    try:
        for i in range(cf.CFArrayGetCount(wins)):
            w, nodes = cf.CFArrayGetValueAtIndex(wins, i), []
            walk(w, 0, nodes)
            out.append((text(w, "AXTitle"), nodes))
    finally:
        cf.CFRelease(wins)
        cf.CFRelease(app)
    return out


def _join(parts):
    """A row's parts in order, leaving out a part its label already says (a row labelled "From Pat: B" over the text "B")."""
    out = ""
    for p in parts:
        out += "" if p in out else (" " if out else "") + p
    return out


def chat_lines(windows):
    """(window title, lines) of the meeting chat among Zoom's windows, or (None, []) when no chat panel is open. A window
    titled like a chat is the chat (and is read first); in another window the chat is the biggest container labelled
    chat (the panel docked in the meeting window). The main Zoom Workplace window is never read: its Chat tab is the account's team chat.
    A row (one message, in a list or table) becomes one line; outside rows, each text is a line. Buttons, images and the
    message box being typed in are left out. Which lines are messages and who sent them is the model's call."""
    def size(i):  # nodes under node i
        return next((j for j in range(i + 1, len(nodes)) if nodes[j][0] <= nodes[i][0]), len(nodes)) - i - 1

    for title, nodes in sorted(windows, key=lambda w: not CHAT_WINDOW.search(w[0] or "")):
        if title == "Zoom Workplace":
            continue
        boxes = [i for i, (_, role, t, _, d) in enumerate(nodes) if role not in (
            "AXButton", "AXStaticText", "AXMenuItem", "AXMenuButton", "AXRadioButton", "AXCheckBox", "AXImage",
            "AXTextArea", "AXTextField", "AXPopUpButton") and re.search(r"\bchat\b", f"{t} {d}", re.I)]
        start = 0 if CHAT_WINDOW.search(title or "") else max(boxes, key=size) + 1 if boxes else None  # the biggest
        if start is None:
            continue
        base = nodes[start - 1][0] if start else -1
        lines, row = [], None  # row: (depth, its texts) while inside a message row
        for depth, role, t, v, d in nodes[start:]:
            if depth <= base:
                break
            if row and depth <= row[0]:
                lines.append(_join(row[1]))
                row = None
            if role == "AXRow" or (role == "AXCell" and not row):
                row = (depth, [x for x in (t, d) if x])
            elif row:
                part = (v or t or d) if role in ("AXStaticText", "AXLink") else d if role in _ROW_TEXT else ""
                row[1].extend([part] if part else [])
            elif role == "AXStaticText" and (v or t or d):
                lines.append(v or t or d)
            elif role in ("AXGroup", "AXCell") and len(d.split()) > 2:  # a message drawn as one labelled group
                lines.append(d)
        if row and row[1]:
            lines.append(_join(row[1]))
        return title or "Zoom", [l for l in lines if l]
    return None, []


def read_zoom_chat():
    """(window title, lines, problem): the chat as Zoom shows it now; problem says why there is nothing to read."""
    if not ax_trusted():
        return None, [], "no Accessibility permission"
    pids = zoom_pids()
    if not pids:
        return None, [], "Zoom is not running"
    title, lines = chat_lines([w for p in pids for w in ax_windows(p)])
    return title, lines, "" if title else "no chat panel open in Zoom"


class ChatFeed:
    """New messages of the Zoom chat since the last read. The panel shows a window onto the chat (old rows scroll out
    and back, a slow read can come back short), so a line is new only when it appears more times than it ever did in
    one read before. ponytail: an identical line (sender, time and text) that scrolled out and is written again is
    missed; rows carry the sender and the time, so that is a repeated one-word answer at most."""

    def __init__(self):
        self.peak, self.first = {}, True
        self.at, self.problem, self.note, self.seen = 0.0, None, None, None  # last read, why not, its board note, image fingerprint

    def news(self, lines):
        """The new lines, each run of them after the line before it in brackets (often the sender's name)."""
        now_n, fresh = {}, []
        for i, l in enumerate(lines):
            now_n[l] = now_n.get(l, 0) + 1
            if now_n[l] > self.peak.get(l, 0):
                fresh.append(i)
        for l, n in now_n.items():
            self.peak[l] = max(self.peak.get(l, 0), n)
        out, new = [], set(fresh)
        for i in fresh:
            if i and i - 1 not in new:
                out.append(f"({lines[i - 1]})")
            out.append(lines[i])
        return out

    def poll(self, session, shots, read=read_zoom_chat):
        """Read the chat and queue what is new for the next slice: [CHAT] lines, or the chat window's picture when it shows
        no text to Accessibility. A problem shows once on the board (and goes when it is solved). True when news is queued."""
        self.at = time.time()
        title, lines, problem = read()
        wid = None
        if title and not lines:  # a chat panel Accessibility shows no text of: its picture instead, when it changed
            wid, _ = call_window(CHAT_WINDOW)
            problem = "" if wid else "the chat panel shows no text (pop it out: Open in new window)"
        if problem != self.problem:
            self.problem = problem
            session.out(c("33" if problem else "2", f"{now()} chat: " + (problem or f"reading '{title}'")))
            with session.cond:
                if self.note:
                    session.retire(self.note, "done")
                    self.note = None
                if problem and problem != "Zoom is not running":
                    session._apply({"note": [{"lines": [f"Chat not read: {problem}", "Fix it, or keep an eye on the chat"],
                                              "importance": 2, "source": "chat reader", "chat": True}]})
                    self.note = f"s{session.n_say}"
        if problem:
            return False
        if wid:
            shots.mkdir(exist_ok=True)
            f = shots / f"chat-{datetime.now():%H%M%S}.jpg"
            fp = capture_window(wid, f)
            with session.cond:
                if not (fp and changed(fp, self.seen, threshold=1)) or session.screen:  # unchanged, or the slot is taken
                    f.unlink(missing_ok=True)
                    return False
                self.seen, session.screen = fp, (title, f.read_bytes())
            return True
        new, first, self.first = self.news(lines), self.first, False
        if not new:
            return False
        with session.cond:
            session.pending.append(("[CHAT] The chat so far, from before you attached:\n" if first else "[CHAT] New in the meeting chat:\n")
                                   + "\n".join(new))
        session.out(c("2", f"{now()} chat: {len(new)} new line(s)"))
        for l in new:
            session.out(c("2", f"  chat: {l}"), log_only=True)
        return True


def wait_for_recording(report):
    last = 0
    while True:
        m = active_meeting()
        if m:
            return m
        if time.time() - last > 30:
            report(c("2", f"{now()} waiting for Muesli to start recording..."))
            last = time.time()
        time.sleep(POLL_S)


def tail_live(mid, report, skip_before=None):
    """Yield the new rows every POLL_S (an empty list on a quiet poll) until the recording ends. skip_before (HH:MM:SS):
    the first poll drops older rows, which belong to an earlier call on the same recording."""
    cursor, first = 0, True
    while True:
        rows, status = poll(mid, cursor)
        if rows:
            cursor = rows[-1]["id"]
            if first and skip_before:
                rows = [r for r in rows if r["timestamp_label"] >= skip_before]
        if rows:
            if first and len(rows) > 3:
                rows[0]["backlog"] = True
            first = False
        yield rows
        if status != "recording":
            report(c("2", f"{now()} Muesli marked meeting {mid} '{status}'"))
            return
        time.sleep(POLL_S)


# ---------------------------------------------------------------- replay
def _secs(label):
    h, m, s = label.split(":")
    return int(h) * 3600 + int(m) * 60 + int(s)


def parse_transcript(raw, t_from=None, t_to=None):
    rows = []
    for line in (raw or "").splitlines():
        m = _LINE.match(line)
        if m:
            rows.append({"timestamp_label": m[1], "speaker": m[2].strip(), "text": m[3].strip()})
        elif rows and line.strip():  # continuation of a multi-line segment
            rows[-1]["text"] += " " + line.strip()
    return [r for r in rows if r["text"]
            and (t_from is None or r["timestamp_label"] >= t_from)
            and (t_to is None or r["timestamp_label"] <= t_to)]


def load_transcript(mid):
    """The meeting row (start_time, raw_transcript) of a completed Muesli meeting."""
    with db() as con:
        r = con.execute("SELECT id, start_time, raw_transcript FROM meetings WHERE id=?", (mid,)).fetchone()
    if not r or not r["raw_transcript"]:
        sys.exit(f"Muesli meeting {mid} has no transcript")
    return r


_LOG_LINE = re.compile(r"^  (\[\d\d:\d\d:\d\d\] .*)$")  # a run's log indents transcript lines by two spaces


def load_log(path):
    """A past run's log as a replay source: the transcript lines exactly as that run saw them. Muesli writes
    raw_transcript only at completion (hours later on 2026-10-08), re-chunked and diarized; the log is the faithful copy."""
    text = re.sub(r"\x1b\[[0-9;]*m", "", Path(path).read_text())
    lines = [m[1] for m in map(_LOG_LINE.match, text.splitlines()) if m]
    if not lines:
        sys.exit(f"no transcript lines in {path}")
    started = re.search(r"^started: (\d{4}-\d\d-\d\d)T(\d\d:\d\d)", text, re.M)
    who = re.search(r"Call date [\d-]+\. Participants: (.*?)\. Use their names", text)  # who that run was told was on the call
    return {"id": "-".join(Path(path).stem.split("-")[-2:]), "start_time": f"{started[1]} {started[2]}" if started else "",
            "raw_transcript": "\n".join(lines), "participants": who[1] if who else None}


def tail_replay(rows, speed):
    """Pace rows by their timestamps at `speed`x, yielding batches every POLL_S of wall time."""
    if not rows:
        return
    t0, wall0 = _secs(rows[0]["timestamp_label"]), time.time()
    batch, started = [], None
    for r in rows:
        due = wall0 + (_secs(r["timestamp_label"]) - t0) / speed
        while time.time() < due:
            if batch and time.time() - started >= POLL_S:
                yield batch
                batch = []
            time.sleep(min(0.2, max(0.0, due - time.time())))
        if not batch:
            started = time.time()
        batch.append(r)
    if batch:
        yield batch


def parse_items(text):
    """The JSON object of a board reply, or None for plain text ("...", the wrap-up, a reply that ignored the format)."""
    t = re.sub(r"^```[a-z]*\n|\n?```$", "", text.strip()).strip()
    try:
        obj = json.loads(t, strict=False)
        return obj if isinstance(obj, dict) else None
    except ValueError:
        pass
    start = t.find("{")
    if start <= 0:
        return None
    try:
        obj = json.loads(t[start:t.rfind("}") + 1], strict=False)
    except ValueError:
        return None
    # ponytail: one brace span, gated by board keys so prose with incidental JSON stays prose
    return obj if isinstance(obj, dict) and obj.keys() & {"say", "note", "agenda", "commit", "done", "look"} else None


ECHO_S = (90, 30)  # an "Others" line this many seconds before / after a "You" line can be its echo (Muesli stamps Others ~34 s early)


def _words(text):
    return re.findall(r"[a-z0-9']+", text.lower())


class Echo:
    """Without headphones the mic hears the speakers, so about half the "You" lines on 2026-10-16 repeated the room
    (Others [08:31:29] "Yeah, guys, so--", You [08:32:00] the same) and the model took the room's words for the user's.
    keep() drops a You line whose words mostly appear, in order, in the Others lines around it."""

    def __init__(self):
        self.others = []  # (seconds, words) of recent Others lines

    def keep(self, rows):
        for r in rows:  # both copies arrive in the same poll, so the batch's own Others lines count
            if r["speaker"] != "You":
                self.others.append((_secs(r["timestamp_label"]), _words(r["text"])))
        out = []
        for r in rows:
            if r["speaker"] == "You" and self.echo(_secs(r["timestamp_label"]), _words(r["text"])):
                continue
            out.append(r)
        if self.others:  # the window only ever looks back ECHO_S[0] from the newest line
            newest = max(t for t, _ in self.others)
            self.others = [(t, w) for t, w in self.others if newest - t <= sum(ECHO_S)]
        return out

    def echo(self, t, words):
        heard = [w for s, ws in sorted(self.others, key=lambda x: x[0]) if -ECHO_S[1] <= t - s <= ECHO_S[0] for w in ws]
        if not words or not heard:
            return False
        if len(words) < 3:
            return f" {' '.join(words)} " in f" {' '.join(heard)} "
        pairs, room = list(zip(words, words[1:])), set(zip(heard, heard[1:]))
        return sum(p in room for p in pairs) >= 0.6 * len(pairs)


ONE_TRACK_S = 180  # "You" has talked this long with no "Others" line: the other participants' audio is not reaching Muesli


class Tracks:
    """Watches for the Others track dying (2026-10-16, 09:06: the presenter and the room then arrived only through the
    mic, as "You", for 46 minutes). Runs on the transcript's clock, so a replay sees what the live run saw.
    check() returns "lost" or "back" on a change, else None."""

    def __init__(self):
        self.last_others, self.first, self.lost = None, None, False

    def check(self, rows):
        change = None
        for r in rows:
            t = _secs(r["timestamp_label"])
            self.first = t if self.first is None else self.first
            if r["speaker"] != "You":
                if len(_words(r["text"])) < 3:  # a lone "Bye." leaked through twice while the track was dead
                    continue
                self.last_others = t
                if self.lost:
                    self.lost, change = False, "back"
            elif not self.lost and t - (self.last_others if self.last_others is not None else self.first) > ONE_TRACK_S:
                self.lost, change = True, "lost"
        return change


def format_batch(rows):
    text = "\n".join(f"[{r['timestamp_label']}] {r['speaker']}: {r['text']}" for r in rows)
    return ("[BACKLOG]\n" + text) if rows[0].get("backlog") else text


# ---------------------------------------------------------------- after the call
def after_call(wrapup, out):
    """Start the config's after_call command on a saved wrap-up, detached from this run."""
    if not AFTER_CALL:
        return None
    cmd = shlex.split(AFTER_CALL)
    cmd = [os.path.expanduser(cmd[0]), *cmd[1:], str(wrapup)]
    log = LOG_DIR / f"after-call-{wrapup.parent.name}-{wrapup.stem}.log"
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        with log.open("w") as f:
            p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT, start_new_session=True)
    except OSError as e:
        out(c("33", f"{now()} after_call did not start ({e}); run it by hand: {shlex.join(cmd)}"))
        return None
    out(c("2", f"{now()} after_call started on the wrap-up; its output: {log}"))
    return p


# ---------------------------------------------------------------- the board page
BOARD_HTML = Path(__file__).resolve().parent / "board" / "index.html"


class BoardHandler(http.server.BaseHTTPRequestHandler):
    """GET / serves the page; GET /events streams the board (a snapshot of open items, then every new event);
    POST /ask sends a question from the page to the session, POST /mark the user's done or wrong on an item, POST /stop ends the run."""
    session = None
    token = secrets.token_hex(16)  # per run, written into the page: another site can POST here but cannot read the page

    def log_message(self, *a):  # the console belongs to the meeting
        pass

    def _local(self):
        """Host is 127.0.0.1 or localhost: a site rebinding its own name to 127.0.0.1 could otherwise read the page."""
        return self.headers.get("Host", "").rsplit(":", 1)[0] in ("127.0.0.1", "localhost")

    def do_POST(self):
        """/ask {token, q, id, text}: a question typed on the board, or about item id; answered as a say item.
        /mark {token, id, verdict, note}: done retires item id as the model would, wrong takes it off and tells the model why.
        /stop {token}: the board's End button. /record {token}: the banner's Start recording button.
        /send {token, lane, items}: ticked action items to that lane's session (409 and the reason when not sent).
        /prompt {token, lane, items}: the same handoff as text, for Copy. /close {token}: the board closed after the call.
        /wrapup {token}: the wrap-up and packets so far, while the call goes on.
        /model {token, provider, model}: switch models; progress and errors go to /events.
        /retry {token, id, provider, model}: retry a say item in a fresh session."""
        try:
            d = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 8000)))
        except ValueError:
            d = None
        get = lambda k: str(d.get(k) or "")
        act = {"/ask": lambda: self.session.ask(get("q"), get("id"), get("text")),
               "/mark": lambda: self.session.mark(get("id"), get("verdict"), get("note")),
               "/stop": lambda: self.session.stop(),
               "/send": lambda: self.session.send_items(get("lane"), get("items")),
               "/wrapup": lambda: self.session.checkpoint(),
               "/model": lambda: self.session.switch_model(get("provider"), get("model")),
               "/retry": lambda: self.session.switch_model(get("provider"), get("model"), get("id")),
               "/close": lambda: self.session.closed.set() or True,
               "/record": lambda: self.session.rec["can_start"] and start_recording(self.session.title)}.get(self.path)
        allowed = (act or self.path == "/prompt") and self._local() and isinstance(d, dict) and secrets.compare_digest(
            get("token").encode(), self.token.encode())
        # text answers: /prompt the handoff for Copy; /send, when it did not send, why not
        text = (self.session.handoff(get("lane"), get("items")) if self.path == "/prompt" else act()) if allowed else False
        if allowed and self.path in ("/prompt", "/send"):
            code, body = (204, b"") if self.path == "/send" and not text else (200 if self.path == "/prompt" else 409, str(text).encode())
            self.send_response(code)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(409 if self.path in ("/model", "/retry") and text == 409 else 204 if text else 403)
        self.end_headers()

    def do_GET(self):
        if not self._local():
            self.send_error(403)
            return
        path = urllib.parse.urlsplit(self.path)
        if path.path == "/models":
            query = urllib.parse.parse_qs(path.query)
            token = query.get("token", [""])[0]
            if not secrets.compare_digest(token.encode(), self.token.encode()):
                self.send_error(403)
                return
            choices = model_choices()
            if query.get("view") == ["picker"]:
                choices = {"normal": choices, "retry": retry_model_choices(choices)}
            body = json.dumps(choices).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path.path != "/events":
            body = BOARD_HTML.read_bytes().replace(b"__TACTICIAN_TOKEN__", self.token.encode()) if BOARD_HTML.exists() else b"board/index.html missing"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        s = self.session
        with s.cond:  # snapshot and cursor together: the stream continues where the snapshot stands, no history replay
            snap, seq = list(s.items.values()), len(s.events)
            model = s.model_status
        try:
            for i in snap:  # snapshot: what is open now
                self._emit({"seq": 0, "ts": now(), "kind": {"say": "add"}.get(i["pane"], i["pane"]), **i})
            self._emit({"seq": 0, "ts": now(), "kind": "rec", **s.rec})
            self._emit({"seq": 0, "ts": now(), "kind": "model", **model})
            while True:
                with s.cond:
                    s.cond.wait_for(lambda: len(s.events) > seq, timeout=15)
                    new, seq = s.events[seq:], len(s.events)
                for e in new:
                    self._emit(e)
                if not new:  # a named event, so the page knows the link is up through a quiet stretch of the call
                    self.wfile.write(b"event: ping\ndata: {}\n\n")
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            return

    def _emit(self, e):
        self.wfile.write(f"data: {json.dumps(e)}\n\n".encode())
        self.wfile.flush()


def serve_board(session, port=8770):
    """Serve the board on 127.0.0.1 at the first free port of ten; returns the URL or ''."""
    BoardHandler.session = session
    for p in range(port, port + 10):
        try:
            srv = http.server.ThreadingHTTPServer(("127.0.0.1", p), BoardHandler)
        except OSError:
            continue
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return f"http://127.0.0.1:{p}/"
    return ""


# ---------------------------------------------------------------- prompter
TEXTREAM = "dev.fka.textream"  # https://github.com/f/textream, behaviour measured on 1.7.1
# Textream reads its settings at launch. Fixed-speed mode: no microphone, and nothing waits on what is said. The overlay
# sits under the notch of one screen, wide and tall enough that a whole say item (three lines of twelve words) fits:
# a text that fits glides up to the top within seconds and stays, a longer one scrolls its first lines out of sight.
TEXTREAM_SETTINGS = {"listeningMode": "classic", "overlayMode": "pinned", "notchDisplayMode": "fixedDisplay",
                     "scrollSpeed": 4.0, "notchWidth": 600, "textAreaHeight": 240}


def builtin_display():
    """The laptop's own screen, the one with the camera, as a CoreGraphics display id; None with the lid closed."""
    import ctypes, ctypes.util
    cg = ctypes.CDLL(ctypes.util.find_library("CoreGraphics"))
    ids, n = (ctypes.c_uint32 * 16)(), ctypes.c_uint32()
    cg.CGGetActiveDisplayList(16, ids, ctypes.byref(n))
    return next((i for i in ids[:n.value] if cg.CGDisplayIsBuiltin(i)), None)


def prompter_text(session):
    """The one thing to say now: the loudest say item, the newest among equals. Notes are never read aloud, and after the
    call there is nothing left to say."""
    with session.cond:
        says = [i for i in session.items.values() if i["pane"] == "say" and not i.get("note")]
    top = max(says, key=lambda i: (i["importance"], i["born"]), default=None)
    return " ".join(top["lines"]) if top and not session.ended else ""


class Prompter:
    """--prompter: the line to say, in Textream's overlay under the notch of the built-in screen, beside the camera, so
    reading it looks like looking at the room. Textream only displays: a line stays until the board retires it (said,
    answered, or the topic moved on), so skipping one costs nothing. The board keeps everything else."""
    def __init__(self, session, run=subprocess.run):
        self.shown, self.run, self.closed = "", run, False
        self.saved = run(["defaults", "export", TEXTREAM, "-"], capture_output=True).stdout  # the user's own settings, put back by close()
        screen = builtin_display()
        self.settings = TEXTREAM_SETTINGS | ({"pinnedScreenID": screen} if screen else {})
        run(["pkill", "-x", "Textream"])  # a running Textream keeps the settings it started with
        for k, v in self.settings.items():
            run(["defaults", "write", TEXTREAM, k, {str: "-string", int: "-int", float: "-float"}[type(v)], str(v)])
        self.show("Tactician ready")  # the overlay is up, and any Textream dialog shows, before the call starts
        threading.Thread(target=self.watch, args=(session,), daemon=True).start()

    def watch(self, session):  # once a second, so a reply that adds and retires items is one change on screen
        while not self.closed:
            self.show(prompter_text(session))
            time.sleep(1)

    def show(self, text):
        if text == self.shown or (not text and not self.closed):
            return  # nothing new to say: the last line stays up (2026-12-04 interview: a closed overlay read as broken,
            # and every relaunch brought Textream's update prompt back); only close() takes the overlay down
        self.shown = text
        if text:  # starts Textream when it is not running; a new text replaces the one showing
            self.run(["open", "-g", "textream://read?text=" + urllib.parse.quote(text)])
        else:  # ponytail: Textream has no "clear" (an empty text is ignored, quit is refused while it reads), so nothing
            self.run(["pkill", "-x", "Textream"])  # to say means no overlay; its Director socket could, but forces word tracking

    def close(self):
        self.closed = True
        self.shown = None  # so the empty text below always closes the overlay
        self.show("")
        for k in self.settings:  # import merges, so our keys go first and the saved ones come back as they were
            self.run(["defaults", "delete", TEXTREAM, k], capture_output=True)
        self.run(["defaults", "import", TEXTREAM, "-"], input=self.saved)


# ---------------------------------------------------------------- Claude session
MAX_REPLY_TOKENS = 8000  # thinking counts against it too; wrap-ups and packets fit well under it
CLAUDE_MODELS = ("sonnet", "opus", "haiku")
SWITCH_TIMEOUT = 120
OPENROUTER_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/:~-]{0,249}")
MODELS_FILE = Path(__file__).resolve().with_name("models.toml")


def openrouter_keyfile():
    return Path(os.environ.get("TACTICIAN_OPENROUTER_ENV", Path.home() / "secrets/openrouter-tactician.env"))


OPENROUTER_KEY_PATTERN = r"""OPENROUTER_API_KEY=["']?([^\s"']+)"""


def openrouter_key():
    key = os.environ.get("OPENROUTER_API_KEY")
    if key:
        return key
    try:
        m = re.search(OPENROUTER_KEY_PATTERN, openrouter_keyfile().read_text())
    except (OSError, UnicodeError):
        return None
    return m.group(1) if m else None


def model_shortlist(provider):
    try:
        models = tomllib.loads(MODELS_FILE.read_text()).get(provider, [])
    except (OSError, ValueError):
        return []
    if not isinstance(models, list) or not all(
        isinstance(m, dict) and isinstance(m.get("id"), str)
        and all(isinstance(m.get(k, ""), str) for k in ("label", "note")) for m in models
    ):
        return []
    return [{"id": m["id"], "label": m.get("label", m["id"] or "Configured default"), "note": m.get("note", ""),
             "accept": m["accept"] if type(m.get("accept")) in (int, float) and 0 <= m["accept"] <= 1 else None}
            for m in models]


def model_choices():
    scores = {m["id"]: m["accept"] for m in model_shortlist("anthropic")}
    choices = {"anthropic": [{"id": m, "label": m.capitalize(), "accept": scores.get(m)} for m in CLAUDE_MODELS]}
    if openrouter_key():
        choices["openrouter"] = model_shortlist("openrouter")
    codex = codex_models()
    if codex is not None:
        choices["codex"] = codex
    return choices


def retry_model_choices(choices):
    models = [{"provider": provider, **m} for provider, group in choices.items() for m in group]
    return sorted(models, key=lambda m: -1 if m["accept"] is None else m["accept"], reverse=True)


def codex_process(cwd, stderr):
    if not CODEX_BIN:
        raise OSError("codex binary not found")
    env = {k: v for k, v in os.environ.items() if k not in ("OPENAI_API_KEY", "CODEX_API_KEY")}
    cmd = [CODEX_BIN, "app-server", "--listen", "stdio://", "-c", 'model_provider="openai"',
           "-c", 'forced_login_method="chatgpt"', "--disable", "apps", "--disable", "hooks", "--disable", "plugins"]
    return subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=stderr, text=True, encoding="utf-8", bufsize=1, env=env)


def write_message(p, message):
    p.stdin.write(json.dumps(message) + "\n")
    p.stdin.flush()


@contextmanager
def codex_startup(p):
    """Only startup uses blocking RPCs. Bound the pipe reads before handing it to the session reader."""
    def request(method, **params):
        rid = str(uuid.uuid4())
        write_message(p, {"id": rid, "method": method, "params": params})
        for raw in p.stdout:
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            if isinstance(msg, dict) and msg.get("id") == rid and "method" not in msg:
                if isinstance(msg.get("result"), dict):
                    return msg["result"]
                raise OSError(f"Codex rejected {method}")
        raise OSError(f"Codex exited or timed out during {method}")

    timer = threading.Timer(8, p.kill)
    timer.start()
    try:
        request("initialize", clientInfo={"name": "tactician", "title": "Tactician", "version": "1"})
        write_message(p, {"method": "initialized"})
        account = request("account/read", refreshToken=False).get("account") or {}
        if account.get("type") != "chatgpt":
            raise OSError("Codex needs a ChatGPT login (run codex login)")
        yield request
    finally:
        timer.cancel()
        timer.join()


def codex_models():
    if not CODEX_BIN:
        return None
    shortlist = model_shortlist("codex")
    default = next((m for m in shortlist if not m["id"]), {"id": "", "label": "Configured default", "accept": None})
    scores = {m["id"]: m["accept"] for m in model_shortlist("codex_scores")}
    models = {}
    try:
        with codex_process("/private/tmp", subprocess.DEVNULL) as p:
            try:
                with codex_startup(p) as request:
                    try:
                        page = request("model/list", modelProvider="openai")
                        while True:
                            for m in page.get("data", []):
                                models[m["model"]] = {"id": m["model"], "label": m["displayName"],
                                                      "accept": scores.get(m["model"])}
                            cursor = page.get("nextCursor")
                            if not cursor:
                                break
                            page = request("model/list", modelProvider="openai", cursor=cursor)
                    except OSError:
                        pass  # The CLI can still pick its configured model when discovery is unavailable.
            finally:
                p.kill()
    except OSError:
        return None
    preferred = [m for m in shortlist if m["id"] in models]
    return [default, *(preferred or models.values())]


def provider_env(provider, model):
    """OpenRouter maps every Claude Code alias (including subagents) to the selected model."""
    if provider != "openrouter":
        return {}
    if not OPENROUTER_ID.fullmatch(model):
        sys.exit("Invalid OpenRouter model ID")
    key = openrouter_key()
    if not key:
        sys.exit(f"--provider openrouter needs OPENROUTER_API_KEY in the environment or in {openrouter_keyfile()}")
    return openrouter_env(model, key)


def openrouter_env(model, key):
    return {"ANTHROPIC_BASE_URL": "https://openrouter.ai/api", "ANTHROPIC_AUTH_TOKEN": key, "ANTHROPIC_API_KEY": "",
            "ANTHROPIC_MODEL": model, "ANTHROPIC_SMALL_FAST_MODEL": model, "ANTHROPIC_DEFAULT_SONNET_MODEL": model,
            "ANTHROPIC_DEFAULT_OPUS_MODEL": model, "ANTHROPIC_DEFAULT_HAIKU_MODEL": model,
            "CLAUDE_CODE_SUBAGENT_MODEL": model, "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            # deferred tools need a tool-search tool OpenRouter only offers Anthropic models: Gemini refused every request
            "ENABLE_TOOL_SEARCH": "false"}


def openrouter_usage(key):
    try:
        req = urllib.request.Request("https://openrouter.ai/api/v1/key")
        req.add_unredirected_header("Authorization", f"Bearer {key}")
        with urllib.request.urlopen(req, timeout=10) as r:
            usage = float(json.load(r)["data"]["usage"])
            return usage if 0 <= usage < float("inf") else None
    except Exception:
        return None


OPENROUTER_POLL_S = 30
OPENROUTER_TOKEN_PRICES = (
    ("input_tokens", "prompt"), ("output_tokens", "completion"),
    ("cache_read_input_tokens", "input_cache_read"), ("cache_creation_input_tokens", "input_cache_write"),
)


@cache
def openrouter_pricing():
    try:
        with urllib.request.urlopen("https://openrouter.ai/api/v1/models", timeout=10) as r:
            return {m["id"]: m["pricing"] for m in json.load(r)["data"]}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def openrouter_prices(model):
    pricing = openrouter_pricing().get(model)
    if isinstance(pricing, dict):
        try:
            rates = tuple(Decimal(pricing[key]) if pricing.get(key) is not None else None
                          for _, key in OPENROUTER_TOKEN_PRICES)
            if None not in rates[:2] and all(r is None or (r.is_finite() and r >= 0) for r in rates):
                return rates
        except (InvalidOperation, TypeError, ValueError):
            pass
    note = next((m["note"] for m in model_shortlist("openrouter") if m["id"] == model), "")
    return openrouter_note_prices(note)


def openrouter_note_prices(note):
    match = re.search(r"\$(\d+(?:\.\d+)?)\s*/\s*\$(\d+(?:\.\d+)?)", note)
    if match:
        prompt, completion = (Decimal(price) / 1_000_000 for price in match.groups())
        # shortcut: notes price all input at the prompt rate, use catalog rates for cache-specific pricing.
        return prompt, completion, prompt, prompt


def openrouter_turn_cost(usage, prices):
    if not isinstance(usage, dict) or not usage or prices is None:
        return None
    tokens = [usage.get(key, 0) for key, _ in OPENROUTER_TOKEN_PRICES]
    if any(type(n) is not int or n < 0 for n in tokens):
        return None
    if any(n and price is None for n, price in zip(tokens, prices)):
        return None
    return sum(n * price for n, price in zip(tokens, prices) if n)


@dataclass
class Turn:
    text: str = ""
    priority: str = None
    image: bytes = None
    batch: str = ""
    tail: tuple = ()
    seq: int = 0
    reply: str = ""
    done: bool = False

    @property
    def question(self):
        return self.text.startswith("[USER]")


@dataclass
class Child:
    p: subprocess.Popen
    provider: str
    model: str
    queue: deque = field(default_factory=deque)
    failed_inputs: list = field(default_factory=list)
    texts: list = field(default_factory=list)
    session_id: str = None
    rate_status: str = "allowed"
    turns: int = 0
    cost: float = 0.0
    busy: bool = False
    closed: bool = False
    stopping: bool = False
    control_id: str = None
    control_model: str = None
    control_message: dict = None
    reader: threading.Thread = None
    prices: tuple = None


@dataclass
class CodexChild(Child):
    request_id: str = None
    turn_id: str = None


@dataclass
class ModelSwitch:
    target: str
    replacement: Child = None
    control_id: str = None
    result: str = None
    cancelled: bool = False
    slices: list = field(default_factory=list)


class Session:
    collecting = False  # a Wrap Up during the call: plain-text replies are its wrap-up and packets
    def __init__(self, project, model, effort, name, log, show_transcript, before=None, pinned=None, chat=False, provider="anthropic"):
        if provider != "codex" and not CLAUDE_BIN:
            sys.exit("claude binary not found")
        overrides = provider_env(provider, model)
        context, add_dirs, brief = load_context(project)
        if not any(str(project) == d or str(project).startswith(d + os.sep) for d in add_dirs):
            add_dirs.append(str(project))  # a project outside the map's folders gets its own CLAUDE.md loaded
        wrapup = last_wrapup(project, before)
        if wrapup:
            brief = "--- last meeting wrap-up ---\n" + wrapup + ("\n\n" + brief if brief else "")
        self.dirs = [str(project), *add_dirs]  # whose agent sessions count as news
        activity = "" if before else agent_activity(self.dirs, time.time() - 12 * 3600)  # a replay's call is long over
        if activity:
            brief += "\n\n--- recent agent sessions (newest last; newer than the digest) ---\n" + activity
        digest = claude_md(add_dirs)
        if pinned:  # a replay of a run that saved its context: the digest and the brief as they stood at that call
            digest, brief = pinned["digest"], pinned["brief"]
        (LOG_DIR / (name + ".context.json")).write_text(json.dumps({"digest": digest, "brief": brief}) + "\n")
        self.brief_files = [] if before else brief_files(project)  # re-read during the call; a replay keeps its snapshot
        self.brief_seen = {}
        brief_news(self.brief_seen, self.brief_files)
        allow, lookup = (None, "") if before else lookup_prompt()  # a replay cannot ask today's truth about a past call
        self.prompt = PROMPT.replace("{root}", str(project)).replace("{user}", USER) + (
            "\n\n" + CHAT_PROMPT.replace("{user}", USER) if chat else "") + ("\n\n" + context if context else "") + (
            "\n\n" + lookup if lookup else "") + (
            "\n\n[PROJECT DIGEST] The CLAUDE.md of the folders you can read, as of this call.\n" + digest if digest else "") + (
            "\n\n[PRE-MEETING BRIEF] Gathered before the call: the last call's wrap-up and recent work. Use it when it answers something; never restate it.\n" + brief if brief else "")
        self.effort, self.name, self.allow, self.add_dirs = effort, name, allow, add_dirs
        # Lean context: the session runs from an empty directory under /private/tmp, so the project's own CLAUDE.md, rules,
        # hooks and skills are not auto-discovered (37k tokens per turn in one large project, used by no note in a measured call); the
        # digest reaches it through the prompt above, not through add-dir loading. A cwd under ~ would load ~/AGENTS.md.
        self.cwd = Path("/private/tmp/tactician") / name
        self.cwd.mkdir(parents=True, exist_ok=True)
        self.log = log
        self.show_transcript = show_transcript
        self.archive, self.header, self.ended, self.wrapup = None, "", False, ""  # wrap-up archive: main() sets it once a live call records
        self.stop_asked = False  # End on the board
        self.closed = threading.Event()  # the board closed after the call (or Stop in the menu): the run may exit
        self.screen, self.look = None, False  # (title, jpeg) for the next slice; the model asked for a fresh look
        self.rec = {"state": "waiting", "since": now(), "can_start": False}  # Muesli: waiting, recording, stalled or ended
        self.post = []  # plain-text replies after [MEETING ENDED]: the wrap-up, then the packets
        self.stderr = open(LOG_DIR / (name + ".stderr.log"), "w")
        self.items, self.n_say, self.n_agenda, self.n_commit, self.events = {}, 0, 0, 0, []  # the board: say, agenda, commit items by id
        self.say_origins = {}  # item id -> ((provider, model), original [USER] text or "")
        self.pending = []  # the user's [WRONG] marks, sent with the next slice
        self.items_log = open(LOG_DIR / (name + ".items.jsonl"), "w")  # every board event, for the page and the evals
        self.cond = threading.Condition()  # wakes the page's event stream; its (reentrant) lock guards self.items across threads
        self.model_status = {"provider": provider, "model": model, "available": True}
        self.change = None
        self.children, self.transcript = [], []
        self.input_seq = 0
        self.call_context = ""
        self.openrouter_key = self.openrouter_start = None
        self.openrouter_estimate = Decimal(0)
        self.openrouter_actual = None
        self.openrouter_unpriced = False
        self.openrouter_used = False
        self.openrouter_poller = None
        try:
            self.active = self._start(provider, model, overrides)
        except OSError as e:
            if provider != "codex":
                raise
            self.stderr.close()
            self.items_log.close()
            sys.exit(str(e))
        self.model_status["model"] = self.active.model
        with self.cond:
            self._watch(self.active)

    def _start(self, provider, model, overrides, change=None):
        if provider == "codex":
            with self.cond:
                if change and change.cancelled:
                    return None
                p = codex_process(self.cwd, self.stderr)
            try:
                with codex_startup(p) as request:
                    config = request("config/read", cwd=str(self.cwd))["config"]
                    # The shell sandbox does not constrain MCP servers.
                    mcp = {name: {"enabled": False} for name in config.get("mcp_servers") or {}}
                    thread = request("thread/start", model=model or None, cwd=str(self.cwd),
                                     approvalPolicy="never", sandbox="read-only",
                                     developerInstructions=self.prompt, config={"mcp_servers": mcp})
                if thread["approvalPolicy"] != "never" or thread["sandbox"]["type"] != "readOnly":
                    raise OSError("Codex did not start with a read-only sandbox and no approvals")
                return CodexChild(p, provider, thread["model"], session_id=thread["thread"]["id"])
            except (OSError, KeyError, TypeError) as e:
                p.kill()
                with p:
                    pass
                raise OSError(str(e)) from e
        if not CLAUDE_BIN:
            raise OSError("claude binary not found")
        # OpenRouter replaces Claude Code's prompt, whose security-policy paragraph Gemini's filter blocked.
        cmd = [CLAUDE_BIN, "-p", "--input-format", "stream-json", "--output-format", "stream-json",
               "--verbose", "--model", model, "--effort", self.effort, "--permission-mode", "dontAsk",
               "--setting-sources", "project", "--strict-mcp-config", "--max-turns", "12",
               "--settings", json.dumps(DENY_SETTINGS), "--name", self.name,
               "--system-prompt" if provider == "openrouter" else "--append-system-prompt", self.prompt,
               "--tools", *TOOLS, "--allowedTools", *ALLOWED_TOOLS, *([self.allow] if self.allow else []),
               "--disallowedTools", "Edit", "Write", "--add-dir", *self.add_dirs]
        # A reply is a few hundred tokens of JSON; on 2026-12-04 one reply degenerated into ~128k lines of "..." and the
        # board went silent for ten minutes of a job interview. The cap bounds a runaway to about a minute.
        env = {**os.environ, "CLAUDE_CODE_MAX_OUTPUT_TOKENS": str(MAX_REPLY_TOKENS),
               **overrides}
        prices = openrouter_prices(model) if provider == "openrouter" else None
        first_key = overrides["ANTHROPIC_AUTH_TOKEN"] if provider == "openrouter" and self.openrouter_key is None else None
        start = openrouter_usage(first_key) if first_key else None
        with self.cond:
            if change and change.cancelled:
                return None
            stderr = os.dup(self.stderr.fileno())
        try:
            p = subprocess.Popen(cmd, cwd=self.cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=stderr, text=True, bufsize=1, env=env)
        finally:
            os.close(stderr)
        with self.cond:
            if first_key:
                self.openrouter_key, self.openrouter_start = first_key, start
        return Child(p, provider, model, prices=prices)

    def _watch(self, child):
        if not self.ended:
            self.children.append(child)
            if child.provider == "openrouter" and self.openrouter_start is not None and self.openrouter_poller is None:
                self.openrouter_poller = threading.Thread(target=self._poll_openrouter, daemon=True)
                self.openrouter_poller.start()
        child.reader = threading.Thread(target=self._reader, args=(child,), daemon=True)
        child.reader.start()
        threading.Thread(target=self._writer, args=(child,), daemon=True).start()

    def switch_model(self, provider, model, retry_id=None):
        model = model.strip()
        with self.cond:
            if self.change or self.collecting:
                return 409
            if provider == "anthropic":
                if model not in CLAUDE_MODELS:
                    return False
            elif provider == "codex":
                if model and (len(model) > 250 or not model.isprintable()):
                    return False
            elif provider != "openrouter" or not OPENROUTER_ID.fullmatch(model):
                return False
            if self.ended or self.stop_asked or self.rec["state"] in ("ended", "done"):
                return False
            old = self.active
            available = self._available(old)
            retry = None
            if retry_id is not None:
                retry = self.items.get(retry_id)
                if not retry or retry["pane"] != "say" or retry.get("note"):
                    return False
                origin, question = self.say_origins.get(retry_id, ((old.provider, old.model), ""))
                if (provider, model) == origin:
                    self._model_event(old.provider, old.model, available, error="Choose a different model to retry this item")
                    return 409
            elif available and not old.control_id and (provider, model) == (old.provider, old.model):
                self._model_event(provider, model, True)
                return True
            try:
                overrides = (openrouter_env(model, self.openrouter_key)
                             if provider == "openrouter" and self.openrouter_key else provider_env(provider, model))
            except SystemExit:
                self._model_event(old.provider, old.model, available, error="OpenRouter needs an API key")
                return True
            change = self.change = ModelSwitch(f"{provider}/{model or 'default'}")
            if retry:
                del self.items[retry_id]
                self.event("retry", {"id": retry_id, "pane": "say"})
            self._model_event(old.provider, old.model, available, switching=change.target)
            in_place = not retry and available and not old.control_id and provider == old.provider == "anthropic"
            if in_place:
                change.control_id = old.control_id = str(uuid.uuid4())
                old.control_model = model
                old.control_message = {"type": "control_request", "request_id": old.control_id,
                                       "request": {"subtype": "set_model", "model": model}}
                self.cond.notify_all()

        replacement, retire = None, None
        try:
            if not in_place:
                replacement = self._start(provider, model, overrides, change)
                if replacement is None:
                    return True
                with self.cond:
                    change.replacement = replacement
                    self._watch(replacement)
                    if not change.cancelled and retry and (replacement.provider, replacement.model) == origin:
                        self._model_event(old.provider, old.model, self._available(old),
                                          error="Choose a different model to retry this item")
                        return 409
                    if not change.cancelled:
                        cutoff = self.input_seq
                        transcript, context = list(self.transcript), self.call_context
                        board = self.board_line(full=True) or "[BOARD] say: none; agenda: none"
                        marks = [m for turn in (*old.failed_inputs, *old.queue) for m in turn.tail if m.startswith("[WRONG]")]
                        marks += [m for m in self.pending if m.startswith("[WRONG]")]
                        if retry:
                            marks = [m for m in marks if not self._quotes_retry(m, retry)]
                if not change.cancelled:
                    handoff = ("[HANDOFF] You are taking over a live call mid-way. Use this transcript and the current "
                               "board to catch up. Reply with the normal board JSON or ... for silence.\n"
                               + "\n".join([context, "Call transcript so far:", *transcript, board, *marks]))
                    with self.cond:
                        if not change.cancelled:
                            replacement.queue.append(Turn(handoff))
                            self.cond.notify_all()

            with self.cond:
                child = old if in_place else replacement
                self.cond.wait_for(lambda: change.cancelled or change.result is not None or not self._available(child),
                                   timeout=SWITCH_TIMEOUT)
                if change.cancelled:
                    return True
                error = change.result
                runtime = "Codex" if provider == "codex" else "Claude"
                if not self._available(child):
                    error = error or f"{runtime} exited while switching"
                elif error is None:
                    error = f"{runtime} timed out while switching"
                if not error and replacement:
                    self._take_over(old, replacement, change, cutoff, marks, retry)
                    retire = old
                    if retry:
                        self.say_origins.pop(retry_id, None)
                        if question:
                            self._enqueue(Turn(question))
                    self.out(c("2", f"{now()} model: {change.target} (handoff)"))
                if error:
                    self.out(c("31", f"{now()} model: {change.target} (switch error: {error})"))
                active = self.active
                self._model_event(active.provider, active.model, self._available(active),
                                  error=f"Switch to {change.target} failed: {error}" if error else "")
        except OSError as e:
            with self.cond:
                if not change.cancelled:
                    self._model_event(old.provider, old.model, self._available(old),
                                      error=f"Switch to {change.target} failed: {e.strerror or str(e)}")
        finally:
            if retry and not retire:
                with self.cond:
                    self.items[retry_id] = retry
                    self.event("add", {**retry, "restored": True})
            try:
                if retire:
                    self._stop_child(retire, 0.5)
                elif replacement:
                    self._stop_child(replacement, 0.5)
            finally:
                with self.cond:
                    self.change = None
                    self.cond.notify_all()
        return True

    @staticmethod
    def _quotes_retry(text, item):
        iid = item["id"]
        if text.startswith((f'[USER] About {iid} "', f"[WRONG] {USER} marked {iid} wrong:")):
            return True
        quote = " ".join(" ".join(item["lines"]).split())
        text = " ".join(text.split())
        return any(f'"{q}"' in text or f'“{q}”' in text for q in (quote, quote[:300]))

    def _take_over(self, old, replacement, change, cutoff, marks, retry=None):
        included = {id(m) for m in marks}  # match the captured occurrences, even if identical text is marked again
        self.pending[:] = [m for m in self.pending if id(m) not in included and not (retry and self._quotes_retry(m, retry))]
        # Even completed slices after the snapshot belong in the new session. Only unanswered questions follow them.
        replay = {t.seq: t for t in (*old.failed_inputs, *old.queue, *change.slices)}
        for seq in sorted(replay):
            turn = replay[seq]
            if turn.priority == "later" or turn.text.startswith("[CONTEXT]") or (retry and self._quotes_retry(turn.text, retry)):
                continue
            tail = tuple(m for m in turn.tail if id(m) not in included and not (retry and self._quotes_retry(m, retry)))
            if not turn.text:
                turn = replace(turn, batch=turn.batch if seq > cutoff else "", tail=tail)
                if not (turn.batch or turn.tail or turn.image):
                    continue
            elif retry and tail != turn.tail:
                turn = replace(turn, tail=tail)
            replacement.queue.append(turn)
        old.stopping = True
        old.queue.clear()
        old.failed_inputs.clear()
        self.active = replacement
        for text in replacement.texts:
            self._note(text, collect=False, model=(replacement.provider, replacement.model))
        replacement.texts.clear()
        self.cond.notify_all()

    def _cancel_switch(self):
        change = self.change
        if change and self.model_status.get("switching"):
            change.cancelled = True
            if change.replacement:
                change.replacement.stopping = True
            old = self.active
            if old.control_message is not None:
                old.control_message = old.control_id = None
            self._model_event(old.provider, old.model, self._available(old))
            self.cond.notify_all()

    @staticmethod
    def _available(child):
        return not child.closed and child.p.poll() is None

    def _model_event(self, provider, model, available, **extra):
        with self.cond:
            self.model_status = {"provider": provider, "model": model, "available": available, **extra}
            if self.openrouter_used:  # spent money stays on the board after a switch back to a subscription model
                self.model_status["spend"] = self._openrouter_spend()
            self.event("model", self.model_status)

    def _openrouter_spend(self):
        if self.openrouter_actual is not None and self.openrouter_actual >= self.openrouter_estimate:
            return f"${self.openrouter_actual:.3f}"
        return "?" if self.openrouter_unpriced else f"~${self.openrouter_estimate:.3f}"

    def _openrouter_spend_event(self):
        if self.openrouter_used:
            spend = self._openrouter_spend()
            if spend != self.model_status.get("spend"):
                self.model_status = {**self.model_status, "spend": spend}
                self.event("model", self.model_status)

    def _poll_openrouter(self):
        def stopped():
            return self.ended  # keep polling after leaving OpenRouter: the key's spend lags about a minute

        while True:
            with self.cond:
                if self.cond.wait_for(stopped, OPENROUTER_POLL_S):
                    self.openrouter_poller = None
                    return
            usage = openrouter_usage(self.openrouter_key)
            with self.cond:
                if usage is None or stopped():
                    continue
                actual = Decimal(str(usage)) - Decimal(str(self.openrouter_start))
                if ((self.openrouter_used or actual > 0) and actual >= self.openrouter_estimate
                        and (self.openrouter_actual is None or actual >= self.openrouter_actual)):
                    self.openrouter_actual = actual
                    self.openrouter_used = True
                    self._openrouter_spend_event()

    def _stop_child(self, child, timeout):
        with self.cond:
            child.stopping = True
            self.cond.notify_all()
        # The writer owns stdin. If it is blocked in a write, terminating the child releases the pipe.
        p = child.p
        try:
            p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            p.terminate()
            try:
                p.wait(timeout=2)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
        child.reader.join(timeout=2)
        with self.cond:
            child.queue.clear()
            child.failed_inputs.clear()
            child.texts.clear()

    # --- output
    def out(self, line, log_only=False):
        if not log_only:
            print(line, flush=True)
        self.log.write(line + "\n")
        self.log.flush()

    def _child_closed(self, child):
        if child.closed:
            return
        child.closed = True
        if child is self.active and not child.stopping:
            extra = {"switching": self.change.target} if self.model_status.get("switching") else {}
            runtime = "Codex" if child.provider == "codex" else "Claude"
            self._model_event(child.provider, child.model, False, error=f"{runtime} exited; choose a model to continue", **extra)
        self.cond.notify_all()

    def _reader(self, child):
        try:
            for raw in child.p.stdout:
                try:
                    d = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(d, dict):
                    with self.cond:
                        if child.provider == "codex":
                            self._read_codex(child, d)
                        else:
                            self._read_message(child, d)
        finally:
            child.p.stdout.close()
            with self.cond:
                self._child_closed(child)

    def _read_codex(self, child, msg):
        if not child.busy:
            return
        method = msg.get("method")
        params = msg.get("params") or {}
        error, status = None, "completed"
        if not method and msg.get("id") == child.request_id:
            child.turn_id = ((msg.get("result") or {}).get("turn") or {}).get("id")
            if child.turn_id:
                return
            status, error = "rejected", (msg.get("error") or {}).get("message")
        elif params.get("threadId") != child.session_id:
            return
        elif method == "turn/started":
            child.turn_id = child.turn_id or params["turn"]["id"]
            return
        elif method == "item/completed":
            if child.turn_id == params.get("turnId"):
                item = params["item"]
                if item["type"] == "agentMessage" and item.get("phase") in (None, "final_answer"):
                    child.texts[:] = [item["text"]]
            return
        elif method == "turn/completed" and params["turn"]["id"] == child.turn_id:
            turn = params["turn"]
            status, error = turn["status"], (turn.get("error") or {}).get("message")
        else:
            return
        child.request_id = child.turn_id = None
        if status == "completed" and self.change and self.change.replacement is child and self.active is not child:
            if not child.texts or (child.texts[0].strip() != SILENCE and parse_items(child.texts[0]) is None):
                status = "invalid board reply"
        self._read_message(child, {"type": "result", "subtype": status, "is_error": status != "completed",
                                   "result": error})

    def _read_message(self, child, d):
        t, st = d.get("type"), d.get("subtype")
        active = child is self.active and not child.stopping
        change = self.change
        handoff = change and child is change.replacement and not active and not change.cancelled
        if t == "control_response":
            r = d.get("response") or d
            if not (active and child.control_id and isinstance(r, dict) and r.get("request_id") == child.control_id):
                return
            error = "" if r.get("subtype") == "success" else "Claude rejected the model change"
            if not error:
                child.model = child.control_model
                self.out(c("2", f"{now()} model: anthropic/{child.model} (in place)"))
            child.control_id = None
            if change and change.control_id == r["request_id"] and not change.cancelled and self.model_status.get("switching"):
                change.result = error
            else:  # the request can succeed after the picker times out
                extra = {"switching": change.target} if self.model_status.get("switching") else {}
                self._model_event(child.provider, child.model, self._available(child), error=error, **extra)
            self.cond.notify_all()
        elif t == "assistant" and d.get("parent_tool_use_id") is None and (handoff or active):
            if handoff and d.get("error") and change.result is None:
                change.result = f"Claude returned an API error ({d['error']})"
                self.cond.notify_all()
                return
            for b in d.get("message", {}).get("content", []):
                if b.get("type") == "text":
                    child.texts.append(b["text"])
                elif active and b.get("type") == "tool_use":
                    inp = b.get("input", {})
                    hint = inp.get("command") or inp.get("pattern") or inp.get("query") or inp.get("file_path") or inp.get("url") or ""
                    self.out(c("2", f"{now()}   ⋯ {b['name']} {str(hint)[:90]}"))
        elif t == "result":
            child.turns += 1
            if child.provider == "openrouter":
                cost = openrouter_turn_cost(d.get("usage"), child.prices)
                self.openrouter_used = True
                if cost is None:
                    self.openrouter_unpriced = True
                else:
                    self.openrouter_estimate += cost
                self._openrouter_spend_event()
            else:
                child.cost = d.get("total_cost_usd") or child.cost  # the CLI reports a running total per process
            if active and d.get("permission_denials"):
                names = ", ".join(x.get("tool_name", "?") for x in d["permission_denials"])
                self.out(c("2", f"{now()}   denied: {names}"))
            if active and d.get("is_error"):
                self.out(c("31", f"{now()} turn error: {st} {str(d.get('result') or d.get('errors'))[:200]}"))
            if handoff and change.result is None:
                runtime = "Codex" if child.provider == "codex" else "Claude"
                change.result = f"{runtime}'s first turn failed ({st})" if d.get("is_error") else ""
            if child.busy and child.queue:
                turn = child.queue.popleft()
                if active and d.get("is_error"):
                    if turn.priority == "later":
                        self.pending[:0] = turn.tail
                    elif turn.question or any(m.startswith("[WRONG]") for m in turn.tail):
                        child.failed_inputs.append(turn)
                elif active:
                    n = len(self.post)
                    for text in child.texts:
                        self._note(text, collect=turn.priority == "later", question=turn.text if turn.question else "",
                                   model=(child.provider, child.model))
                    turn.reply = "\n".join(self.post[n:])
                turn.done = True
            child.busy = False
            if not handoff:
                child.texts.clear()
            self.cond.notify_all()
        elif t == "system" and st == "init" and child.session_id is None:  # re-emitted per idle turn
            child.session_id = d.get("session_id")
            if active:
                self.out(c("2", f"{now()} session {child.session_id} model={d.get('model')} mode={d.get('permissionMode')}"))
        elif active and t == "rate_limit_event":
            info = d.get("rate_limit_info", {})
            status = info.get("status", "allowed")
            if status != child.rate_status:
                child.rate_status = status
                reset = datetime.fromtimestamp(info.get("resetsAt", 0)).strftime("%a %H:%M") if info.get("resetsAt") else "?"
                msg = f"{now()} rate limit {status}: {info.get('rateLimitType')} at {int(100 * info.get('utilization', 0))}%, resets {reset}"
                self.out(c("31" if status == "rejected" else "33", msg))

    def _note(self, text, collect=None, question="", model=None):
        text = text.strip()
        if not text or text == SILENCE:
            return
        obj = parse_items(text)
        if obj is None:  # plain text: the wrap-up and the packets after the end marker, or a reply that ignored the format
            label = "ANSWER" if text.startswith("ANSWER") else "NOTE" if text.startswith("NOTE") else "SAYS"
            self.out("")
            self.out(c("1;32" if label == "ANSWER" else "1;36", f"{now()} {label}") + "\n" + text)
            self.out("")
            if collect is None:
                collect = self.ended or self.collecting
            if collect:
                with self.cond:
                    self.post.append(text)
                    self.cond.notify_all()
            elif model:  # mid-call prose (often a refusal) goes on the board too, so it is seen and can be retried
                with self.cond:
                    self._apply({"say": [{"lines": [ln for ln in text.splitlines() if ln.strip()][:4] or [text[:200]],
                                          "importance": 1, "source": "plain reply"}]}, question, model)
            return
        with self.cond:
            try:
                self._apply(obj, question, model)
            except (AttributeError, IndexError, TypeError, ValueError, OverflowError):
                self.out(c("31", f"{now()} malformed board reply"))

    def _apply(self, obj, question="", model=None):
        says = [it for it in (obj.get("say") or []) if isinstance(it, dict)]
        # a held chat question is a quiet note whichever list the model put it in (replays posted them as say items);
        # only its "Good moment" nudge is said
        held = [it for it in says if it.get("chat") and not str((it.get("lines") or [""])[0]).lower().startswith("good moment")]
        says = [it for it in says if not any(it is h for h in held)]
        # three a reply, loudest first: on 2026-10-16 two answers posted 5 and 6 items, too many to read, all gone together
        says = sorted(says, key=lambda it: -max(1, min(3, int(it.get("importance") or 1))))[:SAY_MAX]
        # notes share the say ids and lifecycle; the board shows them under Say, smaller: never read aloud, never red
        notes = [{**it, "importance": min(2, int(it.get("importance") or 1)), "note": True}
                 for it in (obj.get("note") or []) if isinstance(it, dict)]
        notes = [n for n in notes if not n.get("chat")][:NOTE_MAX] + [n for n in notes if n.get("chat")] + [
            {**it, "importance": min(2, int(it.get("importance") or 1)), "note": True} for it in held]  # every chat question
        for it in says + notes:
            lines = [str(l).strip() for l in (it.get("lines") or []) if str(l).strip()][:3]
            if not lines:
                continue
            self.n_say += 1
            item = {"id": f"s{self.n_say}", "pane": "say", "lines": lines, "source": str(it.get("source") or ""),
                    "importance": max(1, min(3, int(it.get("importance") or 1))), "born": time.time(),
                    **({"note": True} if it.get("note") else {"answer": True} if question else {}),
                    **({"chat": True} if it.get("chat") else {})}  # a chat question waits for its moment: CHAT_AGE
            self.items[item["id"]] = item
            if model and not item.get("note"):
                self.say_origins[item["id"]] = model, question
            self.event("add", item)
            self.out("")  # logged as a NOTE block so the scorer and the judge read it like any other run
            self.out(c({3: "1;31", 2: "1;33", 1: "1;36"}[item["importance"]], f"{now()} NOTE") + f"\nNOTE: [{item['importance']}] {item['id']} " + ("(notes pane) " if item.get("note") else "")
                     + " | ".join(lines) + (f" ({item['source']})" if item["source"] else ""))
            self.out("")
        moved = []
        for it in obj.get("agenda") or []:
            aid = str(it.get("id") or "").strip()
            while not aid:  # a new item without an id gets the next free one
                self.n_agenda += 1
                aid = f"a{self.n_agenda}" if f"a{self.n_agenda}" not in self.items else ""
            old = self.items.get(aid, {})
            item = {"id": aid, "pane": "agenda", "text": str(it.get("text") or old.get("text") or "").strip(),
                    "rank": int(it.get("rank") or old.get("rank") or 99), "born": old.get("born", time.time())}
            if item["text"]:
                self.items[aid] = item
                moved.append(item)
        if moved:  # ranks are positions: a moved item takes its place and the others shift down
            cur = sorted((i for i in self.items.values() if i["pane"] == "agenda" and "done" not in i), key=lambda i: i["rank"])
            for m in moved:
                cur.remove(m)
                cur.insert(max(0, m["rank"] - 1), m)
            for n, i in enumerate(cur, 1):
                i["rank"] = n
                self.event("agenda", i)
            self.out(c("2", f"{now()}   agenda: " + ", ".join(f"{i['id']} {i['text']}" for i in cur)))
        for it in obj.get("commit") or []:
            cid = str(it.get("id") or "").strip()
            if not cid.startswith("c") or self.items.get(cid, {}).get("pane", "commit") != "commit":
                cid = ""
            while not cid:  # a new commitment without a usable id gets the next free one
                self.n_commit += 1
                cid = f"c{self.n_commit}" if f"c{self.n_commit}" not in self.items else ""
            text, old = str(it.get("text") or "").strip(), self.items.get(cid, {})
            if text and text != old.get("text"):
                self.items[cid] = {"id": cid, "pane": "commit", "text": text, "born": old.get("born", time.time())}
                self.event("commit", self.items[cid])
                self.out(c("2", f"{now()}   commit: {cid} {text}"))
        if obj.get("look"):  # the model wants to see what the room is pointing at: the next slice brings a fresh image
            self.look = True
        done = [i for i in (obj.get("done") or []) if self.retire(str(i), "done")]
        if done:
            self.out(c("2", f"{now()}   done: " + ", ".join(done)))

    # --- the board
    def event(self, kind, data, log=True):
        with self.cond:
            e = {"seq": len(self.events) + 1, "ts": now(), "kind": kind, **data}
            self.events.append(e)
            self.cond.notify_all()
            if log:
                self.items_log.write(json.dumps(e) + "\n")
                self.items_log.flush()

    def retire(self, iid, why, by=None):
        with self.cond:
            item = self.items.get(iid)
            if not item or "done" in item:
                return False
            if item["pane"] == "agenda":  # raised: it stays, struck through under the open items, until re-ranked
                item["done"] = time.time()
            else:
                del self.items[iid]
                self.say_origins.pop(iid, None)
            self.event(why, {k: item[k] for k in ("id", "pane", "done") if k in item} | ({"by": by} if by else {}))
            return True

    def mark(self, iid, verdict, note=""):
        """The user's verdict from the board: done retires the item as the model would; wrong takes it off the board and
        tells the model with the next slice, with their reason when they typed one (without it the model cannot tell a wrong fact
        from a useless one). Both are logged, so the review starts from what they decided in the call."""
        with self.cond:
            item = self.items.get(iid)
            if not item or verdict not in ("done", "wrong"):
                return False
            if verdict == "done":
                self.retire(iid, "done", by="user")
            else:
                del self.items[iid]
                self.say_origins.pop(iid, None)
                self.event("wrong", {"id": iid, "pane": item["pane"], "by": "user"})
                note = " ".join(note.split())[:300]
                self.pending.append(f'[WRONG] {USER} marked {iid} wrong: "{" ".join(item.get("lines") or [item.get("text", "")])}"'
                                    + (f" His reason: {note}" if note else ""))
        self.out(c("2", f"{now()}   atta marked {iid} {verdict}" + (f": {note}" if verdict == "wrong" and note else "")))
        return True

    def stop(self):
        """End on the board: interrupt main() as Ctrl-C does, a moment later so the page gets its answer first; main() then
        wraps up if a live call was recording. A wrap-up already under way (the call ended in Muesli) is left to finish."""
        self.closed.set()
        with self.cond:
            if not (self.stop_asked or self.ended):
                self.stop_asked = True
                self._cancel_switch()
                threading.Timer(0.3, os.kill, (os.getpid(), signal.SIGINT)).start()
        return True

    def handoff(self, lane, items, one_line=False):
        """The prompt a lane's session gets for the ticked items: who approved them, the items, where the context is
        and the ground rules. One line for Send, so the session's prompt takes it as one message; lines for Copy."""
        items = [" ".join(i.split()) for i in items.splitlines() if i.strip()]
        if not (items and self.archive):
            return ""
        packet = self.archive.with_name(f"{self.archive.stem}-packet-{lane}.md")
        head = f"Action items from the {self.archive.stem} call ({lane}), approved by {USER}:"
        ctx = f"Context: the action packet {packet}, the wrap-up {self.archive} and the call's transcript in {self.log.name}."
        rules = ("First check whether someone already has an item in hand (open branches, pull requests, issues, recent "
                 "commits) and skip it. For the rest: investigate, gather what you need and propose; stop before "
                 "anything client-facing, any deploy or any commitment.")
        return (f"{head} {' | '.join(items)} -- {ctx} {rules}" if one_line
                else f"{head}\n" + "\n".join(items) + f"\n\n{ctx}\n\n{rules}\n")

    def send_items(self, lane, items):
        """Items the user ticked on the end screen go to that lane's project session: the cmux workspace in the lane's
        folder (general: the project root) or below it, or the workspace title config [sessions] names. Looked up on
        every click, so a session opened after a failed Send is found. Each send is recorded next to the packet.
        '' when it was typed into the session, else why not, for the board to show."""
        msg = self.handoff(lane, items, one_line=True)
        if not msg:
            return "no items, or no saved wrap-up yet"
        want, env = CONFIG.get("sessions", {}).get(lane), {**os.environ, "CMUX_QUIET": "1"}
        here = lambda d: os.path.realpath(os.path.expanduser(d)).lower()  # case-insensitive disk, /var is /private/var
        folders = {here(r if lane == "general" else r / lane) for r in ROOTS}
        cmux = lambda *a: subprocess.run([CMUX, *a], capture_output=True, text=True, timeout=10, env=env)
        try:
            ws = json.loads(cmux("workspace", "list", "--json").stdout)
            ws = ws if isinstance(ws, list) else ws.get("workspaces", [])
            cwd = lambda w: here(w.get("current_directory") or "/-")
            hits = ([w for w in ws if want in str(w.get("title"))] if want else
                    [w for w in ws if cwd(w) in folders]  # the lane's folder itself, else a session in a repo below it
                    or [w for w in ws if any(cwd(w).startswith(f + "/") for f in folders)])
            if len(hits) != 1:  # none open, or several and no [sessions] entry to choose
                return (f"{len(hits)} sessions in the {lane} folder; name one in config [sessions]" if hits
                        else f"no open session in the {lane} folder; open one and Send again")
            ref, name = hits[0]["ref"], hits[0].get("title")
            r = cmux("send", "--workspace", ref, msg)
            if r.returncode == 0:
                r = cmux("send-key", "--workspace", ref, "enter")
        except FileNotFoundError:
            return f"cmux not found at {CMUX}"
        except (ValueError, KeyError, OSError, subprocess.TimeoutExpired) as e:
            return f"cmux failed: {e}"
        if r.returncode:  # e.g. the session is waiting on a question: cmux refuses rather than type into it
            why = (r.stderr or r.stdout).strip().splitlines()
            return f"{name}: " + (re.sub(r"^Error:\s*(send:\s*)?\S+ ", "", why[0]) if why else "cmux send failed")
        with self.archive.with_name(f"{self.archive.stem}-sent-{lane}.md").open("a") as f:
            f.write(f"{now()} sent to {name} ({ref}):\n{msg}\n\n")
        self.out(c("2", f"{now()} sent {lane} items to {name}"))
        return ""

    def linger(self, minutes=20):
        """After a saved wrap-up the board stays served, so its Send buttons work, until Close window, Stop in the menu
        or twenty minutes."""
        try:
            self.closed.wait(minutes * 60)
        except KeyboardInterrupt:
            pass

    def set_rec(self, state, **extra):
        """Muesli's recording state, for the board's banner; an event only on a change."""
        if state != self.rec["state"] or extra:
            self.rec = {**self.rec, **extra, "state": state, "since": now()}
            self.event("rec", self.rec)

    def expire(self, max_age=240, answer_age=900):
        # ponytail: a say item the model never retired leaves after four minutes, an answer to the user's question after
        # fifteen (they asked for it, and may read it later); the model or the user retires either sooner
        with self.cond:
            for i in [i for i in self.items.values() if i["pane"] == "say"
                      and time.time() - i["born"] > (CHAT_AGE if i.get("chat") else answer_age if i.get("answer") else max_age)]:
                self.retire(i["id"], "expire")

    def board_line(self, full=False):
        """What the model is told is on the board, with ids, so it retires instead of re-posting."""
        with self.cond:
            items = list(self.items.values())
        def excerpt(text):
            return text if full else " ".join(text.split()[:6])

        say = [f'{i["id"]}{" (note)" if i.get("note") else ""}{" (chat)" if i.get("chat") else ""} "{excerpt(" ".join(i["lines"]))}"' for i in items if i["pane"] == "say"]
        ag = sorted((i for i in items if i["pane"] == "agenda"), key=lambda i: i["rank"])
        agenda = [f'{i["id"]} "{i["text"]}"' for i in ag if "done" not in i]
        raised = [f'{i["id"]} "{excerpt(i["text"])}"' for i in ag if "done" in i]
        cm = [f'{i["id"]} "{i["text"]}"' for i in items if i["pane"] == "commit"]
        return (f"[BOARD] say: {', '.join(say) or 'none'}; agenda: {', '.join(agenda) or 'none'}"
                + (f"; raised: {', '.join(raised)}" if raised else "")
                + (f"; commitments: {', '.join(cm)}" if cm else "")) if say or ag or cm else ""

    # --- input
    def send(self, text, label=None):
        with self.cond:
            if self.ended:
                return False
            if text.startswith("[CONTEXT]") and not self.call_context:
                self.call_context = text.removesuffix(" Reply with the initial agenda.")
            self._enqueue(Turn(text))
        if label:
            self.out(c("2", f"{now()} {label}"))
        return True

    def _enqueue(self, turn):
        self.input_seq += 1
        turn.seq = self.input_seq
        self.active.queue.append(turn)
        if self.change and self.change.replacement and self.active is not self.change.replacement and not turn.text:
            self.change.slices.append(turn)
        self.cond.notify_all()

    def _writer(self, child):
        try:
            while True:
                with self.cond:
                    self.cond.wait_for(lambda: child.stopping or child.closed or child.control_message is not None
                                       or (child.queue and not child.busy))
                    if child.stopping or child.closed:
                        return
                    msg = child.control_message
                    child.control_message = None
                    if msg is None:
                        # One user turn in flight lets its result acknowledge that input, including an Ask.
                        turn = child.queue[0]
                        child.busy = True
                        board = self.board_line() if not turn.text else ""
                        if child.provider == "codex":
                            child.request_id = str(uuid.uuid4())
                if msg is None:
                    if child.provider == "codex":
                        text = self._turn_text(turn, board)
                        inputs = [{"type": "text", "text": text, "text_elements": []}]
                        if turn.image:
                            jpeg = base64.b64encode(turn.image).decode()
                            inputs.append({"type": "image", "url": f"data:image/jpeg;base64,{jpeg}"})
                        msg = {"id": child.request_id, "method": "turn/start",
                               "params": {"threadId": child.session_id, "input": inputs}}
                    else:
                        msg = self._turn_message(turn, board)
                write_message(child.p, msg)
        except OSError:
            with self.cond:
                self._child_closed(child)
        finally:
            try:
                child.p.stdin.close()
            except OSError:
                pass

    @staticmethod
    def _turn_text(turn, board):
        return "\n".join(t for t in (turn.text or turn.batch, *turn.tail, board) if t)

    @staticmethod
    def _turn_message(turn, board):
        text = Session._turn_text(turn, board)
        content = text if not turn.image else [{"type": "text", "text": text}, {"type": "image", "source": {
            "type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(turn.image).decode()}}]
        msg = {"type": "user", "uuid": str(uuid.uuid4()), "message": {"role": "user", "content": content}}
        if turn.priority:
            msg["priority"] = turn.priority
        return msg

    def ask(self, q, iid="", text=""):
        """The user's direct question: typed in the console, or typed or clicked on the board (about item iid)."""
        q, text = " ".join(q.split())[:500], " ".join(text.split())[:300]
        if not (q or iid):
            return False
        line = (f'About {iid} "{text}": ' if iid else "") + (q or "more detail, the facts behind it")
        if self.rec["state"] != "recording":  # the board shows it too; the answer must not pretend to have heard the call
            line += " (Muesli is not transcribing right now: nothing new from the call has reached you; say so if they seem to expect it.)"
        return self.send(f"[USER] {line}", label=f"you asked: {line}")

    def send_transcript(self, rows):
        """A slice: the new transcript rows (none when only the chat has news) and whatever is pending."""
        if rows:
            self.heard = True
        text = format_batch(rows) if rows else ""
        for r in rows:
            self.out(c("2", f"  [{r['timestamp_label']}] {r['speaker']}: {r['text']}"), log_only=not self.show_transcript)
            self.event("transcript", {"t": r["timestamp_label"], "who": r["speaker"], "text": r["text"]}, log=False)
        self.expire()
        with self.cond:
            if self.ended:
                return False
            if text:
                self.transcript.append(text)
            tail, self.pending = self.pending, []
            screen, self.screen = self.screen, None
            if screen:
                tail.append(f"[SCREEN] The meeting window ({screen[0]}) at {now()}, attached.")
            self._enqueue(Turn(batch=text, tail=tuple(tail), image=screen and screen[1]))
        return True

    def _ask_after(self, msg, label, timeout):
        """Wait for this wrap-up or packet turn's own reply."""
        with self.cond:
            child = self.active
            if not self._available(child):
                return ""
            marks = tuple(m for m in self.pending if m.startswith("[WRONG]"))
            self.pending[:] = [m for m in self.pending if not m.startswith("[WRONG]")]
            turn = Turn(msg, priority="later", tail=marks)
            self._enqueue(turn)
            self.out(c("2", f"{now()} {label}"))
            self.cond.wait_for(lambda: turn.done or child.closed, timeout)
            if not turn.done and (not child.busy or child.queue[0] is not turn):
                child.queue.remove(turn)
                self.pending[:0] = marks
            return turn.reply

    def _wrap(self, ask, label, packets_msg, timeout):
        """The wrap-up and, on a live call, one packet file per lane next to it: (wrapup, {lane: body})."""
        packets = {}
        wrapup = self._ask_after(ask, label, timeout)
        if wrapup and self.archive:
            packets = split_packets(self._ask_after(packets_msg.replace("{user}", USER), "asking for the action packets", timeout))
            self.archive.parent.mkdir(parents=True, exist_ok=True)
            for lane, body in packets.items():
                path = self.archive.with_name(f"{self.archive.stem}-packet-{lane}.md")
                path.write_text(f"{self.header}\nAction packet for {lane}; the wrap-up is in {self.archive.name}.\n\n{body}\n")
                self.out(c("2", f"{now()} packet archived: {path}"))
        return wrapup, packets

    def checkpoint(self):
        """Wrap Up on the board: the wrap-up and the packets so far, shown for approval while the call goes on (the
        live notes pause while the model writes them). The end of the call writes the final ones."""
        with self.cond:
            if self.ended or self.stop_asked or self.collecting or not self.archive:
                return False
            self.collecting = True
            self._cancel_switch()

        def run():
            try:
                w, packets = self._wrap(f"[WRAP-UP SO FAR] {USER} asked for the wrap-up of the call so far; the call is still going. "
                                        "Reply in plain text exactly as for [MEETING ENDED], then go back to following the call.",
                                        "asked for the wrap-up so far", PACKETS_MSG.replace("The call is over.", "The call is still going: cover it so far."), 180)
                self.event("summary", {"wrapup": w, "packets": packets})
            finally:
                with self.cond:
                    self.collecting = False
                    self.cond.notify_all()
        threading.Thread(target=run, daemon=True).start()
        return True

    def finish(self, wrapup=True, timeout=180):
        packets = {}
        with self.cond:
            self.ended = True
            self._cancel_switch()
            self.cond.notify_all()
            child = self.active
            self.cond.wait_for(lambda: not self.collecting)
        if wrapup:
            self.wrapup, packets = self._wrap("[MEETING ENDED] Give the wrap-up now.", "meeting ended, asking for the wrap-up", PACKETS_MSG, timeout)
        self._stop_child(child, timeout)
        with self.cond:
            children = list(self.children)
        for other in children:
            if other is not child:
                other.reader.join(timeout=5)
        self.stderr.close()
        if self.wrapup and self.archive:
            self.archive.parent.mkdir(parents=True, exist_ok=True)
            self.archive.write_text(f"{self.header}\n\n{self.wrapup}\n")
            self.out(c("2", f"{now()} wrap-up archived: {self.archive}"))
            if getattr(self, "heard", False):  # a call no transcript reached has nothing for the source of truth
                after_call(self.archive, self.out)
        costs = []
        if any(child.provider == "openrouter" for child in children):
            usage = openrouter_usage(self.openrouter_key)
            estimate = "?" if self.openrouter_unpriced else f"${self.openrouter_estimate:.3f}"
            costs.append(f"OpenRouter ${usage - self.openrouter_start:.3f} (usage can lag about a minute)"
                         if usage is not None and self.openrouter_start is not None else f"OpenRouter est. {estimate}")
        if any(child.provider == "anthropic" for child in children):
            estimate = sum(child.cost for child in children if child.provider == "anthropic")
            costs.append(f"est. ${estimate:.3f}")
        if any(child.provider == "codex" for child in children):
            costs.append("Codex subscription")
        turns = sum(child.turns for child in children)
        last = next((other for other in reversed(children) if other.session_id and
                     (other.provider != "codex" or other is child)), None)
        self.out(c("2", f"{now()} done: {turns} turns, {', '.join(costs)}; resume with: {self._resume(last)}"))
        saved = bool(self.wrapup and self.archive)  # the board's last word: it shows the wrap-up and packets, End just closes it
        self.set_rec("done", saved=saved, **({"wrapup": self.wrapup, "packets": packets} if saved else {}))
        self.items_log.close()
        time.sleep(1.5)  # ponytail: time for the event stream to deliver it before the process (and its server) exits

    def _resume(self, child):
        if child is None:
            return "unavailable"
        if child.provider == "codex":
            return f"cd {shlex.quote(str(self.cwd))} && codex resume --sandbox read-only --ask-for-approval never {shlex.quote(child.session_id)}"
        env = ""
        if child.provider == "openrouter":
            overrides = openrouter_env(child.model, "")
            del overrides["ANTHROPIC_AUTH_TOKEN"]
            # Read the key at resume time without logging it or executing the key file.
            read_key = f"import pathlib, re, sys; print(re.search({OPENROUTER_KEY_PATTERN!r}, pathlib.Path(sys.argv[1]).read_text())[1])"
            key = '"${OPENROUTER_API_KEY:-$(python3 -c ' + shlex.join([read_key, str(openrouter_keyfile())]) + ')}"'
            env = " ".join(f"{k}={shlex.quote(v)}" for k, v in overrides.items()) + f" ANTHROPIC_AUTH_TOKEN={key} "
        return f"cd {shlex.quote(str(self.cwd))} && {env}claude --resume {shlex.quote(child.session_id)}"


def typed_input(session):
    """Lines typed in the console become direct questions."""
    for line in sys.stdin:
        line = line.strip()
        if line:
            session.ask(line)


# ---------------------------------------------------------------- main
def resolve_project(arg):
    for cand in (Path(arg).expanduser(), *(r / arg for r in ROOTS)):
        if cand.is_dir():
            return cand.resolve()
    sys.exit(f"project folder not found: {arg}")


def probe():
    m = wait_for_recording(print)
    print(f"{now()} recording: meeting {m['id']} started {m['start_time']}")
    for rows in tail_live(m["id"], print):
        for r in rows:
            lag = (datetime.now() - datetime.now().replace(
                hour=int(r["timestamp_label"][:2]), minute=int(r["timestamp_label"][3:5]),
                second=int(r["timestamp_label"][6:8]))).total_seconds()
            print(f"{now()} +{lag:5.1f}s  [{r['timestamp_label']}] {r['speaker']}: {r['text'][:100]}")


def main():
    global POLL_S
    signal.signal(signal.SIGINT, signal.default_int_handler)  # a launcher's background job starts with SIGINT ignored
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("project", nargs="?", default=CONFIG.get("default_project"), help="project folder (default: config default_project)")
    ap.add_argument("--replay", metavar="MEETING_ID|LOG", help="replay a completed Muesli meeting, or a past run's log file")
    ap.add_argument("--speed", type=float, default=20.0, help="replay speed multiplier (default 20)")
    ap.add_argument("--from", dest="t_from", metavar="HH:MM:SS", help="replay: first timestamp")
    ap.add_argument("--to", dest="t_to", metavar="HH:MM:SS", help="replay: last timestamp")
    ap.add_argument("--probe", action="store_true", help="tail Muesli only, print lag, no Claude")
    ap.add_argument("--model", help="model ID (defaults to sonnet for Claude or the configured model for Codex)")
    ap.add_argument("--effort", default="medium")
    ap.add_argument("--provider", choices=["anthropic", "openrouter", "codex"], default="anthropic",
                    help="OpenRouter uses the key in ~/secrets/openrouter-tactician.env. Codex uses the CLI's ChatGPT login.")
    ap.add_argument("--poll", type=float, default=POLL_S, help="seconds between transcript batches")
    ap.add_argument("--show-transcript", action="store_true", help="echo transcript lines in the console")
    ap.add_argument("--with", dest="participants", metavar="NAMES", help='who is on the call, e.g. "Sam (manager, not technical), Pat (tech lead)"')
    ap.add_argument("--port", type=int, default=8770, help="board page port (the first free of ten from here)")
    ap.add_argument("--shell-config", action="store_true", help="print the tenant settings as shell variables (the menu bar)")
    ap.add_argument("--make-shortcut", action="store_true", help="create the shortcut Tactician uses to start Muesli recordings")
    ap.add_argument("--zoom-chat", action="store_true", help="watch the Zoom desktop app's meeting chat (needs Accessibility)")
    ap.add_argument("--chat-replay", metavar="FILE", help='replay: chat lines "[HH:MM:SS] Name: text", fed as the transcript reaches them')
    ap.add_argument("--chat-probe", action="store_true", help="print what the Zoom chat reader sees now, no Claude")
    ap.add_argument("--context", help="use contexts/<NAME>.md alone instead of the project folder's context maps")
    ap.add_argument("--show-brief", action="store_true", help="print what a call in this project would know (digest, status, brief files), no Claude")
    ap.add_argument("--prompter", action="store_true", help="also show the line to say in Textream, under the notch of the built-in screen")
    ap.add_argument("--preset", metavar="NAME", help="a start from the config's [presets.NAME]: project, context, participants, zoom_chat, prompter")
    a = ap.parse_args()
    if a.model is None and a.provider != "codex":
        a.model = "sonnet"
    if a.chat_probe:
        title, lines, problem = read_zoom_chat()
        for p in zoom_pids():
            for t, nodes in ax_windows(p):
                print(f"window '{t}' (pid {p}): {len(nodes)} accessibility nodes")
        print(f"chat: {problem or title!r}, {len(lines)} lines" + "".join(f"\n  {l}" for l in lines))
        return 0 if lines else 1
    preset = CONFIG.get("presets", {}).get(a.preset or "", {})
    if a.preset and not preset:
        sys.exit(f"no [presets.{a.preset}] in {HOME / 'config.toml'}")
    if preset:  # the preset fills what the command line left unsaid
        a.project = preset.get("project", a.project)
        a.context = a.context or preset.get("context")
        a.participants = a.participants or preset.get("participants")
        a.zoom_chat = a.zoom_chat or bool(preset.get("zoom_chat"))
    a.prompter = a.prompter or bool(preset.get("prompter", CONFIG.get("prompter")))
    global CONTEXT_NAME
    CONTEXT_NAME = a.context
    if a.make_shortcut:
        return make_shortcut()
    if a.shell_config:
        q = shlex.quote
        print(f"TACTICIAN_HOME={q(str(HOME))}; DEFAULT_PROJECT={q(CONFIG.get('default_project', ''))}; "
              f"PARTICIPANTS={q(CONFIG.get('participants', ''))}; PROFILE={q(CONFIG.get('browser_profile', 'Default'))}; "
              f"ROOTS=({' '.join(q(str(r)) for r in ROOTS)}); "
              f"PRESETS=({' '.join(q(k) + ' ' + q(v.get('label', k)) for k, v in CONFIG.get('presets', {}).items())})")
        return 0
    POLL_S = a.poll

    if a.probe:
        return probe()
    if not a.project:
        sys.exit(f"name a project, or set default_project in {HOME / 'config.toml'}")
    project = resolve_project(a.project)
    if a.show_brief:
        context, add_dirs, brief = load_context(project)
        print(f"# {project}\n\n## Context map\n{context or '(none)'}\n\n## Readable folders\n" + "\n".join([str(project), *add_dirs])
              + f"\n\n## Digest (CLAUDE.md)\n{claude_md(add_dirs) or '(none)'}\n\n## Brief\n{brief or '(none)'}")
        if not (STATUS_DIR / f"{project.name}.md").is_file():
            print(c("33", f"\nno status file for {project.name} ({STATUS_DIR / (project.name + '.md')}): run /tactician-status in Claude Code"))
        return 0
    LOG_DIR.mkdir(exist_ok=True)
    pinned = None
    if a.replay:
        m = load_transcript(int(a.replay)) if a.replay.isdigit() else load_log(a.replay)
        rows = parse_transcript(m["raw_transcript"], a.t_from, a.t_to)
        snap = Path(a.replay).with_suffix(".context.json")
        pinned = json.loads(snap.read_text()) if not a.replay.isdigit() and snap.exists() else None
        if not pinned:
            print(c("33", f"{now()} no context snapshot for {a.replay}: this replay reads today's digest and brief, which may know the outcome"))
        start = local_time(m["start_time"])
        a.participants = a.participants or m.get("participants")  # a log replay keeps its run's participants unless --with
    else:  # ponytail: no calendar signal to pick the project, so say it loudly; Ctrl-C before the end archives nothing
        print(c("1", f"{now()} Tactician for {project.name}. Not this meeting's project? Ctrl-C and run: tactician <project>"))
        m, start = None, datetime.now().strftime("%Y-%m-%d %H:%M")  # warm-up: the board comes up now, Muesli's start replaces this
    base = f"tactician-{project.name}-{datetime.now().strftime('%Y%m%d-%H%M%S')}" + (f"-replay{m['id']}" if a.replay else "")
    name, n = base, 1
    while True:  # exclusive create: two runs started in the same second must not share a log
        try:
            log = open(LOG_DIR / (name + ".md"), "x"); break
        except FileExistsError:
            n += 1; name = f"{base}-{n}"
    opts = {k: v for k, v in vars(a).items() if k != "project" and v not in (None, False)}
    log.write(f"# {name}\nproject: {project}\nstarted: {datetime.now().isoformat(timespec='seconds')}\n"
              + (f"meeting: {m['id']} at {start}\n" if m else "") + f"args: {json.dumps(opts)}\n\n")
    session = Session(project, a.model, a.effort, name, log, a.show_transcript, provider=a.provider, before=start[:10] if a.replay else None,
                      pinned=pinned, chat=a.zoom_chat or bool(a.chat_replay))  # a replay's brief stops before the call it replays
    session.title = preset.get("label") or f"{project.name} call"  # the Muesli recording's title when Tactician starts it
    chat = ChatFeed() if a.zoom_chat and not a.replay else None
    chat_rows = parse_transcript(Path(a.chat_replay).read_text()) if a.chat_replay else []
    signal.signal(signal.SIGTERM, lambda *_: session.stop())  # Stop in the menu: as End on the board, with the wrap-up
    if not a.replay and not (STATUS_DIR / f"{project.name}.md").is_file():
        session.out(c("33", f"{now()} no status file for {project.name}: status questions go unanswered until /tactician-status has run (see tactician {project.name} --show-brief)"))
    url = serve_board(session, a.port)
    session.out(c("2", f"{now()} board: {url or 'no free port'}"))
    if url and sys.stdin.isatty():  # the configured Chrome profile, as an app window on the side monitor
        subprocess.Popen(["open", "-na", "Google Chrome", "--args", f"--profile-directory={CONFIG.get('browser_profile', 'Default')}", f"--app={url}"])
    prompter = None
    if a.prompter and not any((d / "Applications/Textream.app").exists() for d in (Path("/"), Path.home())):
        session.out(c("33", f"{now()} prompter: Textream is not installed (https://github.com/f/textream); the board has every line"))
    elif a.prompter:
        prompter = Prompter(session)
        session.out(c("2", f"{now()} prompter: the line to say shows in Textream, under the notch"))
    day0 = datetime.strptime(start[:10], "%Y-%m-%d")  # the model gets weekdays from this, never by computing them (it got 10-13 wrong)
    cal = ", ".join(f"{day0 + timedelta(d):%a %m-%d}" for d in range(-7, 15))
    ctx = f"[CONTEXT] Call date {start[:10]}." + (f" Participants: {a.participants}. Use their names instead of speaker labels." if a.participants else "") + (
        "" if a.replay else f" The call has not started yet; until its transcript arrives, {USER} may ask questions to prepare.")
    session.send(f"{ctx} Calendar: {cal}. Reply with the initial agenda.", label=ctx[10:])  # the console skips the calendar
    if sys.stdin.isatty():
        threading.Thread(target=typed_input, args=(session,), daemon=True).start()
    try:
        if a.replay:
            session.out(c("2", f"{now()} replaying {a.replay}: {len(rows)} lines at {a.speed:g}x into {project}"))
            feed = tail_replay(rows, a.speed)
            session.set_rec("recording")
        else:
            joined = active_meeting()  # a recording already running (an earlier call that never stopped it) is joined, not replayed
            owns = False  # Tactician started this recording, so ending the run ends it too
            if not joined:  # starting Tactician starts the recording, through Muesli's own Shortcuts action
                can = has_shortcut()
                session.set_rec("waiting", can_start=can)
                if not can:
                    session.out(c("33", f"{now()} Muesli is not recording and there is no '{SHORTCUT}' shortcut (make it once: tactician --make-shortcut): start the recording in Muesli"))
                elif start_recording(session.title):
                    owns = True
                    session.out(c("2", f"{now()} asked Muesli to start recording '{session.title}'"))
                else:
                    session.out(c("33", f"{now()} the '{SHORTCUT}' shortcut failed: start the recording in Muesli"))
            m = wait_for_recording(print)
            session.set_rec("recording")
            start = local_time(m["start_time"])
            session.out(c("2", f"{now()} recording detected: meeting {m['id']} (started {start})"))
            session.out(f"meeting: {m['id']} at {start}", log_only=True)  # after a status line, so no parser reads it as part of a note
            # replays never overwrite the record of a real meeting, so only a live run archives
            session.archive = MEETINGS_DIR / project.name / f"{datetime.now():%Y-%m-%d-%H%M}.md"
            session.header = f"# {project.name} meeting {start} (Muesli {m['id']})" + (f", with {a.participants}" if a.participants else "")
            # a run joining a recording in progress starts two minutes back (Muesli stamps the others' track ~34 s early):
            # on 2026-10-16 two restarts re-read everything since 08:30 and carried call 1's commitments into call 3
            skip = (datetime.now() - timedelta(seconds=120)).strftime("%H:%M:%S") if joined else None
            if skip:
                session.out(c("2", f"{now()} joined a recording running since {start}: transcript before {skip} is an earlier call, skipped"))
                with session.cond:
                    session.pending.append(f"[CONTEXT] This run joined a recording that has been running since {start[11:]}. "
                                           f"Transcript before {skip} belongs to an earlier call and is not shown; this call starts here.")
            session.owns_recording = owns or "tactician" in (m["title"] or "").lower() or m["title"] == session.title
            feed = tail_live(m["id"], print, skip_before=skip)
        last_row = time.time()
        # News from the agent sessions rides with the next slice. A replay reads them as of its own transcript clock: the
        # session files only grow, so it sees what the live run would have seen.
        day = start[:10]
        clock = (lambda rows: time.time()) if not a.replay else (lambda rows: datetime.strptime(
            f"{day} {rows[-1]['timestamp_label']}", "%Y-%m-%d %H:%M:%S").timestamp() if rows else last_upd)
        last_upd = time.time() if not a.replay else datetime.strptime(start, "%Y-%m-%d %H:%M").timestamp()
        echo, tracks = Echo(), Tracks()
        call_at = None  # live runs: the last time a call app (not Muesli) had the microphone
        looked, seen, why_not = 0, None, ""  # the meeting window: last look, fingerprint of the last image sent, why none
        shots = LOG_DIR / f"{name}.screens"  # every image the session saw, kept with the run's log
        for rows in feed:
            chatty = bool(chat and time.time() - chat.at > CHAT_S and chat.poll(session, shots))
            if chat_rows and rows:  # a replay's chat arrives on the transcript's clock
                due = [r for r in chat_rows if r["timestamp_label"] <= rows[-1]["timestamp_label"]]
                chat_rows = chat_rows[len(due):]
                if due:
                    with session.cond:
                        session.pending.append("[CHAT] New in the meeting chat:\n" + format_batch(due))
            if not a.replay and (session.look or time.time() - looked > SCREEN_S):
                looked, session.look = time.time(), False
                wid, title = call_window()
                if wid:
                    shots.mkdir(exist_ok=True)
                    f = shots / f"{datetime.now():%H%M%S}.jpg"
                    fp = capture_window(wid, f)
                    if fp and changed(fp, seen):
                        seen = fp
                        with session.cond:
                            session.screen = (title, f.read_bytes())
                        session.out(c("2", f"{now()} screen: {title} ({f.name})"))
                    else:
                        f.unlink(missing_ok=True)
                elif title != why_not and title != "no meeting window on screen":
                    session.out(c("33", f"{now()} screen: {title} (System Settings, Privacy, Screen Recording: allow the app that starts Tactician)"))
                why_not = title if not wid else ""
            if not a.replay and call_at is not False:
                if [u for u in mic_users() if not u.startswith("com.muesli")]:
                    call_at = time.time()
                elif call_at and time.time() - call_at > CALL_GONE_S:
                    call_at = False  # once: the recording ends, the feed with it, and the wrap-up follows
                    ok = stop_recording()
                    session.out(c("2" if ok else "33", f"{now()} the call app let go of the microphone: " + (
                        "asked Muesli to stop recording" if ok else f"stop the recording in Muesli (no '{STOP_SHORTCUT}' shortcut: tactician --make-shortcut)")))
            t = clock(rows)
            if t - last_upd > UPDATE_S:
                upd, last_upd = agent_activity(session.dirs, last_upd, until=t), t
                news = brief_news(session.brief_seen, session.brief_files)
                if news:
                    with session.cond:
                        session.pending.append("[UPDATE] New in the brief's files since your last look (the source of truth moved on):\n" + news)
                    session.out(c("2", f"{now()} update from the brief files: {news.count(chr(10)) + 1} lines"))
                if upd:
                    with session.cond:
                        session.pending.append(f"[UPDATE] What {USER} and their agent sessions said since your last look, newest last:\n" + upd)
                    session.out(c("2", f"{now()} update from the agent sessions: {upd.count(chr(10)) + 1} lines"))
            if not rows:  # a quiet poll: after STALL_S the board says the transcript has stopped
                if chatty:  # chat news goes out without waiting for speech
                    session.send_transcript([])
                if time.time() - last_row > STALL_S:
                    session.set_rec("stalled")
                continue
            last_row = time.time()
            session.set_rec("recording")
            track = tracks.check(rows)
            if track:
                at = rows[-1]["timestamp_label"]
                with session.cond:
                    session.pending.append(
                        f"[AUDIO] Since about {at} only the \"You\" track arrives: the other participants' audio is not being "
                        f"transcribed, and the microphone hears them through the speakers. Until a line from \"Others\" returns, "
                        f"a \"You\" line can be anyone: treat it as the room unless the content makes it certain {USER} is speaking."
                        if track == "lost" else f"[AUDIO] The other participants' track is back at {at}: \"You\" is {USER} again.")
                session.set_rec("recording", one_track=track == "lost", track_at=at)
                session.out(c("33", f"{now()} audio: the Others track is " + ("silent, only the mic is heard" if track == "lost" else "back")))
            rows = echo.keep(rows)
            if not rows:  # every line was the mic hearing the speakers
                continue
            session.send_transcript(rows)
        session.set_rec("ended")
        session.finish()
    except KeyboardInterrupt:  # Ctrl-C: no wrap-up; End on the board or Stop in the menu during a call: wrap up what it heard
        wrap = session.stop_asked and session.archive is not None
        print(c("2", f"\n{now()} " + ("ended, writing the wrap-up" if wrap else "interrupted, closing session")))
        if wrap and getattr(session, "owns_recording", False):  # the next call then gets a recording of its own
            ok = stop_recording()
            session.out(c("2" if ok else "33", f"{now()} " + ("asked Muesli to stop recording" if ok else "stop the recording in Muesli")))
        session.finish(wrapup=wrap, timeout=180 if wrap else 20)
    finally:
        if prompter:
            prompter.close()
        log.close()
    if session.rec.get("saved"):
        session.linger()
    return 0


if __name__ == "__main__":
    sys.exit(main())
