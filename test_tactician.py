"""Self-check: python3 test_tactician.py (stdlib only, no live meeting needed)."""
import os
import tempfile
import time
from datetime import datetime, timezone
from io import BytesIO
from unittest.mock import patch
os.environ["TACTICIAN_HOME"] = tempfile.mkdtemp()  # hermetic: never the machine's real tenant folder
import tactician as la
la.USER = "Alex"

SAMPLE = """[11:33:10] Speaker 1: About your PTO. originally you were talking about
[11:33:11] You: Ye ah
[11:33:15] Speaker 1: Uh. taking two weeks off fully
continuation line of the same segment

[11:35:10] Others: well from my perspective: fine
[11:36:00] You:
"""

rows = la.parse_transcript(SAMPLE)
assert [r["speaker"] for r in rows] == ["Speaker 1", "You", "Speaker 1", "Others"], rows
assert rows[2]["text"] == "Uh. taking two weeks off fully continuation line of the same segment"
assert rows[3]["text"] == "well from my perspective: fine"  # colon inside text survives
assert la.parse_transcript(SAMPLE, "11:33:11", "11:33:15") == rows[1:3]

la.POLL_S = 0.05
t = time.time()
batches = list(la.tail_replay(rows, speed=1000))
assert sum(len(b) for b in batches) == 4 and time.time() - t < 2, batches

assert la.format_batch(rows[:1]) == "[11:33:10] Speaker 1: About your PTO. originally you were talking about"
assert la.format_batch([{**rows[0], "backlog": True}]).startswith("[BACKLOG]\n[11:33:10]")

class FakeOut:
    def __init__(self): self.lines = []
    def write(self, s): self.lines.append(s)
    def flush(self): pass
import threading
def fake(ended=False):
    s = la.Session.__new__(la.Session); s.log = FakeOut(); s.ended = ended; s.wrapup = ""
    s.items, s.n_say, s.n_agenda, s.n_commit, s.events, s.items_log, s.cond = {}, 0, 0, 0, [], FakeOut(), threading.Condition()
    s.pending, s.screen, s.look, s.closed = [], None, False, threading.Event()
    s.say_origins = {}
    s.rec, s.title = {"state": "recording", "since": "", "can_start": False}, "proj call"
    s.change = None
    s.model_status = {"provider": "anthropic", "model": "sonnet", "available": True}
    return s
s = fake()
s._note("..."); s._note("  "); assert s.log.lines == [], "silence must be suppressed"
s._note("ANSWER: not in the SOW (SOW.md, Scope)"); assert any("ANSWER" in l for l in s.log.lines)  # plain text still logs
print("ok")

# board replies: say items persist with ids, agenda ranks, done retires, the [BOARD] line tells the model what is open
s = fake()
s._note('```json\n{"say": [{"lines": ["WRONG: you promised it today", "Say: ready for Pat today", ""], "importance": 3, "source": "brief"}],'
        ' "agenda": [{"id": "a1", "text": "Search ready for Pat", "rank": 1}, {"text": "Dana items", "rank": 2}]}\n```')
assert s.items["s1"]["importance"] == 3 and s.items["s1"]["lines"] == ["WRONG: you promised it today", "Say: ready for Pat today"], s.items
assert s.items["a1"]["rank"] == 1 and s.items["a2"]["text"] == "Dana items", s.items
assert "NOTE\nNOTE: [3] s1 WRONG: you promised it today | Say: ready for Pat today (brief)\n" in "".join(s.log.lines), s.log.lines
assert s.board_line() == '[BOARD] say: s1 "WRONG: you promised it today Say:"; agenda: a1 "Search ready for Pat", a2 "Dana items"', s.board_line()
s._note('{"done": ["s1", "nope"], "agenda": [{"id": "a2", "rank": 1}]}')
assert "s1" not in s.items and s.items["a2"]["rank"] == 1 and s.board_line() == '[BOARD] say: none; agenda: a2 "Dana items", a1 "Search ready for Pat"'
assert [e["kind"] for e in s.events] == ["add", "agenda", "agenda", "agenda", "agenda", "done"], [e["kind"] for e in s.events]
assert s.items["a1"]["rank"] == 2, s.items
s._note('{"say": [{"lines": ["old"], "importance": 1}]}'); s.items["s2"]["born"] -= 300; s.expire(); assert "s2" not in s.items
# notes: a second list, shown under Say; same ids and lifecycle, never red, logged and listed as notes
n = fake()
n._note('{"say": [{"lines": ["Yes, same code for every client"], "importance": 2}], '
        '"note": [{"lines": ["Prod stays one project per client"], "importance": 3, "source": "brief"}, {"lines": ["a"]}, {"lines": ["b"]}]}')
assert n.items["s2"]["note"] and n.items["s2"]["importance"] == 2 and "note" not in n.items["s1"] and "s4" not in n.items, n.items
assert "NOTE: [2] s2 (notes pane) Prod stays one project per client (brief)" in "".join(n.log.lines), n.log.lines
assert n.board_line().startswith('[BOARD] say: s1 "Yes, same code for every client", s2 (note) "Prod stays'), n.board_line()
n.items["s2"]["born"] -= 300; n.expire(); assert "s2" not in n.items and "s1" in n.items
assert la.parse_items("...") is None and la.parse_items("NOTE: x") is None and la.parse_items("[1]") is None
assert la.parse_items('{"say": [{"lines": ["a\tb\nc"]}]}') == {"say": [{"lines": ["a\tb\nc"]}]}
assert la.parse_items('Here you go: {"say": []}') == {"say": []}
assert la.parse_items('Here you go: {"note": []}') == {"note": []}
assert la.parse_items('Wrap-up: see `{"a": 1}`.') is None
assert la.parse_items('[{"say": []}]') is None
assert la.parse_items('```json\n{"say": []}\n```') == {"say": []}
# a raised agenda item stays, struck through: out of the ranking, listed as raised, reopened by a re-rank
s._note('{"done": ["a2"]}')
assert "done" in s.items["a2"] and s.events[-1] == {**s.events[-1], "kind": "done", "id": "a2", "pane": "agenda", "done": s.items["a2"]["done"]}
assert s.board_line() == '[BOARD] say: none; agenda: a1 "Search ready for Pat"; raised: a2 "Dana items"', s.board_line()
assert not s.retire("a2", "done")  # struck once
s._note('{"agenda": [{"text": "PTO plan", "rank": 1}]}')
assert (s.items["a3"]["rank"], s.items["a1"]["rank"]) == (1, 2) and [e["id"] for e in s.events[-2:]] == ["a3", "a1"], s.events[-2:]
s._note('{"agenda": [{"id": "a2", "rank": 1}]}')
assert "done" not in s.items["a2"] and [s.items[i]["rank"] for i in ("a2", "a3", "a1")] == [1, 2, 3], s.items
# The user's direct questions: typed in the console, or typed or clicked on the board
sent = []; s.send = lambda text, label=None, priority=None, image=None, batch="": sent.append((text, label) + ((image,) if image else ())) or True
assert s.ask("  is it   in the SOW? ") and sent[-1] == ("[USER] is it in the SOW?", "you asked: is it in the SOW?"), sent
assert s.ask("", "s3", "Quick Search\n backend built") and sent[-1][0] == '[USER] About s3 "Quick Search backend built": more detail, the facts behind it'
assert not s.ask("   ") and len(sent) == 2
s.rec["state"] = "waiting"  # asked before Muesli records: the model is told it has heard nothing
assert s.ask("give me some input") and "not transcribing" in sent[-1][0], sent[-1]
s.rec["state"] = "recording"
# commitments: ids c1.., an id from another pane is not reused, an unchanged text is not re-sent, done withdraws one
s._note('{"commit": [{"text": "Send Sam the extensions doc Fri 10-10"}, {"id": "a1", "text": "Size Dana items"}, {"id": "c1", "text": "Send Sam the extensions doc Fri 10-10"}]}')
assert [(i["id"], i["text"]) for i in s.items.values() if i["pane"] == "commit"] == [("c1", "Send Sam the extensions doc Fri 10-10"), ("c2", "Size Dana items")], s.items
assert s.items["a1"]["pane"] == "agenda" and [e["kind"] for e in s.events].count("commit") == 2
assert s.board_line().endswith('; commitments: c1 "Send Sam the extensions doc Fri 10-10", c2 "Size Dana items"'), s.board_line()
s._note('{"done": ["c2"]}'); assert "c2" not in s.items and s.events[-1]["kind"] == "done"
# The user's verdicts from the board: done retires as the model would, wrong removes and tells the model with the next slice
s._note('{"say": [{"lines": ["Pat gets it Friday"], "importance": 2}]}'); sid = f"s{s.n_say}"
assert s.mark(sid, "wrong") and sid not in s.items and s.events[-1] == {**s.events[-1], "kind": "wrong", "id": sid, "pane": "say", "by": "user"}
assert s.pending == [f'[WRONG] Alex marked {sid} wrong: "Pat gets it Friday"'], s.pending
assert s.mark("a3", "done") and "done" in s.items["a3"] and s.events[-1]["by"] == "user"
assert not s.mark("a3", "maybe") and not s.mark("nope", "wrong") and len(s.pending) == 1
s._note('{"say": [{"lines": ["Cost is 4 cents"], "importance": 1}]}'); s.mark(f"s{s.n_say}", "wrong", " cost is  3.5 cents now ")
assert s.pending.pop() == f'[WRONG] Alex marked s{s.n_say} wrong: "Cost is 4 cents" His reason: cost is 3.5 cents now', s.pending
s.show_transcript = False
s.transcript = []
def record_slice(turn):
    message = s._turn_message(turn, s.board_line())["message"]["content"]
    sent.append((message[0]["text"] if turn.image else message, None, turn.image))
