#!/usr/bin/env python3
"""Subscription balance: weekly usage of Claude and Codex, and which one delegable work should go to.

  usage.py            print both subscriptions and the route
  usage.py hook       one [usage] line for a Claude Code hook (UserPromptSubmit / SessionStart); never slow
  usage.py tap        status line filter: saves Claude's rate_limits from stdin, passes stdin through
  usage.py install    wire it into ~/.claude (CLAUDE.md import, hooks, status line tap); safe to run again
  usage.py --selftest
Policy the route feeds: balance/ROUTING.md.
"""
import json, os, subprocess, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = Path.home() / ".claude" / "usage"
CLAUDE_F, CODEX_F = DATA / "claude.json", DATA / "codex.json"
WEEK = 7 * 86400
CODEX_TTL = 900  # ponytail: re-ask Codex every 15 min; its number moves slowly
STALE = 86400  # a reading older than a day counts as missing, so a broken source falls back instead of steering on old numbers
BIAS = 20  # Claude is also drawn by machines and bots that never see this line, so Codex takes work until it is clearly the more stretched one


def load(f):
    try:
        return json.loads(f.read_text())
    except Exception:
        return None


def save(f, d):
    DATA.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(d))
    tmp.replace(f)


def tap():
    raw = sys.stdin.read()
    sys.stdout.write(raw)
    try:
        w = (json.loads(raw).get("rate_limits") or {}).get("seven_day") or {}
        if "used_percentage" in w:
            save(CLAUDE_F, {"used": float(w["used_percentage"]), "resets_at": int(float(w["resets_at"])), "seen": int(time.time())})
    except Exception:
        pass


