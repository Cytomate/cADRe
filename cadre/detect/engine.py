"""The rule engine: what a rule is, the registry, and the three ways rules are run.

Rules are Sigma rules (YAML) in cadre/detections/, compiled by loader.py; this module only
knows the compiled form. A rule's fn looks at a *view* (taxonomy.View: the Sigma fields of an
event or agent record) and returns what it found: None/False/"" for nothing, True, a short
detail string, or a list of them. By what it looks at:

    event     one hook event          fn(view)          logsource agent_event
    session   one session's events    fn([views])       a Sigma correlation over agent_event
    record    one live agent record   fn(view)          logsource agent_process

The engine turns that into Finding dicts, catches any exception a rule raises (a broken rule
must never break the dashboard), and attaches the rule's id, severity, category and title.
Every rule also carries `hits` and `misses` (cADRe events/records it must and must not flag);
tests/test_detect.py runs them for every rule. The decorators below make a rule from a Python
function; they are kept for tests.

Severities: "info" (a risky setup, shown on the agent only), "warn" and "high" (the tracker
goes after these: police droid, Risk flags total, red marks in the feed). Sigma levels map to
them: informational, low -> info; medium -> warn; high, critical -> high.
"""
import re
from dataclasses import dataclass, field
from typing import Callable, Dict, List

from . import taxonomy

SEVERITIES = ("info", "warn", "high")
KINDS = ("event", "session", "record")


@dataclass
class Rule:
    id: str                     # stable, kebab-case: "rm-rf", "sensitive-path"
    kind: str                   # event | session | record
    category: str               # commands | scope | secrets | runaway | process (= its folder in detections/)
    severity: str
    title: str                  # what the user sees: "Recursive force delete"
    fn: Callable
    hits: List = field(default_factory=list)
    misses: List = field(default_factory=list)
    doc: str = ""               # the rule's description
    status: str = "stable"      # experimental | test | stable
    tags: List = field(default_factory=list)       # e.g. attack.impact, attack.t1485
    source: str = ""            # the YAML file it came from ("" for a rule written in Python)
    uuid: str = ""              # the Sigma id
    level: str = ""             # the Sigma level (severity is what cADRe makes of it)
    origin: str = "shipped"     # shipped | user (~/.cadre/rules)
    warnings: List = field(default_factory=list)   # things `cadre rules validate` points out

    @property
    def attack(self):
        """MITRE ATT&CK technique ids from the tags: ["T1485", "T1059.004"]."""
        return [t[7:].upper() for t in self.tags if re.match(r"attack\.t\d{4}(\.\d{3})?$", t)]


RULES: Dict[str, Rule] = {}


def register(rule):
    """Add a Rule to the registry (ids are unique)."""
    if rule.severity not in SEVERITIES:
        raise ValueError("%s: severity must be one of %s" % (rule.id, SEVERITIES))
    if rule.id in RULES:
        raise ValueError("duplicate detection rule id: %s" % rule.id)
    RULES[rule.id] = rule
    return rule


def _register(kind, id, category, severity, title, hits=(), misses=()):
    if severity not in SEVERITIES:
        raise ValueError("%s: severity must be one of %s" % (id, SEVERITIES))

    def deco(fn):
        register(Rule(id, kind, category, severity, title, fn, list(hits), list(misses), (fn.__doc__ or "").strip()))
        return fn
    return deco


def event_rule(id, category, severity, title, hits=(), misses=()):
    return _register("event", id, category, severity, title, hits, misses)


def session_rule(id, category, severity, title, hits=(), misses=()):
    return _register("session", id, category, severity, title, hits, misses)


def record_rule(id, category, severity, title, hits=(), misses=()):
    return _register("record", id, category, severity, title, hits, misses)


def _details(out):
    if not out:
        return []
    if out is True:
        return [""]
    if isinstance(out, str):
        return [out]
    return [str(x) for x in out if x]


VIEW = {"event": taxonomy.view_event, "record": taxonomy.view_record,
        "session": lambda evs: [taxonomy.view_event(e) for e in evs]}


def apply(rule, x):
    """The details one rule finds in a cADRe event, record or list of events (may raise)."""
    return _details(rule.fn(VIEW[rule.kind](x)))


def _run(kind, arg):
    found = []
    view = VIEW[kind](arg)
    for r in RULES.values():
        if r.kind != kind:
            continue
        try:
            details = _details(r.fn(view))
        except Exception:                  # a broken rule must never break the snapshot
            continue
        for d in details:
            found.append({"rule": r.id, "severity": r.severity, "category": r.category,
                          "title": r.title, "detail": d})
    return found


def check_event(ev):
    """Findings for one hook event (pure: the same event always gives the same findings)."""
    return _run("event", ev) if isinstance(ev, dict) else []


def check_session(events):
    """Findings over one session's events, oldest first (loops, bursts)."""
    return _run("session", list(events)) if events else []


def check_record(rec):
    """Findings for one live agent record (its process, folder and permission mode)."""
    return _run("record", rec)


def rank(severity):
    return SEVERITIES.index(severity) if severity in SEVERITIES else 0


def flag_text(f):
    """A finding as the one-line flag shown on agent cards, the menu bar and the tray."""
    return f["title"] + (" (%s)" % f["detail"] if f.get("detail") else "")