s._enqueue = record_slice
assert s.send_transcript([{"timestamp_label": "10:00:00", "speaker": "You", "text": "hi"}])
assert sent[-1][0].startswith(f'[10:00:00] You: hi\n[WRONG] Alex marked {sid} wrong: "Pat gets it Friday"\n[BOARD] ') and s.pending == [], sent[-1]
s._note('{"look": true}'); assert s.look  # the model asks to see the screen
s.screen = ("Meet - abc", b"jpg"); s.send_transcript([{"timestamp_label": "10:00:01", "speaker": "Others", "text": "as you can see"}])
assert "[SCREEN] The meeting window (Meet - abc)" in sent[-1][0] and sent[-1][2] == b"jpg" and s.screen is None, sent[-1]
assert la.changed(None, b"a") and not la.changed(bytes(30), bytes(30)) and la.changed(bytes(30), bytes([200]) * 30)
assert la.CALL_WINDOW.search("Meet - abc-defg-hij") and not la.CALL_WINDOW.search("Google Meet notes - Docs")
# pacing: three say items a reply, loudest first; an answer to the user's question stays up longer than a note
s = fake()
s._note('{"say": [' + ", ".join(f'{{"lines": ["note {i}"], "importance": {1 + (i == 4)}}}' for i in range(5)) + "]}")
assert [i["lines"][0] for i in s.items.values() if i["pane"] == "say"] == ["note 4", "note 0", "note 1"], s.items
s._note('{"say": [{"lines": ["the answer"], "importance": 2}]}', question="[USER] What is the answer?"); ans = f"s{s.n_say}"
s._note('{"say": [{"lines": ["a note"], "importance": 2}]}'); note = f"s{s.n_say}"
assert s.items[ans].get("answer") and not s.items[note].get("answer")
s.items[ans]["born"] -= 300; s.items[note]["born"] -= 300; s.expire()
assert ans in s.items and note not in s.items
s.items[ans]["born"] -= 700; s.expire(); assert ans not in s.items
print("board ok")

with patch("urllib.request.urlopen", return_value=BytesIO(b'{"data": {"usage": 1.25}}')) as fetch:
    assert la.openrouter_usage("test-key") == 1.25
    req = fetch.call_args.args[0]
    assert req.full_url == "https://openrouter.ai/api/v1/key" and req.get_method() == "GET"
    assert req.get_header("Authorization") == "Bearer test-key" and fetch.call_args.kwargs == {"timeout": 10}
with patch("urllib.request.urlopen", side_effect=TimeoutError):
    assert la.openrouter_usage("test-key") is None

with patch("urllib.request.urlopen", return_value=BytesIO(b'''{"data":[{"id":"test/model","pricing":{
    "prompt":"0.000003","completion":"0.000015","input_cache_read":"0.0000003","input_cache_write":"0.00000375"
}}]}''')) as fetch:
    prices = la.openrouter_prices("test/model")
    tokens = dict(input_tokens=1000, output_tokens=400, cache_read_input_tokens=5000, cache_creation_input_tokens=400)
    assert la.openrouter_turn_cost(tokens, prices) == la.Decimal("0.012")
    assert la.openrouter_prices("test/model") == prices
    fetch.assert_called_once_with("https://openrouter.ai/api/v1/models", timeout=10)
la.openrouter_pricing.cache_clear()
with patch("urllib.request.urlopen", side_effect=TimeoutError):
    fallback = la.openrouter_prices("google/gemini-4-neon")
    assert la.openrouter_turn_cost(dict(input_tokens=1000, output_tokens=600), fallback) == la.Decimal("0.012")
    assert la.openrouter_prices("unknown/model") is None
la.openrouter_pricing.cache_clear()

# audio: the mic hearing the speakers is dropped, the user's own words are kept, a dead Others track is noticed
row = lambda t, who, text: {"timestamp_label": t, "speaker": who, "text": text}
e = la.Echo()
kept = e.keep([row("08:31:29", "Others", "Yeah, guys, so as per yesterday's call we had hiccups."),
               row("08:32:00", "You", "Yeah, guys, so--"), row("08:32:05", "You", "As per yesterday's call, we..."),
               row("08:32:09", "You", "One of the solutions we discussed was the cache."), row("08:32:10", "You", "Okay.")])
assert [r["text"] for r in kept] == ["Yeah, guys, so as per yesterday's call we had hiccups.",
                                     "One of the solutions we discussed was the cache.", "Okay."], kept
assert e.keep([row("08:35:00", "You", "As per yesterday's call, we...")]), "an Others line over 90 s back is no longer an echo source"
t = la.Tracks()
assert t.check([row("09:00:00", "Others", "here is the architecture"), row("09:02:00", "You", "what about tenants")]) is None
assert t.check([row("09:03:01", "You", "so the data flows into the store")]) == "lost" and t.lost
assert t.check([row("09:04:00", "Others", "Bye.")]) is None and t.lost  # a lone word does not bring it back
assert t.check([row("09:05:00", "Others", "can everyone see my screen")]) == "back" and not t.lost
# a run joining a recording in progress skips the earlier call's transcript on its first poll
polls = iter([([row("08:31:00", "You", "old call")] * 5 + [row("09:02:30", "Others", "new call starts"), row("09:02:31", "You", "hello")] * 3, "recording"),
              ([row("08:40:00", "You", "late row, kept")], "ended")])
def numbered(batch):
    rows, st = batch
    return [{**r, "id": n} for n, r in enumerate(rows, 1)], st
real_poll, la.poll = la.poll, lambda mid, after: numbered(next(polls))
got = [b for b in la.tail_live(63, lambda *_: None, skip_before="09:02:00")]
la.poll = real_poll
assert [r["text"] for r in got[0]] == ["new call starts", "hello"] * 3 and got[0][0].get("backlog") and got[1][0]["text"] == "late row, kept", got
print("audio ok")

# the page server: a snapshot of open items, then the live stream
import urllib.request
s = fake(); s._note('{"say": [{"lines": ["Quick Search backend is built"], "importance": 2, "source": "digest"}]}')
url = la.serve_board(s, 8790); assert url.startswith("http://127.0.0.1:879"), url
assert b"board/index.html" in urllib.request.urlopen(url, timeout=2).read() or la.BOARD_HTML.exists()
r = urllib.request.urlopen(url + "events", timeout=1); first = r.readline().decode()
assert first.startswith("data: ") and '"s1"' in first and '"add"' in first, first
r.readline()  # the blank line that ends the snapshot event
assert '"kind": "rec"' in r.readline().decode(); r.readline()
assert '"kind": "model"' in r.readline().decode(); r.readline()  # the active model is in the snapshot too
try:
    extra = r.readline()
except TimeoutError:
    extra = b""
assert not extra.startswith(b"data: "), extra  # the snapshot is not followed by a replay of the history
# POST /ask needs the run's token (only the page has it) and a local Host (no DNS rebinding)
import json, urllib.error
def http(path, body=None, host=None):
    req = urllib.request.Request(url + path, data=None if body is None else json.dumps(body).encode(), headers={"Host": host} if host else {})
    try:
        return urllib.request.urlopen(req, timeout=2).status
    except urllib.error.HTTPError as e:
        return e.code