def codex_query():
    """Live weekly usage from `codex app-server` (account/rateLimits/read)."""
    msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"clientInfo": {"name": "usage-balance", "version": "1"}}},
            {"jsonrpc": "2.0", "method": "initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "account/rateLimits/read"}]
    p = subprocess.Popen(["codex", "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    p.stdin.write("".join(json.dumps(m) + "\n" for m in msgs))
    p.stdin.flush()
    end = time.time() + 30
    try:
        while time.time() < end:
            line = p.stdout.readline()
            if not line:
                break
            m = json.loads(line)
            if m.get("id") == 2:
                rl = m["result"]["rateLimits"]
                w = next(x for x in (rl.get("primary"), rl.get("secondary")) if x and x.get("windowDurationMins") == 10080)
                d = {"used": float(w["usedPercent"]), "resets_at": int(w["resetsAt"]), "seen": int(time.time())}
                save(CODEX_F, d)
                return d
    finally:
        p.kill()


def codex(block):
    d = load(CODEX_F)
    if d and time.time() - d["seen"] < CODEX_TTL:
        return d
    if block:
        try:
            return codex_query() or d
        except Exception:
            return d
    # a hook must not wait on Codex: refresh in the background, answer with the last value
    subprocess.Popen([sys.executable, __file__, "refresh"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    return d


def state(d, now):
    """(used %, elapsed % of the week) with a passed reset counting as a fresh week; None if missing or stale."""
    if not d or now - d["seen"] > STALE:
        return None
    if now >= d["resets_at"]:
        return 0.0, 0.0
    return d["used"], max(0.0, 100 * (1 - (d["resets_at"] - now) / WEEK))


def route(cl, cx):
    """cl, cx: (used, elapsed) or None. Returns (route, claude_low)."""
    low = bool(cl) and (cl[0] >= 80 or (cl[1] >= 10 and cl[0] / cl[1] >= 1.0))  # out before reset at this rate
    if cx is None:
        return "CLAUDE-ONLY", low  # no Codex on this machine, or it never answered
    if cx[0] >= 90:
        return "CLAUDE", low
    if cl and (cx[0] - cx[1]) > (cl[0] - cl[1]) + BIAS:
        return "NORMAL", low
    return "CODEX-FIRST", low


def line():
    now = time.time()
    c, x = load(CLAUDE_F), codex(block=False)
    cl, cx = state(c, now), state(x, now)
    r, low = route(cl, cx)
    def part(name, s, d):
        if not s:
            return f"{name} 7d stale (read {int((now - d['seen']) / 3600)}h ago)" if d else f"{name} 7d ?"
        age = f", read {int((now - d['seen']) / 3600)}h ago" if now - d["seen"] > 3 * 3600 else ""
        return f"{name} 7d {s[0]:.0f}% used at {s[1]:.0f}% of the week{age}"
    tail = " CLAUDE LOW: no Claude subagents, delegate even mid-size work to Codex." if low and r != "CLAUDE" else ""
    return f"[usage] {part('Claude', cl, c)} | {part('Codex', cx, x)}. Route: {r} (see ROUTING.md).{tail}"


def install():
    home = Path.home() / ".claude"
    home.mkdir(exist_ok=True)
    md, imp = home / "CLAUDE.md", f"@{HERE / 'ROUTING.md'}"
    text = md.read_text() if md.exists() else ""
    if imp not in text:
        md.write_text(text.rstrip("\n") + f"\n\n## Subscription balance (from the tactician checkout)\n{imp}\n")
    sf = home / "settings.json"
    s = load(sf) or {}
    me = f"python3 {HERE / 'usage.py'}"
    before = json.dumps(s, sort_keys=True)
    hooks = s.setdefault("hooks", {})
    for ev in ("SessionStart", "UserPromptSubmit"):
        groups = hooks.setdefault(ev, [])
        if not any("usage.py hook" in h.get("command", "") for g in groups for h in g.get("hooks", [])):
            groups.append({"hooks": [{"type": "command", "command": f"{me} hook", "timeout": 5}]})
    sl = s.get("statusLine") or {}
    cmd = sl.get("command", "")
    if "usage.py tap" not in cmd:
        s["statusLine"] = {**sl, "type": "command", "command": f"{me} tap | {cmd}" if cmd else f"{me} tap --print"}
    if json.dumps(s, sort_keys=True) != before:
        if sf.exists():
            bak = sf.with_name("settings.json.bak-usage")
            bak.exists() or bak.write_text(sf.read_text())
        sf.write_text(json.dumps(s, indent=2) + "\n")
    print("usage balance wired:", line())


def selftest():
    assert route((41, 14), (9, 19)) == ("CODEX-FIRST", True)    # the week that prompted this
    assert route((30, 50), (40, 50))[0] == "CODEX-FIRST"        # Codex ahead, but within the bias
    assert route((10, 50), (75, 50)) == ("NORMAL", False)       # Codex clearly the stretched one
    assert route((50, 60), (95, 60))[0] == "CLAUDE"             # Codex spent
    assert route((85, 90), (20, 90)) == ("CODEX-FIRST", True)   # Claude nearly spent
    assert route((5, 2), (1, 2)) == ("CODEX-FIRST", False)      # too early in the week to project
    assert route(None, None)[0] == "CLAUDE-ONLY"
    now = 1_000_000
    assert state({"used": 50, "resets_at": now - 1, "seen": now}, now) == (0.0, 0.0)
    assert state({"used": 50, "resets_at": now + WEEK // 2, "seen": now}, now) == (50, 50.0)
    assert state({"used": 50, "resets_at": now + WEEK // 2, "seen": now - STALE - 1}, now) is None  # stale = unknown
    print("selftest ok")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "tap":
        if "--print" in sys.argv:
            sys.stdout = open(os.devnull, "w")
            tap()
            sys.stdout = sys.__stdout__
            print(line().split(". Route")[0][8:])
        else:
            tap()
    elif cmd == "hook":
        print(line())
    elif cmd == "refresh":
        codex_query()
    elif cmd == "install":
        install()
    elif cmd == "--selftest":
        selftest()
    else:
        codex(block=True)
        print(line())
