"""`cadre rules ...`: list, validate, test and hunt with detection rules: Sigma rules in
cadre/detections (shipped) and ~/.cadre/rules (your own).

    cadre rules list [--attack]              every rule, by category (--attack: ATT&CK techniques)
    cadre rules validate [PATH ...]          check rule files or folders (default: shipped + yours)
    cadre rules test [NAME|FILE ...]         run rules' own hits and misses (default: all)
    cadre rules hunt NAME|FILE [--log F] [--transcripts] [--limit N]
                                             run one rule over real data: the event log, Claude Code
                                             transcripts, or (record rules) the agents running now

Reads only: hunt never changes the log, a transcript or the registry.
Format and workflow: docs/detection/WRITING_RULES.md.
"""
import argparse
import calendar
import glob
import json
import os
import sys
import time

from . import detect, events
from .detect import engine, loader

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _rel(p):
    try:
        r = os.path.relpath(p, HERE)
    except ValueError:                 # another drive on Windows
        return p
    return p if r.startswith("..") else r


def _same(a, b):
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _load_file(path):
    """(rules, errors, warnings) for one rule file, loaded with the rules folder it is in
    (<folder>/<category>/<name>.yml) on top of the shipped rules, so references resolve."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(path)))
    if _same(root, loader.SHIPPED):
        rules = [r for r in detect.RULES.values() if _same(r.source, path)]
        errors = [e for e in detect.LOAD_ERRORS if _same(e.source, path)]
    else:
        rules, errors = loader.load_dir(root, "user")
        rules = [r for r in rules if _same(r.source, path)]
        errors = [e for e in errors if _same(e.source, path)]
    if not rules and not errors:
        errors = [loader.RuleError(path, "no rule loaded: a base rule of a correlation has no findings of its own, "
                                         "or the file isn't in <folder>/<category>/<name>.yml")]
    return rules, errors


def _load_one(arg):
    """A Rule from a rule name or a .yml file path. Raises RuleError."""
    if os.path.isfile(arg):
        rules, errors = _load_file(arg)
        if errors:
            raise errors[0]
        return rules[0]
    if arg in detect.RULES:
        return detect.RULES[arg]
    raise SystemExit("no rule %r: give a rule name (cadre rules list) or a .yml file" % arg)


# -- list ---------------------------------------------------------------------------------------

def cmd_list(a):
    rows = sorted(detect.RULES.values(), key=lambda r: (r.category, -detect.rank(r.severity), r.id))
    cat = None
    for r in rows:
        if r.category != cat:
            cat = r.category
            print("\n%s" % cat)
        extra = "  " + ", ".join(r.attack) if a.attack and r.attack else ""
        status = "" if r.status == "stable" else " [%s]" % r.status
        mine = " [yours]" if r.origin == "user" else ""
        print("  %-22s %-5s %-8s %-*s%s" % (r.id, r.severity, r.kind, 44 if extra else 0, r.title + status + mine, extra))
    print("\n%d rules: shipped in %s, yours in %s" % (len(rows), _rel(loader.SHIPPED), detect.user_dir()))
    print("How to write one: docs/detection/WRITING_RULES.md")
    for e in detect.LOAD_ERRORS:
        print("NOT LOADED  %s" % e)
    return 1 if detect.LOAD_ERRORS else 0


# -- validate -----------------------------------------------------------------------------------

def cmd_validate(a):
    ok, errors = [], []
    if not a.paths:
        ok, errors = list(detect.RULES.values()), list(detect.LOAD_ERRORS)
    for p in a.paths:
        if os.path.isdir(p):
            if loader.rule_files(p):
                rules, errs = loader.load_dir(p, "shipped" if _same(p, loader.SHIPPED) else "user")
            else:
                rules, errs = [], [loader.RuleError(p, "no rule files (expected <category>/<name>.yml)")]
        elif os.path.isfile(p):
            rules, errs = _load_file(p)
        else:
            rules, errs = [], [loader.RuleError(p, "no such file or folder")]
        ok += rules
        errors += errs
    shipped = {r.id: r.source for r in loader.load_dir(loader.SHIPPED)[0]}
    for r in ok:
        if r.origin == "user" and r.id in shipped:
            print("note  %s: replaces the shipped rule %s" % (_rel(r.source), r.id))
        for w in r.warnings:
            print("warn  %s: %s" % (_rel(r.source), w))
    for e in errors:
        print("ERROR %s" % e)
    print("%d rule%s valid, %d error%s" % (len(ok), "" if len(ok) == 1 else "s", len(errors), "" if len(errors) == 1 else "s"))
    return 1 if errors else 0


# -- test ---------------------------------------------------------------------------------------

def _fires(r, x):
    try:
        return bool(engine.apply(r, x))
    except Exception as e:          # report it: the engine would skip the rule silently
        return e


def run_tests(r):
    """[(kind 'hit'|'miss', example, problem)] for the examples a rule gets wrong."""
    bad = []
    for want, xs in ((True, r.hits), (False, r.misses)):
        for x in xs:
            got = _fires(r, x)
            if isinstance(got, Exception):
                bad.append(("hit" if want else "miss", x, "raised %s: %s" % (type(got).__name__, got)))
            elif got != want:
                bad.append(("hit" if want else "miss", x, "not flagged" if want else "flagged"))
    return bad


def _short(x, n=100):
    s = x.get("command") or json.dumps(x, ensure_ascii=False) if isinstance(x, dict) else json.dumps(x, ensure_ascii=False)
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[:n - 1] + "…"


def cmd_test(a):
    try:
        rules = [_load_one(x) for x in a.rules] if a.rules else list(detect.RULES.values())
    except loader.RuleError as e:
        print("ERROR %s" % e)
        return 1
    failed = 0
    for r in sorted(rules, key=lambda r: r.id):
        bad = run_tests(r)
        n = len(r.hits) + len(r.misses)
        if bad:
            failed += 1
            print("FAIL  %-22s %d of %d examples" % (r.id, len(bad), n))
            for kind, x, why in bad:
                print("        %s %s: %s" % (kind, _short(x), why))
        elif a.verbose:
            print("ok    %-22s %d examples" % (r.id, n))
    print("%d rule%s, %d failed" % (len(rules), "" if len(rules) == 1 else "s", failed))
    return 1 if failed else 0


# -- hunt ---------------------------------------------------------------------------------------

def _log_events(path):
    out = []
    for p in (path + ".1", path):
        try:
            f = open(p, encoding="utf-8", errors="replace")
        except OSError:
            continue
        with f:
            for line in f:
                try:
                    ev = events.clean(json.loads(line))
                except ValueError:
                    continue
                if ev:
                    out.append(ev)
    return out


def _transcript_events():
    """Tool calls from Claude Code transcripts, as events (command and path as the hook records
    them; heredoc bodies are still in, so rules see a little more than they would live)."""
    out = []
    home = os.path.expanduser("~")
    for p in glob.glob(os.path.join(home, ".claude*", "projects", "*", "*.jsonl")):
        try:
            f = open(p, encoding="utf-8", errors="replace")
        except OSError:
            continue
        with f:
            for line in f:
                if '"tool_use"' not in line:
                    continue
                try:
                    m = json.loads(line)
                except ValueError:
                    continue
                msg = m.get("message") if isinstance(m, dict) else None
                content = msg.get("content") if isinstance(msg, dict) else None
                if not isinstance(content, list):
                    continue
                ts = _ts(m.get("timestamp"))
                for b in content:
                    if not (isinstance(b, dict) and b.get("type") == "tool_use"):
                        continue
                    i = b.get("input") if isinstance(b.get("input"), dict) else {}
                    ev = {"ts": ts, "agent": "claude-code (transcript)", "event": "PostToolUse",
                          "session_id": m.get("sessionId") or p, "cwd": m.get("cwd"), "tool": b.get("name")}
                    if isinstance(i.get("command"), str):
                        ev["command"] = i["command"]
                    for k in ("file_path", "notebook_path", "path"):
                        if isinstance(i.get(k), str):
                            ev["path"] = i[k]
                            break
                    out.append(ev)
    return out


def _ts(s):
    if not isinstance(s, str):
        return 0.0
    try:
        return float(calendar.timegm(time.strptime(s[:19], "%Y-%m-%dT%H:%M:%S")))       # UTC
    except ValueError:
        return 0.0


def _when(ts):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)) if ts else "                "


def _hunt_events(r, evs, limit):
    hits = []
    for ev in evs:
        try:
            ds = engine.apply(r, ev)
        except Exception as e:
            print("the rule raised %s: %s (on %s)" % (type(e).__name__, e, _short(ev)))
            return 1
        if ds:
            hits.append((ev, ds))
    print("%d of %d events flagged" % (len(hits), len(evs)))
    for ev, ds in hits[-limit:]:
        print("  %s  %-24s %s" % (_when(ev.get("ts")), (ev.get("agent") or "?")[:24], ", ".join(d for d in ds if d) or "-"))
        print("  %16s  %-24s %s" % ("", ev.get("tool") or "", _short(ev, 110)))
    if len(hits) > limit:
        print("  … %d older; --limit N shows more" % (len(hits) - limit))
    return 0


def _hunt_sessions(r, evs, limit):
    by = {}
    for ev in evs:
        by.setdefault(ev.get("session_id") or "", []).append(ev)
    found = []
    for sid, l in by.items():
        l.sort(key=lambda e: e.get("ts") or 0)
        seen = set()
        for i in range(len(l)):        # every hour of the session, ending at each event
            end = l[i].get("ts") or 0
            win = [e for e in l[max(0, i - 500):i + 1] if (e.get("ts") or 0) >= end - 3600]
            for d in engine.apply(r, win):
                if d not in seen:
                    seen.add(d)
                    found.append((end, l[i].get("agent"), sid, d))
    print("%d finding%s in %d sessions" % (len(found), "" if len(found) == 1 else "s", len(by)))
    for ts, agent, sid, d in found[-limit:]:
        print("  %s  %-24s %s  (session %s)" % (_when(ts), (agent or "?")[:24], d or "-", str(sid)[:12]))
    return 0


def _hunt_records(r, limit):
    from .collectors import snapshot
    recs = [x for x in snapshot().get("agents", []) if x.get("pid")]
    hits = [(x, engine.apply(r, x)) for x in recs]
    hits = [(x, ds) for x, ds in hits if ds]
    print("%d of %d running agents flagged (record rules look at the agents running now)" % (len(hits), len(recs)))
    for x, ds in hits[:limit]:
        print("  %-24s pid %-7s %-28s %s" % (x.get("agent"), x.get("pid"), (x.get("project") or "-")[:28],
                                             ", ".join(d for d in ds if d) or "-"))
    return 0


def cmd_hunt(a):
    try:
        r = _load_one(a.rule)
    except loader.RuleError as e:
        print("ERROR %s" % e)
        return 1
    print("hunting with %s (%s, %s): %s" % (r.id, r.kind, r.severity, r.title))
    if r.kind == "record":
        return _hunt_records(r, a.limit)
    evs = []
    sources = []
    if a.transcripts:
        evs += _transcript_events()
        sources.append("Claude Code transcripts")
    if a.log or not a.transcripts:
        path = a.log or events.LOG_FILE
        evs += _log_events(path)
        sources.append(path)
    print("data: %s" % ", ".join(sources))
    if a.days:
        since = time.time() - a.days * 86400
        evs = [e for e in evs if (e.get("ts") or 0) >= since]
    evs.sort(key=lambda e: e.get("ts") or 0)
    return _hunt_sessions(r, evs, a.limit) if r.kind == "session" else _hunt_events(r, evs, a.limit)


def main(argv):
    ap = argparse.ArgumentParser(prog="cadre rules", description="Detection rules: list, validate, test, hunt.",
                                 epilog="How to write a rule: docs/detection/WRITING_RULES.md")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("list", help="every rule, by category")
    p.add_argument("--attack", action="store_true", help="show the MITRE ATT&CK techniques")
    p = sub.add_parser("validate", help="check rule files or folders")
    p.add_argument("paths", nargs="*", help="rule files or rules folders (default: shipped + yours)")
    p = sub.add_parser("test", help="run rules' own hits and misses")
    p.add_argument("rules", nargs="*", help="rule names or files (default: every rule)")
    p.add_argument("-v", "--verbose", action="store_true", help="list passing rules too")
    p = sub.add_parser("hunt", help="run a rule over real data before you commit it")
    p.add_argument("rule", help="a rule name or a .yml file")
    p.add_argument("--log", help="an events.jsonl (default: cADRe's own log)")
    p.add_argument("--transcripts", action="store_true", help="Claude Code transcripts (add --log for both)")
    p.add_argument("--days", type=float, help="only the last N days")
    p.add_argument("--limit", type=int, default=20, help="findings shown (default 20)")
    a = ap.parse_args(argv)
    if not a.cmd:
        a = ap.parse_args(["list"] + argv)
    return {"list": cmd_list, "validate": cmd_validate, "test": cmd_test, "hunt": cmd_hunt}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