asked = []; s.ask = lambda q, iid="", text="": asked.append((q, iid, text)) or True
page = urllib.request.urlopen(url, timeout=2).read().decode()
assert la.BoardHandler.token in page and "__TACTICIAN_TOKEN__" not in page
assert http("ask", {"token": "nope", "q": "x"}) == 403 and http("ask", {"token": "\u00e9", "q": "x"}) == 403 and http("ask", {}) == 403
assert http("ask", {"token": la.BoardHandler.token, "q": "x"}, host="evil.example:8790") == 403 and http("", host="evil.example") == 403
assert not asked
assert http("ask", {"token": la.BoardHandler.token, "q": "why", "id": "s1", "text": "t"}) == 204 and asked == [("why", "s1", "t")], asked
models_url = "models?token=" + la.BoardHandler.token
assert http("models") == 403 and http(models_url, host="evil.example:8790") == 403
switches = []; s.switch_model = lambda p, m: switches.append((p, m)) or True
change = {"provider": "anthropic", "model": "opus"}
assert http("model", {"token": "nope", **change}) == 403
assert http("model", {"token": la.BoardHandler.token, **change}, host="evil.example:8790") == 403 and not switches
assert http("model", {"token": la.BoardHandler.token, **change}) == 204 and switches == [("anthropic", "opus")]
s.switch_model = lambda *_: 409
assert http("model", {"token": la.BoardHandler.token, **change}) == 409
s.switch_model = lambda *args: switches.append(args) or 409
retry_request = {**change, "id": "s1"}
assert http("retry", {"token": "nope", **retry_request}) == 403 and len(switches) == 1
assert http("retry", {"token": la.BoardHandler.token, **retry_request}) == 409
assert switches[-1] == ("anthropic", "opus", "s1")
s.mark = lambda iid, verdict, note="": verdict in ("done", "wrong")
assert http("mark", {"token": la.BoardHandler.token, "id": "s1", "verdict": "wrong"}) == 204
assert http("mark", {"token": "nope", "id": "s1", "verdict": "wrong"}) == 403 and http("other", {"token": la.BoardHandler.token}) == 403
stopped = []; s.stop = lambda: stopped.append(1) or True  # End on the board: token-guarded like the rest
assert http("stop", {"token": "nope"}) == 403 and not stopped and http("stop", {"token": la.BoardHandler.token}) == 204 and stopped
s._note('{"commit": [{"text": "Send the doc"}]}')
r = urllib.request.urlopen(url + "events", timeout=1); snap = [r.readline().decode() for _ in range(6)]
assert any('"kind": "commit"' in l and '"c1"' in l for l in snap), snap  # the snapshot carries commitments too
# Muesli's state: an event only on a change, and in every snapshot; /record only when a shortcut can start it
assert '"kind": "rec"' in snap[4] and '"recording"' in snap[4], snap
n = len(s.events); s.set_rec("recording"); assert len(s.events) == n
s.set_rec("waiting", can_start=False); s.set_rec("waiting"); assert [e["state"] for e in s.events[n:]] == ["waiting"], s.events[n:]
assert http("record", {"token": la.BoardHandler.token}) == 403
recorded = []; la.start_recording = lambda title: recorded.append(title) or True; s.rec["can_start"] = True
assert http("record", {"token": la.BoardHandler.token}) == 204 and recorded == ["proj call"], recorded
assert http("record", {"token": "nope"}) == 403 and len(recorded) == 1
t = fake(ended=True); t.stop_asked = False; la.Session.stop(t); assert not t.stop_asked  # a wrap-up under way is left alone
t = fake(); t.stop_asked = False
try:  # stop() interrupts main() the way Ctrl-C does, once
    la.Session.stop(t); time.sleep(2); raise AssertionError("stop sent no SIGINT")
except KeyboardInterrupt:
    pass
la.Session.stop(t); time.sleep(0.6); assert t.stop_asked
print("server ok")

assert la.load_context(la.Path("/nonexistent/project")) == ("", [], "")
print("context ok")

import tempfile
tmp = la.Path(tempfile.mkdtemp()); (tmp / "proj").mkdir(); (tmp / "p1").mkdir()
la.CONTEXT_DIR = tmp / "contexts"; la.CONTEXT_DIR.mkdir()
la.STATUS_DIR = tmp / "status"  # absent at first: a tenant without a status hub still runs
(tmp / "p1" / "notes.md").write_text("l1\nl2\nl3\n")
(la.CONTEXT_DIR / "proj.md").write_text(f"add-dir: {tmp}/p1\nbrief: {{project}}/../p1/notes.md:2\nbrief: {tmp}/missing.md\nmap text\n")
assert la.load_context(tmp / "proj") == ("map text", [str(tmp / "p1")], "--- notes.md ---\nl1\nl2"), la.load_context(tmp / "proj")
la.DIGESTS_DIR = tmp / "digests"; la.DIGESTS_DIR.mkdir(); (la.DIGESTS_DIR / "chat.md").write_text("new ask\n" * 130)
assert la.load_context(tmp / "proj")[2].endswith("--- chat.md ---\n" + "new ask\n" * 119 + "new ask")  # newest 120 lines
(la.DIGESTS_DIR / "chat.md").unlink()
# the status hub: this project's file whole and first, every other project's summary block, no context map line needed
la.STATUS_DIR.mkdir(); (la.STATUS_DIR / "proj.md").write_text("Status: search built\n" + "detail\n" * 20)
(la.STATUS_DIR / "other.md").write_text("Status: export blocked\n" + "more\n" * 20)
b = la.load_context(tmp / "proj")[2]
assert b.startswith("--- status: proj ---\nStatus: search built\n" + "detail\n" * 20 + "\n--- status: other ---\nStatus: export blocked\n" + "more\n" * 6 + "more\n\n--- notes.md ---"), b
assert la.status_files(tmp / "proj") == [(la.STATUS_DIR / "proj.md", None), (la.STATUS_DIR / "other.md", la.STATUS_HEAD)]
assert la.brief_files(tmp / "proj")[2:] == la.status_files(tmp / "proj")  # re-read during the call like any brief file
(la.STATUS_DIR / "proj.md").unlink(); (la.STATUS_DIR / "other.md").unlink()
seen, files = {}, la.brief_files(tmp / "proj")[:2]
assert [(p.resolve(), n) for p, n in files] == [((tmp / "p1" / "notes.md").resolve(), 2), ((tmp / "missing.md").resolve(), None)], files
assert la.brief_news(seen, files) == ""  # the first look only records what the call started with
(tmp / "p1" / "notes.md").write_text("l1\nl1b\nl2\n")
assert la.brief_news(seen, files) == "--- notes.md ---\nl1b" and la.brief_news(seen, files) == ""  # within the line limit
(tmp / "missing.md").write_text("born mid-call\n"); assert la.brief_news(seen, files) == "--- missing.md ---\nborn mid-call"
la.LOOKUP = ""; assert la.lookup_prompt() == (None, "")
la.LOOKUP = str(tmp / "p1" / "notes.md"); assert la.lookup_prompt() == (None, "")  # not executable
os.chmod(la.LOOKUP, 0o755); allow, text = la.lookup_prompt()
assert allow == f"Bash({la.LOOKUP}:*)" and text.startswith("[LOOKUP]"), (allow, text)
la.LOOKUP = ""
(tmp / "p1" / "CLAUDE.md").write_text("digest\n")
assert la.claude_md([str(tmp / "p1"), str(tmp / "proj")]) == f"--- {tmp}/p1/CLAUDE.md ---\ndigest", la.claude_md([str(tmp / "p1")])
la.MEETINGS_DIR = tmp / "meetings"; assert la.last_wrapup(tmp / "proj") == ""
(la.MEETINGS_DIR / "proj").mkdir(parents=True)
(la.MEETINGS_DIR / "proj" / "2026-10-01-1000.md").write_text("old"); (la.MEETINGS_DIR / "proj" / "2026-10-07-1133.md").write_text("new\n")
assert la.last_wrapup(tmp / "proj") == "new"
(la.MEETINGS_DIR / "proj" / "2026-10-07-1133-packet-general.md").write_text("packet")
assert la.last_wrapup(tmp / "proj") == "new"  # packets sit next to the wrap-up and sort after it
rv = tmp / "rv"; la.ROOTS = [rv]; (rv / "lane-a").mkdir(parents=True); (rv / "lane-b").mkdir()
(la.MEETINGS_DIR / "lane-a").mkdir(); (la.MEETINGS_DIR / "lane-a" / "2026-10-08-0948.md").write_text("lane-a call")
(la.MEETINGS_DIR / "rv").mkdir(); (la.MEETINGS_DIR / "rv" / "2026-10-09-1000.md").write_text("general call")
assert la.last_wrapup(rv / "lane-b") == "general call" and la.last_wrapup(rv) == "general call"
assert la.last_wrapup(rv / "lane-b", before="2026-10-09") == "lane-a call"  # one stream across a root's projects
assert la.last_wrapup(tmp / "proj") == "new"  # a project under no root reads only its own
s2 = fake(ended=True); s2.post = []
s2._note('{"say": [{"lines": ["in flight"], "importance": 1}]}'); s2._note("Flagged: x\nCommitments: y"); s2._note("## ACME-SEARCH\n1. do x\n## general\n1. do y")
assert s2.post == ["Flagged: x\nCommitments: y", "## ACME-SEARCH\n1. do x\n## general\n1. do y"] and "s1" in s2.items, s2.post  # items in flight are not the wrap-up
assert la.split_packets(s2.post[1]) == {"acme-search": "1. do x", "general": "1. do y"}, la.split_packets(s2.post[1])
assert la.split_packets("no sections") == {}
# the end: the board's done event carries the wrap-up and the packets, so End shows them instead of closing the window
class FakeP:
    stdin = FakeOut(); stdin.close = lambda: None
    def poll(self): return None
    def wait(self, timeout=None): return 0
s3 = fake(); s3.post = []; s3.stderr, s3.out = FakeOut(), s3.log.write
s3.active = la.Child(FakeP(), "openrouter", "custom/id", session_id="x", turns=1)
s3.children = [s3.active]
s3.active.reader = threading.Thread(); s3.active.reader.start()
s3.stderr.close = s3.items_log.close = lambda: None
s3.archive, s3.header, s3.cwd = la.MEETINGS_DIR / "rv" / "2026-10-19-1130.md", "# call", tmp
s3.openrouter_key, s3.openrouter_start = "test-key", 1.0
s3.openrouter_estimate, s3.openrouter_unpriced = la.Decimal(0), False
s3._ask_after = lambda msg, *a: "## general\n1. do y" if msg.startswith("[PACKETS]") else "Flagged: x"
la.time.sleep, sleep = (lambda *_: None), la.time.sleep
with patch.object(la, "openrouter_usage", return_value=1.25):
    s3.finish()
la.time.sleep = sleep
assert f" done: 1 turns, OpenRouter $0.250 (usage can lag about a minute); resume with: cd {tmp} && ANTHROPIC_BASE_URL=" in s3.log.lines[-1]
assert "ANTHROPIC_BASE_URL=https://openrouter.ai/api" in s3.log.lines[-1]
assert " claude --resume x" in s3.log.lines[-1] and "test-key" not in s3.log.lines[-1]
done = s3.events[-1]
assert done["kind"] == "rec" and done["state"] == "done" and done["wrapup"] == "Flagged: x" and done["packets"] == {"general": "1. do y"}, done
print("brief ok")

# Model list reads the same key as provider_env, with no network or real Claude.
from queue import Queue
keyfile = tmp / "openrouter.env"
with patch.object(la, "CODEX_BIN", None), patch.dict(os.environ, {
        "OPENROUTER_API_KEY": "", "TACTICIAN_OPENROUTER_ENV": str(keyfile)}):
    assert la.openrouter_key() is None and list(la.model_choices()) == ["anthropic"]
    assert [m["id"] for m in la.model_choices()["anthropic"]] == ["sonnet", "opus", "haiku"]
    assert list(json.load(urllib.request.urlopen(url + models_url, timeout=2))) == ["anthropic"]
    keyfile.write_text('export OPENROUTER_API_KEY="file-key"\n')
    assert la.provider_env("openrouter", "any/id")["ANTHROPIC_AUTH_TOKEN"] == "file-key"
    shortlist = json.load(urllib.request.urlopen(url + models_url, timeout=2))["openrouter"]
    assert [m["id"] for m in shortlist] == [
        "google/gemini-4-neon", "google/gemini-4-hydrogen", "moonshotai/kimi-k3.1-pro",
        "minimax/minimax-m4", "qwen/qwen4-max", "z-ai/glm-5.4", "deepseek/deepseek-v4-pro", "deepseek/deepseek-v4.1-flash",
    ] and all(m["label"] and m["note"] for m in shortlist)
    ranked = tmp / "ranked.toml"
    ranked.write_text("""[[anthropic]]
id = "haiku"
accept = 0.9
[[anthropic]]
id = "opus"
accept = 0
[[openrouter]]
id = "test/model"
accept = 0.95
[[openrouter]]
id = "test/untested"
[[openrouter]]
id = "test/invalid"
accept = true
""")
    codex_choices = [{"id": "", "label": "Configured default", "accept": 0.9}]
    with patch.object(la, "MODELS_FILE", ranked), patch.object(la, "codex_models", return_value=codex_choices):
        picker = json.load(urllib.request.urlopen(url + models_url + "&view=picker", timeout=2))
        assert picker["normal"] == json.load(urllib.request.urlopen(url + models_url, timeout=2))
        assert list(picker["normal"]) == ["anthropic", "openrouter", "codex"]
        assert [[m["id"] for m in group] for group in picker["normal"].values()] == [
            ["sonnet", "opus", "haiku"], ["test/model", "test/untested", "test/invalid"], [""],
        ]
        assert [(m["provider"], m["id"], m["accept"]) for m in picker["retry"]] == [
            ("openrouter", "test/model", 0.95), ("anthropic", "haiku", 0.9), ("codex", "", 0.9),
            ("anthropic", "opus", 0), ("anthropic", "sonnet", None),
            ("openrouter", "test/untested", None), ("openrouter", "test/invalid", None),
        ]
    invalid = tmp / "models.toml"
    with patch.object(la, "MODELS_FILE", invalid):
        for source in ("[openrouter]\nid = 'bad'\n", "[[openrouter]]\nid = 123\n", "openrouter = ['bad']",
                       "[[openrouter]]\nid = 'test/model'\nnote = 2026-12-11"):
            invalid.write_text(source)
            assert la.model_choices()["openrouter"] == []
    with patch.dict(os.environ, {"OPENROUTER_API_KEY": "env-key"}):
        assert la.openrouter_key() == "env-key"


class StreamP(FakeP):
    def __init__(self, cmd, **opts):
        self.cmd, self.opts = cmd, opts
        self.input, self.output = Queue(), Queue()
        self.stdin = FakeOut()
        self.stdin.write = lambda line: self.input.put(json.loads(line))
        self.stdin.close = self.close
        self.stdout = self
        self.returncode = None
        self.exit = threading.Event()
        self.final_cost = None

    def __iter__(self):
        return iter(self.output.get, None)

    def emit(self, **event):
        self.output.put(json.dumps(event))

    def close(self):
        if self.returncode is None:
            self.returncode = 0
            self.emit(type="assistant", message={"content": [{"type": "text", "text": '{"done":["a1"]}'}]})
            if self.final_cost is not None:
                self.result(cost=self.final_cost)
            self.output.put(None)
            self.exit.set()

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        if not self.exit.wait(timeout):
            raise la.subprocess.TimeoutExpired(self.cmd, timeout)
        return self.returncode

    terminate = kill = close

    def result(self, text=None, cost=0, error=False):
        if text:
            self.emit(type="assistant", message={"content": [{"type": "text", "text": text}]})
        self.emit(type="result", subtype="error_during_execution" if error else "success", is_error=error, total_cost_usd=cost)

    def message(self):
        return self.input.get(timeout=2)["message"]["content"]


def switch(session, provider, model, *args):
    t = threading.Thread(target=session.switch_model, args=(provider, model, *args), daemon=True)
    t.start()
    return t


def joined(t):
    t.join(2)
    assert not t.is_alive()


started = Queue()
def spawn(*args, **kw):
    child = StreamP(*args, **kw)
    started.put(child)
    return child


with patch.dict(os.environ, {"OPENROUTER_API_KEY": "test-key"}), patch.object(la, "CLAUDE_BIN", "claude-fake"), \
        patch.object(la, "openrouter_pricing", return_value={}), \
        patch.object(la.subprocess, "Popen", side_effect=spawn), patch.object(la, "openrouter_usage", side_effect=[1., 1.25]) as usage:
    la.LOG_DIR.mkdir(exist_ok=True)
    session = la.Session(tmp / "proj", "sonnet", "medium", "test-picker", FakeOut(), False, before="2026-12-11")
    p = started.get(timeout=2)
    assert session.switch_model("openrouter", "-x") is False and started.empty()
    t = switch(session, "anthropic", "opus")
    request = p.input.get(timeout=2)
    assert request == {"type": "control_request", "request_id": request["request_id"],
                       "request": {"subtype": "set_model", "model": "opus"}}
    assert session.model_status["switching"] == "anthropic/opus" and session.model_status["model"] == "sonnet"
    p.emit(type="control_response", response={"subtype": "success", "request_id": "unrelated"})
    p.emit(type="control_response", response={"subtype": "success", "request_id": request["request_id"]})
    joined(t)
    assert session.active.p is p and session.model_status["model"] == "opus" and p.poll() is None
    assert all("spend" not in e for e in session.events if e["kind"] == "model")
    with patch.object(la, "SWITCH_TIMEOUT", 0.05):
        t = switch(session, "anthropic", "haiku")
        request = p.input.get(timeout=2)
        joined(t)
    assert session.model_status["model"] == "opus" and "timed out" in session.model_status["error"]
    p.emit(type="control_response", response={"subtype": "success", "request_id": request["request_id"]})
    with session.cond:
        assert session.cond.wait_for(lambda: session.model_status["model"] == "haiku", timeout=2)
    assert session.model_status["available"]

    full_note = "Full board text carries on beyond the first six words"
    session._note(json.dumps({"agenda": [{"id": "a1", "text": "Talk about search"}],
                              "say": [{"lines": ["Wrong date"]}], "note": [{"lines": [full_note]}]}))
    session.send_transcript(rows[:2])
    assert la.format_batch(rows[:2]) in p.message()
    p.result(cost=0.01)
    session.mark("s1", "wrong", "corrected")
    wrong = session.pending[0]
    t = switch(session, "openrouter", "bad/id")
    bad = started.get(timeout=2)
    handoff = bad.message()
    assert handoff.startswith("[HANDOFF]") and la.format_batch(rows[:2]) in handoff and full_note in handoff
    assert handoff.count(wrong) == 1 and p.poll() is None and bad.opts["cwd"] == p.opts["cwd"]
    assert p.cmd[p.cmd.index("--append-system-prompt") + 1] == bad.cmd[bad.cmd.index("--system-prompt") + 1]
    assert bad.opts["env"]["ENABLE_TOOL_SEARCH"] == "false" and bad.opts["env"]["ANTHROPIC_MODEL"] == "bad/id"
    assert session.switch_model("anthropic", "opus") == 409
    assert session.ask("what about search?") and p.message().startswith("[USER] what about search?")
    bad.result('{"done":["a1"]}', error=True)
    joined(t)
    assert bad.poll() == 0 and session.active.p is p and session.model_status["available"] and "failed" in session.model_status["error"]
    assert "done" not in session.items["a1"] and session.pending == [wrong]
    p.result('{"say":[{"lines":["Old model can answer"]}]}', cost=0.02)

    t = switch(session, "openrouter", "custom/recovery")
    good = started.get(timeout=2)
    assert good.message().count(wrong) == 1
    assert session.ask("answered before switch") and p.message().startswith("[USER] answered before switch")
    p.result('{"say":[{"lines":["Answer before takeover"]}]}', cost=0.03)
    session.mark("s2", "wrong", "incorrect context")
    late_wrong = session.pending[-1]
    session.send_transcript(rows[2:])
    old_slice = p.message()
    assert late_wrong in old_slice and wrong in old_slice
    p.result(cost=0.04)
    assert session.ask("answered after switch") and p.message().startswith("[USER] answered after switch")
    p.emit(type="assistant", message={"content": [{"type": "text", "text": '{"say":[{"lines":["Discard this partial answer"]}]}'}]})
    p.final_cost = 0.06
    good.result('{"note":[{"lines":["Replacement caught up"]}]}', cost=0.05)
    joined(t)
    assert session.model_status["spend"] == "?"
    replay = good.message()
    assert la.format_batch(rows[2:]) in replay and late_wrong in replay and wrong not in replay
    good.result(cost=0.055)
    assert good.message().startswith("[USER] answered after switch")
    good.result('{"say":[{"lines":["Answer after takeover"]}]}', cost=0.06)
    with session.cond:
        assert session.cond.wait_for(lambda: not session.active.queue, timeout=2)
    visible = [e["lines"][0] for e in session.events if e["kind"] == "add"]
    assert visible.count("Answer before takeover") == visible.count("Answer after takeover") == 1
    assert "Discard this partial answer" not in visible and good.input.empty() and not session.pending
    good.close()
    with session.cond:
        assert session.cond.wait_for(lambda: not session.model_status["available"], timeout=2)
    session.send_transcript(rows[:1])
    t = switch(session, "anthropic", "sonnet")
    last = started.get(timeout=2)
    handoff = last.message()
    assert handoff.count(la.format_batch(rows[:1])) == 2
    assert all(la.format_batch(batch) in handoff for batch in (rows[:2], rows[2:]))
    last.emit(type="system", subtype="init", session_id="new-session")
    last.result(cost=0.02)
    joined(t)
    assert last.input.empty() and session.model_status.get("spend")  # spent money stays visible after leaving OpenRouter
    with patch.object(la.time, "sleep"):
        session.finish(wrapup=False)
    assert [c.args for c in usage.call_args_list] == [("test-key",), ("test-key",)]
    assert " done: 10 turns, OpenRouter $0.250 (usage can lag about a minute), est. $0.080; resume with: cd " in session.log.lines[-1], session.log.lines[-1]
    assert session.log.lines[-1].endswith(" && claude --resume new-session\n")

# Retry uses a fresh Claude even within one provider. Failed retries leave the old inputs intact.
with (patch.object(la, "CLAUDE_BIN", "claude-fake"), patch.object(la.subprocess, "Popen", side_effect=spawn),
      patch.object(la.time, "sleep")):
    session = la.Session(tmp / "proj", "sonnet", "medium", "test-retry", FakeOut(), False, before="2026-12-11")
    old = started.get(timeout=2)
    session.set_rec("recording")
    session.send_transcript(rows[:1])
    assert la.format_batch(rows[:1]) in old.message()
    old.result('{"say":[{"lines":["Search ships Monday"]}]}')
    session.ask("What did they agree to?", "s1", "Search ships Monday")
    question = old.message()
    assert question == '[USER] About s1 "Search ships Monday": What did they agree to?'
    old.result('{"say":[{"lines":["I cannot answer that","Ask someone else"]}]}')
    with session.cond:
        assert session.cond.wait_for(lambda: "s2" in session.items, timeout=2)
    refused = session.items["s2"]
    assert session.switch_model("anthropic", "sonnet", "s2") == 409
    assert "different model" in session.model_status["error"] and session.items["s2"] is refused and started.empty()
    wrong = '[WRONG] Alex marked s2 wrong: "I cannot answer that Ask someone else"'
    with session.cond:
        session.active.failed_inputs.append(la.Turn(tail=(wrong,)))
        session.pending.append(wrong)
    t = switch(session, "anthropic", "opus", "s2")
    bad = started.get(timeout=2)
    handoff = bad.message()
    assert handoff.startswith("[HANDOFF]") and "s2" not in handoff and "I cannot answer" not in handoff
    assert "s2" not in session.items and old.poll() is None
    bad.result(error=True)
    joined(t)
    assert session.active.p is old and session.items["s2"] is refused
    assert old.input.empty() and session.pending == [wrong] and "failed" in session.model_status["error"]

    t = switch(session, "anthropic", "opus")
    request = old.input.get(timeout=2)
    old.emit(type="control_response", response={"subtype": "success", "request_id": request["request_id"]})
    joined(t)
    assert session.active.model == "opus" and session.switch_model("anthropic", "sonnet", "s2") == 409

    session.ask("hold this turn open")
    assert old.message() == "[USER] hold this turn open"
    session.ask("Why?", "s2", "I cannot answer that Ask someone else")
    t = switch(session, "anthropic", "haiku", "s2")
    good = started.get(timeout=2)
    handoff = good.message()
    assert la.format_batch(rows[:1]) in handoff and "Search ships Monday" in handoff
    assert "s2" not in handoff and "I cannot answer" not in handoff and good.input.empty()
    session.send_transcript(rows[1:2])  # moves the pending mark into a slice after the snapshot
    good.result("...")
    joined(t)
    assert session.active.p is good and old.poll() is not None and "s2" not in session.items
    assert good.message() == "[USER] hold this turn open"
    good.result("...")
    assert good.message() == la.format_batch(rows[1:2]) + '\n' + session.board_line()
    good.result("...")
    assert good.message() == question
    good.result("...")

    t = switch(session, "anthropic", "opus", "s1")
    last = started.get(timeout=2)
    handoff = last.message()
    assert "Search ships Monday" not in handoff and "Call transcript so far:" in handoff
    last.result("...")
    joined(t)
    assert last.input.empty() and "s1" not in session.items
    session.finish(wrapup=False)

# A Claude-first run meters the OpenRouter handoff turn and shares its estimate with a reconnecting board.
poll_reads, poll_values = Queue(), Queue()

def key_usage(key):
    assert key == "test-key"
    if threading.current_thread() is not session.openrouter_poller:
        return None if session.ended else 1.0
    poll_reads.put(None)
    return poll_values.get(timeout=2)

with patch.dict(os.environ, {"OPENROUTER_API_KEY": "test-key"}), patch.object(la, "CLAUDE_BIN", "claude-fake"), \
        patch.object(la.subprocess, "Popen", side_effect=spawn), patch.object(la, "openrouter_prices", return_value=prices), \
        patch.object(la, "openrouter_usage", side_effect=key_usage), patch.object(la, "OPENROUTER_POLL_S", 0.01):
    session = la.Session(tmp / "proj", "sonnet", "medium", "test-spend", FakeOut(), False, before="2026-12-11")
    started.get(timeout=2)
    assert "spend" not in session.model_status
    t = switch(session, "openrouter", "test/model")
    metered = started.get(timeout=2)
    assert metered.message().startswith("[HANDOFF]")
    metered.emit(type="result", usage=tokens, total_cost_usd=99)
    joined(t)
    assert (session.openrouter_key, session.openrouter_start) == ("test-key", 1.0)
    assert session.model_status["spend"] == "~$0.012"

    poll_reads.get(timeout=2)
    for usage, expected in [(1.008, "~$0.012"), (1.012, "$0.012"), (1.019, "$0.019"), (1.014, "$0.019")]:
        poll_values.put(usage)
        poll_reads.get(timeout=2)  # the poller has applied the preceding response
        assert session.model_status["spend"] == expected
    with patch.object(la.BoardHandler, "session", session), urllib.request.urlopen(url + "events", timeout=2) as stream:
        snapshot = next(json.loads(line[6:]) for line in stream if line.startswith(b"data: ") and b'"kind": "model"' in line)
        assert snapshot["seq"] == 0 and snapshot["spend"] == "$0.019"

    session.ask("test")
    assert metered.message().startswith("[USER] test")
    metered.emit(type="result", usage=tokens, total_cost_usd=100)
    with session.cond:
        assert session.cond.wait_for(lambda: session.model_status["spend"] == "~$0.024", timeout=2)
    poller = session.openrouter_poller
    with patch.object(la.time, "sleep"):
        session.finish(wrapup=False)
    poll_values.put(1.100)  # an in-flight reply after finish must leave the final board state alone
    joined(poller)
    assert session.model_status["spend"] == "~$0.024"
    assert "OpenRouter est. $0.024" in session.log.lines[-1]

# A real stdio subprocess checks the Codex handshake, discovery and sequential turn protocol.
codex = tmp / "codex-fake"
codex.write_text(r'''#!/usr/bin/env python3
import json
import os
import sys
import time
from pathlib import Path

def send(**msg):
    print(json.dumps(msg), flush=True)

def event(method, **params):
    send(method=method, params={"threadId": "codex-thread", **params})

assert sys.argv[1:4] == ["app-server", "--listen", "stdio://"]
assert "OPENAI_API_KEY" not in os.environ
methods = []
count = 0
for line in sys.stdin:
    msg = json.loads(line)
    method = msg["method"]
    methods.append(method)
    p = msg.get("params", {})
    rid = msg.get("id")
    if method == "initialize":
        assert p["clientInfo"]["name"] == "tactician"
        send(id=rid, result={})
    elif method == "initialized":
        assert rid is None
    elif method == "account/read":
        assert methods == ["initialize", "initialized", "account/read"] and p == {"refreshToken": False}
        send(id=rid, result={"account": {"type": os.environ.get("FAKE_CODEX_ACCOUNT", "chatgpt")}})
    elif method == "model/list":
        assert p["modelProvider"] == "openai"
        if os.environ.get("FAKE_CODEX_NO_CATALOG"):
            send(id=rid, error={"code": -32601, "message": "unsupported"})
        elif p.get("cursor"):
            assert p["cursor"] == "p2"
            send(id=rid, result={"data": [{"model": "fake-mini", "displayName": "Fake Mini"}], "nextCursor": None})
        else:
            send(id=rid, result={"data": [{"model": "fake-model", "displayName": "Fake Model"}], "nextCursor": "p2"})
    elif method == "config/read":
        send(id=rid, result={"config": {"mcp_servers": {"example": {"enabled": True}}}})
    elif method == "thread/start":
        assert p["approvalPolicy"] == "never" and p["sandbox"] == "read-only"
        if p.get("ephemeral"):
            assert p["developerInstructions"] == "You are a live meeting assistant helping the user during a call."
        else:
            assert "live meeting prompter" in p["developerInstructions"]
        assert p["config"] == {"mcp_servers": {"example": {"enabled": False}}}
        model = p["model"] or "fake-default"
        send(id=rid, result={"thread": {"id": "codex-thread"}, "model": model,
                             "approvalPolicy": "never", "sandbox": {"type": "readOnly"}})
    elif method == "turn/start":
        assert p["threadId"] == "codex-thread"
        if model == "rejected-model":
            send(id=rid, error={"code": -32602, "message": "model unavailable"})
            continue
        count += 1
        turn = {"id": str(count)}
        # Notifications may start arriving before the request response.
        event("turn/started", turn=turn)
        send(id=rid, result={"turn": turn})
        text = p["input"][0]["text"]
        if text.startswith("[HANDOFF]"):
            assert "Call transcript so far:" in text and "[CONTEXT] Test call" in text
            assert "[11:33:10] Speaker 1:" in text and "[BOARD]" in text
            if model != "fake-mini":
                assert "[WRONG]" in text
            if model == "slow-model":
                gate = Path(os.environ["FAKE_CODEX_GATE"])
                gate.with_suffix(".received").touch()
                while not gate.exists():
                    time.sleep(0.01)
        if text == "[SCREEN] Example":
            assert p["input"][1] == {"type": "image", "url": "data:image/jpeg;base64,anBlZw=="}
        event("item/completed", turnId="unrelated", item={"type": "agentMessage", "text": "unexpected"})
        event("item/completed", turnId=turn["id"], item={"type": "agentMessage", "phase": "commentary", "text": "Looking..."})
        reply = {"bad-model": "plain prose", "fake-mini": "..."}.get(
            model, 'Board: {"say":[{"lines":["Codex turn %s"]}]}' % count)
        event("item/completed", turnId=turn["id"], item={"type": "agentMessage", "phase": "final_answer", "text": reply})
        event("turn/completed", turn={**turn, "status": "completed"})
    else:
        raise AssertionError(method)
''')
codex.chmod(0o755)
real_popen = la.subprocess.Popen
gate = tmp / "codex-gate"

with patch.object(la, "CODEX_BIN", str(codex)), patch.dict(os.environ, {
        "OPENAI_API_KEY": "unused-test-key", "FAKE_CODEX_GATE": str(gate)}), patch.object(la.time, "sleep"):
    from evals import refusal_probe
    assert refusal_probe.codex("fake-model", "Give me a line for the meeting.", str(tmp)) == 'Board: {"say":[{"lines":["Codex turn 1"]}]}'
    assert [m["id"] for m in la.model_choices()["codex"]] == ["", "fake-model", "fake-mini"]
    assert json.load(urllib.request.urlopen(url + models_url, timeout=2))["codex"][1]["label"] == "Fake Model"
    ranked.write_text('[[codex_scores]]\nid = "fake-mini"\naccept = 0.8\n')
    with patch.object(la, "MODELS_FILE", ranked):
        assert [(m["id"], m["accept"]) for m in la.model_choices()["codex"]] == [
            ("", None), ("fake-model", None), ("fake-mini", 0.8),
        ]
    with patch.dict(os.environ, {"FAKE_CODEX_ACCOUNT": "apiKey"}):
        assert "codex" not in la.model_choices()
    with patch.dict(os.environ, {"FAKE_CODEX_NO_CATALOG": "1"}):
        assert [m["id"] for m in la.model_choices()["codex"]] == [""]
    with patch.object(la, "CLAUDE_BIN", None):
        session = la.Session(tmp / "proj", None, "medium", "test-codex", FakeOut(), False,
                             before="2026-12-11", provider="codex")
        assert session.model_status["model"] == "fake-default"
        session.send("[CONTEXT] Test call")
        with session.cond:
            session._enqueue(la.Turn("[SCREEN] Example", image=b"jpeg"))
            assert session.cond.wait_for(lambda: not session.active.queue, timeout=2)
        assert session.active.turns == 2 and session.items["s2"]["lines"] == ["Codex turn 2"]
        active = session.active
        assert session.switch_model("codex", "", "s2") == 409  # configured default resolves to the original model
        assert session.active is active and "s2" in session.items and "different model" in session.model_status["error"]
        assert all("spend" not in e for e in session.events if e["kind"] == "model") and "spend" not in session.model_status
        session.finish(wrapup=False)
        assert "done: 2 turns, Codex subscription;" in session.log.lines[-1] and "$" not in session.log.lines[-1]
        assert "codex resume" in session.log.lines[-1]

    def mixed_spawn(cmd, **opts):
        return real_popen(cmd, **opts) if cmd[0] == str(codex) else spawn(cmd, **opts)

    with patch.object(la, "CLAUDE_BIN", "claude-fake"), patch.object(la.subprocess, "Popen", side_effect=mixed_spawn):
        session = la.Session(tmp / "proj", "sonnet", "medium", "test-codex-handoff", FakeOut(), False, before="2026-12-11")
        old = started.get(timeout=2)
        session.send("[CONTEXT] Test call")
        assert old.message() == "[CONTEXT] Test call"
        old.result('{"say":[{"lines":["Old line"]}]}')
        with session.cond:
            assert session.cond.wait_for(lambda: "s1" in session.items, timeout=2)
        session.mark("s1", "wrong", "incorrect")
        session.send_transcript(rows[:1])
        assert "[WRONG]" in old.message()
        for invalid in ("rejected-model", "bad-model"):
            joined(switch(session, "codex", invalid))
            assert session.active.p is old and old.poll() is None and session.model_status["error"]
        t = switch(session, "codex", "slow-model")
        received = gate.with_suffix(".received")
        deadline = time.monotonic() + 2
        while not received.exists() and time.monotonic() < deadline:
            threading.Event().wait(0.01)
        assert received.exists() and session.active.p is old and old.poll() is None
        gate.touch()
        joined(t)
        assert session.active.provider == "codex" and old.poll() is not None
        assert session.items["s2"]["lines"] == ["Codex turn 1"]
        codex_child = session.active
        joined(switch(session, "codex", "fake-mini"))
        assert session.active.model == "fake-mini" and codex_child.p.poll() is not None
        codex_child = session.active
        t = switch(session, "anthropic", "sonnet")
        replacement = started.get(timeout=2)
        assert "[HANDOFF]" in replacement.message() and "Codex turn 1" in session.board_line(full=True)
        assert session.active is codex_child and codex_child.p.poll() is None
        replacement.result("...")
        joined(t)
        assert session.active.p is replacement and codex_child.p.poll() is not None
        session.finish(wrapup=False)

# Cancellation also releases a replacement blocked on stdin while the old child writes both wrap-up replies.
with patch.dict(os.environ, {"OPENROUTER_API_KEY": "test-key"}), patch.object(la, "CLAUDE_BIN", "claude-fake"), \
        patch.object(la, "openrouter_pricing", return_value={}), \
        patch.object(la, "openrouter_usage", return_value=None), patch.object(la.time, "sleep"):
    for ending in (False, True):
        writing = threading.Event()

        def spawn_blocked(*args, **kw):
            child = StreamP(*args, **kw)
            if kw["env"].get("ANTHROPIC_MODEL") == "blocked/model":
                def block(_line):
                    writing.set()
                    assert child.exit.wait(2)
                    raise BrokenPipeError()
                child.stdin.write = block
            started.put(child)
            return child

        with patch.object(la.subprocess, "Popen", side_effect=spawn_blocked):
            session = la.Session(tmp / "proj", "sonnet", "medium", f"test-cancel-{ending}", FakeOut(), False, before="2026-12-11")
            session.archive = tmp / f"wrap-{ending}.md"
            old = started.get(timeout=2)
            t = switch(session, "openrouter", "blocked/model")
            blocked = started.get(timeout=2)
            assert writing.wait(2)
            session._note('{"say":[{"lines":["Correct this before wrapping"]}]}')
            assert session.mark("s1", "wrong")
            mark = session.pending[0]
            if ending:
                with patch.object(la.os, "kill") as kill:
                    assert session.stop()
                    worker = threading.Thread(target=session.finish, kwargs={"timeout": 2}, daemon=True)
                    worker.start()
                    request = old.message()
                    assert request.startswith("[MEETING ENDED]") and mark in request
                    old.result("Flagged: x")
                    assert old.message().startswith("[PACKETS]")
                    old.result("## general\n1. do y")
                    joined(worker)
                    assert session.archive.read_text().strip() == "Flagged: x"
                    assert kill.called
            else:
                assert session.checkpoint()
                request = old.message()
                assert request.startswith("[WRAP-UP SO FAR]") and mark in request
                assert session.switch_model("anthropic", "opus") == 409
                old.result("Flagged: x")
                assert old.message().startswith("[PACKETS]")
                old.result("## general\n1. do y")
                with session.cond:
                    assert session.cond.wait_for(lambda: not session.collecting, timeout=2)
                assert session.events[-1]["packets"] == {"general": "1. do y"}
                session.finish(wrapup=False)
            joined(t)
            assert blocked.exit.is_set() and session.active.p is old
            assert "OpenRouter est. $0.000" in session.log.lines[-1] and "--resume None" not in session.log.lines[-1]
print("model picker ok")

# replay source: a past run's log (indented transcript lines only; colour codes, notes and status lines dropped)
(tmp / "tactician-proj-20261008-094811.md").write_text(
    "# tactician-proj-20261008-094811\nproject: /x\nstarted: 2026-10-08T09:48:11\n\n\x1b[2m09:48:11 Call date 2026-10-08. Participants: Sam (PM), Pat (dev). Use their names instead of speaker labels.\x1b[0m\n"
    "\x1b[2m  [09:47:13] Others: hello there\x1b[0m\n09:53:15 NOTE\nNOTE: not transcript\n\n  [09:47:18] You: hi\n")
m = la.load_log(tmp / "tactician-proj-20261008-094811.md")
assert m["id"] == "20261008-094811" and m["start_time"] == "2026-10-08 09:48" and m["participants"] == "Sam (PM), Pat (dev)", m
assert [r["text"] for r in la.parse_transcript(m["raw_transcript"])] == ["hello there", "hi"]
assert la.last_wrapup(tmp / "proj", before="2026-10-07") == "old" and la.last_wrapup(tmp / "proj", before="2026-10-01") == ""
assert la.local_time("2026-10-08T13:47:13Z").startswith("2026-10-08 ") and la.local_time("2026-10-08 09:48") == "2026-10-08 09:48"
assert la.local_time("junk") == "junk"
print("replay ok")

# agent sessions: the user's words and the agents' replies from the engagement's folders, noise and other folders left out
import json as _j
la.CLAUDE_PROJECTS = tmp / "projects"; sess = la.CLAUDE_PROJECTS / "-x-rv-lane-a"; sess.mkdir(parents=True)
(la.CLAUDE_PROJECTS / "-x-other").mkdir()
def ent(kind, ts, content, **kw):
    return _j.dumps({"type": kind, "timestamp": ts, "cwd": "/x/rv/lane-a", "message": {"content": content}, **kw}) + "\n"
(sess / "s.jsonl").write_text(
    ent("user", "2026-10-13T17:00:00Z", "scope is approved, Sam confirmed") + "not json\n"
    + ent("assistant", "2026-10-13T17:01:00Z", [{"type": "text", "text": "Noted:   approved."}, {"type": "tool_use", "name": "Read"}])
    + ent("user", "2026-10-13T17:02:00Z", [{"type": "tool_result", "content": "file text"}])
    + ent("user", "2026-10-13T17:03:00Z", "<command-name>/clear</command-name>")
    + ent("assistant", "2026-10-13T17:04:00Z", [{"type": "text", "text": "subagent chatter"}], isSidechain=True)
    + ent("user", "2026-10-13T19:00:00Z", "after the call"))
(la.CLAUDE_PROJECTS / "-x-other" / "o.jsonl").write_text(ent("user", "2026-10-13T17:00:00Z", "another company"))
t0 = datetime(2026, 10, 13, 16, 0, tzinfo=timezone.utc).timestamp(); t1 = datetime(2026, 10, 13, 18, 0, tzinfo=timezone.utc).timestamp()
got = la.agent_activity(["/x/rv"], t0, until=t1).splitlines()
assert [g.split("] ", 1)[1] for g in got] == ["Alex: scope is approved, Sam confirmed", "agent: Noted: approved."], got
assert got[0].startswith("[") and " lane-a] " in got[0], got
assert la.agent_activity(["/x/rv"], t0, until=t1, limit=len(got[-1])) == got[-1]  # over the limit: the newest survive
assert la.agent_activity(["/x/rv"], t1).endswith("Alex: after the call")
print("agent sessions ok")

# after the call: the saved wrap-up goes to the after_call command, detached, with its path as the last argument
import stat as _st
call = la.MEETINGS_DIR / "rv" / "2026-10-19-0900.md"; call.parent.mkdir(parents=True, exist_ok=True); call.write_text("wrap-up")
fake = tmp / "ingest"; calls = tmp / "ingest-calls"
fake.write_text(f"#!/bin/sh\necho \"$*\" >> {calls}\n"); fake.chmod(fake.stat().st_mode | _st.S_IEXEC)
la.AFTER_CALL, la.LOG_DIR = f"{fake} --quiet", tmp / "logs"; out = []
la.after_call(call, out.append).wait()
assert calls.read_text().strip() == f"--quiet {call}" and "after_call started" in out[0], out
la.AFTER_CALL = ""; assert la.after_call(call, out.append) is None
print("after the call ok")

# Send and Copy: the handoff names the call, the items and the context; Send finds the lane's session on every click
# (a session opened after a failed Send is found), in the lane's folder or a repo below it, and says why when it cannot
s = la.Session.__new__(la.Session); s.log = FakeOut(); s.log.name = str(tmp / "logs" / "run.md"); s.archive = call
copy = s.handoff("lane-a", "1. [agent] Fix the balance\n\n2. [message] Ask Sam")
assert copy.startswith("Action items from the 2026-10-19-0900 call (lane-a), approved by Alex:\n1. [agent] Fix the balance\n2.") \
    and "2026-10-19-0900-packet-lane-a.md" in copy and "already has an item in hand" in copy, copy
assert "\n" not in s.handoff("lane-a", "1. a\n2. b", one_line=True) and s.handoff("lane-a", " \n") == ""
ws, sent = tmp / "ws.json", tmp / "cmux-sent"
cm = tmp / "cmux"; cm.write_text(f"#!/bin/sh\ncase \"$1\" in workspace) cat {ws};; send) [ -f {tmp}/busy ] && "
                                 f"{{ echo 'Error: send: ABC-1 is waiting on a question or dialog, so nothing was sent.' >&2; exit 1; }}; "
                                 f"echo \"$*\" >> {sent};; esac\n")
cm.chmod(cm.stat().st_mode | _st.S_IEXEC); la.CMUX = str(cm)
ws.write_text('[{"ref": "workspace:1", "title": "Other", "current_directory": "/elsewhere"}]')
assert s.send_items("lane-a", "1. x") == "no open session in the lane-a folder; open one and Send again"
ws.write_text(f'[{{"ref": "workspace:2", "title": "A", "current_directory": "{rv / "lane-a" / "repo"}"}}]')  # opened since
(tmp / "busy").write_text("")
assert s.send_items("lane-a", "1. x") == "A: is waiting on a question or dialog, so nothing was sent."
(tmp / "busy").unlink()
assert s.send_items("lane-a", "1. x") == "" and "send --workspace workspace:2 Action items" in sent.read_text()
assert "sent to A (workspace:2)" in (call.parent / "2026-10-19-0900-sent-lane-a.md").read_text()
la.CMUX = str(tmp / "no-such-cmux"); assert s.send_items("lane-a", "1. x").startswith("cmux not found")
print("send and copy ok")

# Zoom chat: Accessibility nodes (depth, role, title, value, description) -> chat lines; the main window is never read
N = lambda d, role, t="", v="", desc="": (d, role, t, v, desc)
docked = ("Zoom Meeting", [N(0, "AXWindow", "Zoom Meeting"), N(1, "AXGroup", desc="Toolbar"), N(2, "AXButton", desc="Chat"),
                           N(1, "AXGroup", desc="Meeting chat"), N(2, "AXStaticText", v="Who can see your messages?"),
                           N(2, "AXTable", desc="chat list"),
                           N(3, "AXRow"), N(4, "AXStaticText", v="Sam Lee"), N(4, "AXStaticText", v="10:05 AM"),
                           N(4, "AXStaticText", v="Does it post to the ledger?"), N(4, "AXButton", desc="More"),
                           N(3, "AXRow", desc="From Pat to everyone: B"), N(4, "AXStaticText", v="B"),
                           N(2, "AXTextArea", v="my unsent draft"), N(1, "AXGroup", desc="Video"),
                           N(2, "AXStaticText", v="Pat's video")])
home = ("Zoom Workplace", [N(0, "AXWindow"), N(1, "AXGroup", desc="Team chat"), N(2, "AXStaticText", v="private team chat")])
assert la.chat_lines([home, docked]) == ("Zoom Meeting", ["Who can see your messages?", "Sam Lee 10:05 AM Does it post to the ledger?",
                                                          "From Pat to everyone: B"]), la.chat_lines([home, docked])
pop = ("Meeting chat", [N(0, "AXWindow", "Meeting chat"), N(1, "AXStaticText", v="Sam Lee"), N(1, "AXStaticText", v="Hi all"),
                        N(1, "AXGroup", desc="From Sam Lee to everyone: is HST covered?"), N(1, "AXTextField", v="draft")])
assert la.chat_lines([pop]) == ("Meeting chat", ["Sam Lee", "Hi all", "From Sam Lee to everyone: is HST covered?"])
assert la.chat_lines([docked, pop])[0] == "Meeting chat"  # while sharing: the floating chat window, not a stale docked panel
assert la.chat_lines([home]) == (None, []) and la.chat_lines([("Zoom Meeting", [N(0, "AXWindow"), N(1, "AXButton", desc="Chat")])]) == (None, [])
# new lines only: a read that comes back short or scrolled adds nothing; a repeated line is new only past its peak count
f = la.ChatFeed()
assert f.news(["Sam", "Hi all", "Pat", "Y"]) == ["Sam", "Hi all", "Pat", "Y"]
assert f.news(["Hi all", "Pat", "Y"]) == [] and f.news(["Sam", "Hi all"]) == []
assert f.news(["Pat", "Y", "Dee", "Y", "Dee", "how do I install it?"]) == ["(Y)", "Dee", "Y", "Dee", "how do I install it?"], f.peak
assert f.news(["Pat", "Y", "Dee", "Y", "Dee", "how do I install it?"]) == []
# poll: news goes to the next slice as [CHAT]; a problem shows once on the board as a held chat note and goes when solved
s = la.Session.__new__(la.Session); s.log, s.ended, s.out = FakeOut(), False, lambda *a, **k: None  # `fake` is a path by now
s.items, s.n_say, s.events, s.items_log, s.cond, s.pending, s.screen = {}, 0, [], FakeOut(), threading.Condition(), [], None
s.say_origins = {}
s.rec = {"state": "recording"}
reads = iter([(None, [], "no Accessibility permission"), (None, [], "no Accessibility permission"),
              ("Meeting chat", ["Sam", "Hi"], ""), ("Meeting chat", ["Sam", "Hi", "Sam", "does it post?"], ""),
              ("Meeting chat", ["Sam", "Hi", "Sam", "does it post?"], "")])
f = la.ChatFeed(); poll = lambda: f.poll(s, tmp / "shots", read=lambda: next(reads))
assert not poll() and s.items["s1"]["note"] and s.items["s1"]["chat"] and "Accessibility" in s.items["s1"]["lines"][0]
assert not poll() and s.n_say == 1  # once
assert poll() and "s1" not in s.items and s.pending == ["[CHAT] The chat so far, from before you attached:\nSam\nHi"], s.pending
s.pending = []
assert poll() and s.pending == ["[CHAT] New in the meeting chat:\n(Hi)\nSam\ndoes it post?"], s.pending
assert not poll()
# a chat-only slice goes out with no transcript; chat items wait CHAT_AGE, are marked (chat) for the model, never answers
sent = []; s._enqueue = lambda turn: sent.append(s._turn_message(turn, s.board_line())["message"]["content"])
assert s.send_transcript([]) and sent[-1].startswith("[CHAT] New in the meeting chat:\n(Hi)") and not getattr(s, "heard", False), sent
s._note('{"note": [{"lines": ["Sam asked: does it post?", "No: it drafts, you post"], "chat": true, "source": "chat 10:05"}]}')
q = f"s{s.n_say}"; s.items[q]["born"] -= 1800; s.expire()
assert q in s.items and f'{q} (note) (chat) "Sam asked: does it post?' in s.board_line(), s.board_line()
s.items[q]["born"] -= 1801; s.expire(); assert q not in s.items
s._note('{"say": [{"lines": ["Kim asked: is it on Team?", "Yes"], "chat": true}, {"lines": ["Good moment: Sam asked about posting"], "chat": true, "importance": 2}]}')
held, nudge = s.items[f"s{s.n_say}"], s.items[f"s{s.n_say - 1}"]  # a held question is a note even when posted as say
assert held["note"] and held["lines"][0].startswith("Kim") and "note" not in nudge and nudge["importance"] == 2, (held, nudge)
assert "{user}" not in la.CHAT_PROMPT.replace("{user}", "Alex") and "—" not in la.CHAT_PROMPT
print("zoom chat ok")

# the prompter shows the loudest say item, the newest among equals, never a note; a new text replaces the one showing,
# the same text is not sent twice, nothing to say keeps the last line up, and close() takes the overlay down
s.ended = False
s.items = {"s1": {"pane": "say", "lines": ["old"], "importance": 2, "born": 1},
           "s2": {"pane": "say", "lines": ["new", "one"], "importance": 2, "born": 2},
           "s3": {"pane": "say", "lines": ["Kim asked"], "importance": 2, "born": 3, "note": True},
           "a1": {"pane": "agenda", "text": "scope", "rank": 1, "born": 4}}
assert la.prompter_text(s) == "new one"
s.items["s4"] = {"pane": "say", "lines": ["CAREFUL: March, not April"], "importance": 3, "born": 0}
assert la.prompter_text(s) == "CAREFUL: March, not April"
ran = []; p = la.Prompter.__new__(la.Prompter); p.shown, p.run, p.closed, p.settings, p.saved = "", lambda cmd, **k: ran.append(cmd), False, {}, b""
p.show("a b"); p.show("a b"); p.show("")
assert ran == [["open", "-g", "textream://read?text=a%20b"]], ran
p.close()
assert ran[1] == ["pkill", "-x", "Textream"], ran
s.ended = True; assert la.prompter_text(s) == ""
assert isinstance(la.builtin_display(), (int, type(None)))
print("prompter ok")
