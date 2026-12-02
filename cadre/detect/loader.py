"""Sigma rules for cADRe: read, check and compile them into engine.Rule objects.

Rules are Sigma (https://sigmahq.io, specification 2.1) on cADRe's own log sources (see
taxonomy.py), one rule per file: `cadre/detections/<category>/<name>.yml`. A Sigma
correlation rule (the session rules: loops, bursts) is a file of several YAML documents: the
correlation first, then the base rules it counts. cADRe adds one attribute Sigma allows as
a custom field: `tests` (hits and misses). Format and workflow: docs/detection/WRITING_RULES.md.

What is supported of Sigma, and what is refused (never silently ignored):

    detection   selections (mapping = AND, list of mappings = OR, list of values = OR),
                field: null, a condition string (or a list of them, OR'ed) with and / or / not,
                brackets, `1 of x*`, `all of x*`, `1 of them`, `all of them`
    modifiers   contains startswith endswith all re (+ i m s) exists cased windash neq gt gte lt lte
    correlation event_count, value_count; group-by, timespan, condition, generate
    refused     keyword (field-less) searches, base64 / base64offset / utf16* / wide / cidr /
                expand / fieldref / time modifiers, temporal and value_sum/avg/percentile
                correlations, aliases, other products' log sources

Regexes are Python's `re`, searched anywhere in the value (Sigma's portable subset has no
lookarounds or \\b; cADRe runs them anyway, other Sigma tools may not convert such a rule).
Plain values match the whole field, case-insensitively, with `*` and `?` wildcards.

Every problem is a RuleError naming the file and the fix; things that are allowed but probably
not meant (an unknown top-level attribute, an unused selection) are warnings. Nothing here
imports the rest of cADRe.
"""
import os
import re
from collections import Counter

from . import taxonomy, yamlite
from .engine import Rule
from .helpers import excerpt

SHIPPED = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "detections")
PIPELINE_FILE = "_pipeline.yml"
CONFIG_FILE = "_config.yml"

LEVELS = {"informational": "info", "low": "info", "medium": "warn", "high": "high", "critical": "high"}
STATUSES = ("stable", "test", "experimental", "deprecated", "unsupported")
COMMON_KEYS = {"title", "id", "name", "related", "taxonomy", "status", "description", "license", "author",
               "references", "date", "modified", "fields", "falsepositives", "level", "tags", "scope"}
RULE_KEYS = COMMON_KEYS | {"logsource", "detection"}
CORRELATION_KEYS = COMMON_KEYS | {"correlation"}
CADRE_KEYS = {"tests"}
MODIFIERS = {"contains", "startswith", "endswith", "all", "re", "i", "m", "s", "exists", "cased", "windash",
             "neq", "gt", "gte", "lt", "lte"}
NOT_SUPPORTED = {"base64", "base64offset", "utf16", "utf16le", "utf16be", "wide", "cidr", "expand", "fieldref",
                 "minute", "hour", "day", "week", "month", "year"}
CORRELATION_TYPES = ("event_count", "value_count")
NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\Z")
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")
TAG = re.compile(r"[a-z0-9_-]+(?:\.[a-z0-9_-]+)+\Z")
# ATT&CK v19 tactics, as Sigma tags them (v19 split defense evasion into stealth and defense-impairment)
ATTACK_TACTICS = {"reconnaissance", "resource-development", "initial-access", "execution", "persistence",
                  "privilege-escalation", "stealth", "defense-impairment", "credential-access", "discovery",
                  "lateral-movement", "collection", "command-and-control", "exfiltration", "impact"}
MID_FLAG = re.compile(r"(?<!\()\(\?[aiLmsux]+\)")
DETAIL_WIDTH = 80


class RuleError(ValueError):
    def __init__(self, source, msg):
        self.source, self.msg = source, msg
        super().__init__("%s: %s" % (source, msg))


def _yaml_error(path, e):
    return RuleError(path, e.msg if e.line is None else "line %s: %s" % (e.line, e.msg))


# -- pipeline data ------------------------------------------------------------------------------

def load_pipeline(path):
    """agent_dirs, secret_kinds and snippets from _pipeline.yml (see that file)."""
    if not os.path.isfile(path):
        return {}
    try:
        doc = yamlite.load_file(path) or {}
    except yamlite.YAMLError as e:
        raise _yaml_error(path, e)
    if not isinstance(doc, dict) or set(doc) - {"agent_dirs", "secret_kinds", "snippets"}:
        raise RuleError(path, "expected agent_dirs, secret_kinds and snippets at the top")
    if not isinstance(doc.get("agent_dirs", []), list) or not all(isinstance(d, str) for d in doc.get("agent_dirs", [])):
        raise RuleError(path, "agent_dirs: a list of folder names")
    for row in doc.get("secret_kinds") or []:
        if not (isinstance(row, dict) and set(row) == {"kind", "regex"} and isinstance(row["regex"], str)):
            raise RuleError(path, "secret_kinds: each row is {kind: ..., regex: '...'}")
        _compile(row["regex"], 0, path, "secret kind %s" % row["kind"])
    snips = doc.get("snippets") or {}
    if not isinstance(snips, dict) or not all(isinstance(v, str) for v in snips.values()):
        raise RuleError(path, "snippets: a name and a regex string each")
    return doc


def _compile(pattern, flags, source, what):
    if MID_FLAG.search(pattern[1:]):
        raise RuleError(source, "%s: a flag like (?i) must be at the very start (or use |re|i)" % what)
    try:
        return re.compile(pattern, flags)
    except re.error as e:
        raise RuleError(source, "%s: bad regex: %s" % (what, e))


# -- values -------------------------------------------------------------------------------------

def wildcard_regex(value, windash=False):
    """A Sigma string value as a regex: * and ? are wildcards; a backslash before them escapes
    them (\\* is a star, \\\\* a backslash then a wildcard); elsewhere \\\\ is one backslash."""
    out, i, n = [], 0, len(value)
    dash = "[-/–—―]"
    while i < n:
        c = value[i]
        if c == "\\":
            j = i
            while j < n and value[j] == "\\":
                j += 1
            k = j - i
            if j < n and value[j] in "*?":
                out.append(re.escape("\\" * (k // 2)))
                out.append(re.escape(value[j]) if k % 2 else (".*" if value[j] == "*" else "."))
                i = j + 1
            else:
                out.append(re.escape("\\" * ((k + 1) // 2)))
                i = j
            continue
        out.append(".*" if c == "*" else "." if c == "?" else dash if windash and c == "-" else re.escape(c))
        i += 1
    return "".join(out)


def _field_item(key, value, ctx, where):
    """fn(view) -> (matched, detail) for one `Field|modifiers: value(s)` of a selection."""
    src = ctx["source"]
    parts = key.split("|")
    field, mods = parts[0], parts[1:]
    known = taxonomy.FIELDS[ctx["logsource"]]
    if field not in known:
        raise RuleError(src, "%s: %s has no field %r (known: %s)" % (where, ctx["logsource"], field, ", ".join(sorted(known))))
    for m in mods:
        if m in NOT_SUPPORTED:
            raise RuleError(src, "%s: the |%s modifier is valid Sigma but not supported by cADRe" % (where, m))
        if m not in MODIFIERS:
            raise RuleError(src, "%s: unknown modifier |%s" % (where, m))
    if any(m in "ims" for m in mods) and "re" not in mods:
        raise RuleError(src, "%s: |i, |m and |s go after |re" % where)
    kinds = [m for m in mods if m in ("contains", "startswith", "endswith", "re", "exists", "gt", "gte", "lt", "lte")]
    if len(kinds) > 1:
        raise RuleError(src, "%s: one of contains, startswith, endswith, re, exists, gt, gte, lt, lte" % where)
    kind = kinds[0] if kinds else "equals"
    values = value if isinstance(value, list) else [value]
    if not values:
        raise RuleError(src, "%s: an empty list matches nothing" % where)
    if any(isinstance(v, (dict, list)) for v in values):
        raise RuleError(src, "%s: values are strings, numbers, true/false or null" % where)
    if None in values and len(values) > 1:
        raise RuleError(src, "%s: null can't be part of a list (use a separate selection)" % where)
    every = "all" in mods
    if every and len(values) < 2:
        raise RuleError(src, "%s: |all needs a list of two or more values" % where)
    neq = "neq" in mods

    if kind == "exists":
        if len(values) != 1 or not isinstance(values[0], bool):
            raise RuleError(src, "%s: |exists takes true or false" % where)
        want = values[0]
        return lambda v: ((v.get(field) is not None) == want, None)

    if kind in ("gt", "gte", "lt", "lte"):
        if not all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in values):
            raise RuleError(src, "%s: |%s takes a number" % (where, kind))
        cmp = {"gt": lambda a, b: a > b, "gte": lambda a, b: a >= b,
               "lt": lambda a, b: a < b, "lte": lambda a, b: a <= b}[kind]
        tests = [lambda e, x=x: isinstance(e, (int, float)) and not isinstance(e, bool) and cmp(e, x) for x in values]
    elif kind == "re":
        flags = (re.I if "i" in mods else 0) | (re.M if "m" in mods else 0) | (re.S if "s" in mods else 0)
        if not all(isinstance(x, str) and x for x in values):
            raise RuleError(src, "%s: |re takes a regex string (in single quotes)" % where)
        rxs = [_compile(x, flags, src, where) for x in values]
        tests = [lambda e, rx=rx: _span(rx.search(e)) if isinstance(e, str) else None for rx in rxs]
    else:
        flags = re.S | (0 if "cased" in mods else re.I)
        tests = []
        for x in values:
            if x is None:
                continue
            if isinstance(x, bool) or isinstance(x, (int, float)) and kind == "equals":
                tests.append(lambda e, x=x: e == x if isinstance(e, (bool, int, float)) else
                             isinstance(e, str) and not isinstance(x, bool) and e.lower() == str(x).lower())
                continue
            p = wildcard_regex(str(x), "windash" in mods)
            rx = re.compile({"equals": "(?:%s)\\Z", "startswith": "(?:%s)", "endswith": "(?:%s)\\Z",
                             "contains": "(?:%s)"}[kind] % p, flags)
            use = rx.match if kind in ("equals", "startswith") else rx.search
            tests.append(lambda e, use=use: _span(use(e)) if isinstance(e, str) else None)

    def run(v):
        fv = v.get(field)
        if fv is None:
            return (None in values and not neq), None
        elems = fv if isinstance(fv, list) else [fv]
        detail, results = None, []
        for t in tests:
            hit = None
            for e in elems:
                h = t(e)
                if h:
                    hit = h
                    if isinstance(h, tuple) and detail is None:
                        detail = excerpt(e, h)
                    break
            results.append(bool(hit))
        if None in values:
            results.append(False)
        ok = all(results) if every else any(results)
        return (not ok, None) if neq else (ok, detail)
    return run


def _span(m):
    return m.span() if m else None


def _selection(name, body, ctx):
    src = ctx["source"]
    where = "detection.%s" % name
    if isinstance(body, dict):
        if not body:
            raise RuleError(src, "%s: empty" % where)
        items = [_field_item(k, v, ctx, "%s.%s" % (where, k)) for k, v in body.items()]
        return _all(items)
    if isinstance(body, list) and body and all(isinstance(b, dict) for b in body):
        return _any([_selection("%s[%d]" % (name, i), b, ctx) for i, b in enumerate(body)])
    raise RuleError(src, "%s: cADRe needs field: value mappings (keyword searches without a field "
                         "aren't supported)" % where)


def _all(fns):
    def run(v):
        detail = None
        for f in fns:
            ok, d = f(v)
            if not ok:
                return False, None
            detail = detail or d
        return True, detail
    return run


def _any(fns):
    def run(v):
        for f in fns:
            ok, d = f(v)
            if ok:
                return True, d
        return False, None
    return run


# -- conditions ---------------------------------------------------------------------------------

_TOKEN = re.compile(r"\s*(?:(\()|(\))|(1|all)\s+of\s+([\w*]+)|([\w*]+))")


def compile_condition(text, sels, src):
    """fn(view) for a Sigma condition over the named selections. Precedence, loosest first:
    or, and, not, `x of`, brackets."""
    if not isinstance(text, str) or not text.strip():
        raise RuleError(src, "detection.condition: a string such as 'selection and not filter'")
    toks, pos = [], 0
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if not m or m.end() == pos:
            if text[pos:].strip():
                raise RuleError(src, "detection.condition: can't read %r" % text[pos:].strip())
            break
        pos = m.end()
        if m.group(1):
            toks.append(("(",))
        elif m.group(2):
            toks.append((")",))
        elif m.group(3):
            toks.append(("of", m.group(3), m.group(4)))
        else:
            w = m.group(5)
            toks.append((w.lower(),) if w.lower() in ("and", "or", "not") else ("id", w))
    used = set()
    k = [0]

    def peek():
        return toks[k[0]] if k[0] < len(toks) else None

    def take():
        t = peek()
        k[0] += 1
        return t

    def names(pat):
        if pat == "them":
            out = [n for n in sels if not n.startswith("_")]
        else:
            rx = re.compile(re.escape(pat).replace(r"\*", ".*") + r"\Z")
            out = [n for n in sels if rx.match(n)]
        if not out:
            raise RuleError(src, "detection.condition: %r matches no selection" % pat)
        used.update(out)
        return out

    def atom():
        t = take()
        if t is None:
            raise RuleError(src, "detection.condition: ends too early")
        if t[0] == "(":
            fn = expr()
            if take() != (")",):
                raise RuleError(src, "detection.condition: missing )")
            return fn
        if t[0] == "of":
            fns = [sels[n] for n in names(t[2])]
            return _any(fns) if t[1] == "1" else _all(fns)
        if t[0] == "id":
            if "*" in t[1]:
                raise RuleError(src, "detection.condition: a wildcard name needs '1 of' or 'all of'")
            if t[1] not in sels:
                raise RuleError(src, "detection.condition: no selection named %r" % t[1])
            used.add(t[1])
            return sels[t[1]]
        raise RuleError(src, "detection.condition: unexpected %r" % t[0])

    def unary():
        if peek() == ("not",):
            take()
            inner = unary()
            return lambda v: (not inner(v)[0], None)
        return atom()

    def conj():
        fns = [unary()]
        while peek() == ("and",):
            take()
            fns.append(unary())
        return fns[0] if len(fns) == 1 else _all(fns)

    def expr():
        fns = [conj()]
        while peek() == ("or",):
            take()
            fns.append(conj())
        return fns[0] if len(fns) == 1 else _any(fns)

    fn = expr()
    if peek() is not None:
        raise RuleError(src, "detection.condition: unexpected %r" % (peek()[-1],))
    return fn, used


# -- documents ----------------------------------------------------------------------------------

def _meta(doc, src, keys, warnings, generating):
    """Checks shared by detection and correlation documents."""
    for k in sorted(set(doc) - keys - CADRE_KEYS):
        warnings.append("%s is not a Sigma attribute cADRe knows; it is ignored" % k)
    if not isinstance(doc.get("title"), str) or not doc["title"].strip():
        raise RuleError(src, "title is required")
    name = doc.get("name")
    if not isinstance(name, str) or not NAME.match(name):
        raise RuleError(src, "name is required by cADRe: lower-case words joined by - (like git-force-push)")
    if doc.get("id") is None:
        warnings.append("no id: Sigma rules carry a UUID (e.g. from python -c \"import uuid; print(uuid.uuid4())\")")
    elif not UUID.match(str(doc["id"])):
        raise RuleError(src, "id: a UUID like 929a690e-bef0-4204-a928-ef5e620d6fcc")
    if doc.get("status") is not None and doc["status"] not in STATUSES:
        raise RuleError(src, "status: one of %s" % ", ".join(STATUSES))
    if doc.get("level") is not None and doc["level"] not in LEVELS:
        raise RuleError(src, "level: one of %s" % ", ".join(LEVELS))
    if generating and doc.get("level") is None:
        raise RuleError(src, "level is required (informational, low, medium, high or critical)")
    for k in ("date", "modified"):
        if doc.get(k) is not None and not re.match(r"\d{4}-\d{2}-\d{2}\Z", str(doc[k])):
            raise RuleError(src, "%s: a date, YYYY-MM-DD" % k)
    for k in ("description", "author", "license"):
        if doc.get(k) is not None and not isinstance(doc[k], str):
            raise RuleError(src, "%s: text" % k)
    tags = doc.get("tags") or []
    if not isinstance(tags, list) or not all(isinstance(t, str) and TAG.match(t) for t in tags):
        raise RuleError(src, "tags: a list like [attack.impact, attack.t1485] (lower case, namespace.value)")
    for t in tags:
        if t.startswith("attack.") and not re.match(r"attack\.t\d{4}(?:\.\d{3})?\Z", t) and t[7:] not in ATTACK_TACTICS \
                and not re.match(r"attack\.[gs]\d{4}\Z", t):
            raise RuleError(src, "tags: %r is not an ATT&CK tactic or technique (tactics: %s)"
                            % (t, ", ".join(sorted(ATTACK_TACTICS))))
    for k in ("references", "falsepositives", "scope"):
        v = doc.get(k)
        if v is not None and not (isinstance(v, list) and all(isinstance(x, str) for x in v)):
            raise RuleError(src, "%s: a list of strings" % k)


def _detail_fields(doc, src, logsource):
    if "fields" not in doc:
        return None
    f = doc["fields"]
    if not isinstance(f, list) or not all(isinstance(x, str) for x in f):
        raise RuleError(src, "fields: a list of field names")
    for x in f:
        if x not in taxonomy.FIELDS[logsource]:
            raise RuleError(src, "fields: %s has no field %r" % (logsource, x))
    return f


def _render(values):
    vals = [", ".join(map(str, v)) if isinstance(v, list) else str(v) for v in values if v not in (None, "", [])]
    s = ", ".join(vals)
    if len(s) <= DETAIL_WIDTH:
        return s
    return "…" + s[-(DETAIL_WIDTH - 1):] if len(vals) == 1 else s[:DETAIL_WIDTH - 1] + "…"


class Doc:
    """One YAML document of a rule file, compiled as far as it can be on its own."""

    def __init__(self, doc, path, category, origin, in_correlation_file):
        self.doc, self.path, self.category, self.origin = doc, path, category, origin
        self.base_only = in_correlation_file and "correlation" not in doc
        self.warnings = []
        self.name = doc.get("name") if isinstance(doc, dict) else None
        self.match = None            # detection rules: fn(view) -> (matched, detail)
        self.fn = None               # what the engine runs
        self.logsource = None
        self.generate, self.bases = False, []


def compile_detection(d):
    doc, src = d.doc, d.path
    _meta(doc, src, RULE_KEYS, d.warnings, generating=not d.base_only)
    ls = doc.get("logsource")
    if not isinstance(ls, dict) or not ls:
        raise RuleError(src, "logsource is required: {product: cadre, category: agent_event | agent_process}")
    if ls.get("product") != taxonomy.PRODUCT or ls.get("category") not in taxonomy.FIELDS:
        raise RuleError(src, "logsource %s is not one of cADRe's: product: cadre, category: %s"
                        % (ls, " or ".join(taxonomy.FIELDS)))
    if set(ls) - {"product", "category", "service", "definition"}:
        raise RuleError(src, "logsource: product, category, service, definition")
    d.logsource = ls["category"]
    det = doc.get("detection")
    if not isinstance(det, dict) or "condition" not in det:
        raise RuleError(src, "detection is required, with selections and a condition")
    if "timeframe" in det:
        raise RuleError(src, "detection.timeframe is deprecated in Sigma; count over time with a correlation rule")
    ctx = {"source": src, "logsource": d.logsource}
    sels = {k: _selection(k, v, ctx) for k, v in det.items() if k != "condition"}
    if not sels:
        raise RuleError(src, "detection: at least one selection")
    conds = det["condition"] if isinstance(det["condition"], list) else [det["condition"]]
    fns, used = [], set()
    for c in conds:
        fn, u = compile_condition(c, sels, src)
        fns.append(fn)
        used |= u
    for k in sorted(set(sels) - used):
        d.warnings.append("selection %r is not used in the condition" % k)
    match = fns[0] if len(fns) == 1 else _any(fns)
    fields = _detail_fields(doc, src, d.logsource)

    def fn(view):
        ok, detail = match(view)
        if not ok:
            return None
        if fields is None:
            return detail or True
        return _render([view.get(f) for f in fields]) or True
    d.match = match
    d.fn = fn
    return d


TIMESPAN = re.compile(r"(\d+)([smhd])\Z")


def compile_correlation(d, by_name):
    doc, src = d.doc, d.path
    _meta(doc, src, CORRELATION_KEYS, d.warnings, generating=True)
    c = doc.get("correlation")
    if not isinstance(c, dict):
        raise RuleError(src, "correlation: type, rules, group-by, timespan, condition")
    for k in sorted(set(c) - {"type", "rules", "group-by", "timespan", "condition", "generate", "aliases"}):
        raise RuleError(src, "correlation: unknown key %s" % k)
    if "aliases" in c:
        raise RuleError(src, "correlation.aliases is valid Sigma but not supported by cADRe")
    if c.get("type") not in CORRELATION_TYPES:
        raise RuleError(src, "correlation.type: cADRe supports %s" % ", ".join(CORRELATION_TYPES))
    names = c.get("rules")
    names = [names] if isinstance(names, str) else names
    if not isinstance(names, list) or not names:
        raise RuleError(src, "correlation.rules: the names of the rules it counts")
    bases = []
    for n in names:
        b = by_name.get(n)
        if b is None or b.match is None:
            raise RuleError(src, "correlation.rules: no detection rule named %r" % n)
        if b.logsource != taxonomy.EVENT:
            raise RuleError(src, "correlation.rules: %s is not an agent_event rule" % n)
        bases.append(b.match)
    group = c.get("group-by") or []
    group = [group] if isinstance(group, str) else group
    if not isinstance(group, list) or not all(g in taxonomy.EVENT_FIELDS for g in group):
        raise RuleError(src, "correlation.group-by: agent_event field names")
    m = TIMESPAN.match(str(c.get("timespan") or ""))
    if not m:
        raise RuleError(src, "correlation.timespan: a number and s, m, h or d (like 10m)")
    span = int(m.group(1)) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[m.group(2)]
    cond = c.get("condition")
    ops = {"gt": lambda a, b: a > b, "gte": lambda a, b: a >= b, "lt": lambda a, b: a < b,
           "lte": lambda a, b: a <= b, "eq": lambda a, b: a == b, "neq": lambda a, b: a != b}
    if not isinstance(cond, dict):
        raise RuleError(src, "correlation.condition: like {gte: 3}")
    checks = [(ops[k], v) for k, v in cond.items() if k in ops]
    if not checks or set(cond) - set(ops) - {"field"} or \
            not all(isinstance(v, int) and not isinstance(v, bool) for _, v in checks):
        raise RuleError(src, "correlation.condition: gt, gte, lt, lte, eq or neq with a whole number (like {gte: 3})")
    field = cond.get("field")
    if c["type"] == "value_count":
        if field not in taxonomy.EVENT_FIELDS:
            raise RuleError(src, "correlation.condition.field: the field whose distinct values are counted")
    elif field is not None:
        raise RuleError(src, "correlation.condition.field is for value_count")
    generate = c.get("generate", False)
    if not isinstance(generate, bool):
        raise RuleError(src, "correlation.generate: true or false")
    d.generate, d.bases = generate, names
    fields = _detail_fields(doc, src, taxonomy.EVENT)
    text = str(c["timespan"])

    def fn(views):
        evs = [v for v in views if any(b(v)[0] for b in bases)]
        groups = {}
        for v in evs:
            groups.setdefault(tuple(_key(v.get(g)) for g in group), []).append(v)
        out = []
        for key, vs in groups.items():
            vs.sort(key=lambda v: v.ts)
            best = _best(vs, span, field)
            if not all(op(best, x) for op, x in checks):
                continue
            shown, known = "", dict(zip(group, key))
            for f in fields or []:                # the first of the fields that has a value
                val = known[f] if f in known else vs[-1].get(f)
                if val not in (None, "", (), []):
                    shown = _render([list(val) if isinstance(val, tuple) else val])
                    break
            out.append(("%d× %s" % (best, shown)) if shown else "%d in %s" % (best, text))
        return out
    d.fn = fn
    return d


def _key(v):
    return tuple(v) if isinstance(v, list) else ("" if v is None else v)


def _best(vs, span, field):
    """The most events (or, with field, distinct values of it) within any span of seconds."""
    best, j, seen = 0, 0, Counter()
    for i, v in enumerate(vs):
        if field:
            seen[_key(v.get(field))] += 1
        while vs[i].ts - vs[j].ts > span:
            if field:
                k = _key(vs[j].get(field))
                seen[k] -= 1
                if not seen[k]:
                    del seen[k]
            j += 1
        best = max(best, len(seen) if field else i - j + 1)
    return best


# -- tests --------------------------------------------------------------------------------------

def _examples(tests, kind, src):
    if not isinstance(tests, dict) or set(tests) - {"hits", "misses"}:
        raise RuleError(src, "tests: hits and misses")
    out = []
    for k in ("hits", "misses"):
        xs = tests.get(k)
        if not isinstance(xs, list) or not xs:
            raise RuleError(src, "tests.%s: at least one example" % k)
        out.append([_example(x, kind, src, "tests.%s[%d]" % (k, i)) for i, x in enumerate(xs)])
    return out


def _raw(x, source, src, where):
    try:
        return taxonomy.raw_from_example(x, source)
    except KeyError as e:
        name = e.args[0]
        hint = ("a computed field can't be set; set the fields it is worked out from"
                if name in taxonomy.FIELDS[source] else "unknown field (a ': ' in a plain string makes it a mapping: quote it)")
        raise RuleError(src, "%s: %s: %s" % (where, name, hint))


def _example(x, kind, src, where):
    """A test example as a cADRe event or record. Event rules: a string is a shell command run
    by the Bash tool, a mapping is an event in Sigma field names. Correlations: a list of
    events and {repeat: N, every: S, event: {...}} blocks ({i} = the event's number). Record
    rules: a record in Sigma field names."""
    if kind == "event":
        if isinstance(x, str):
            return {"tool": "Bash", "command": x}
        if isinstance(x, dict):
            return _raw(x, taxonomy.EVENT, src, where)
        raise RuleError(src, "%s: a command string or an event mapping" % where)
    if kind == "record":
        if isinstance(x, dict):
            return _raw(x, taxonomy.PROCESS, src, where)
        raise RuleError(src, "%s: a record mapping" % where)
    if not isinstance(x, list):
        raise RuleError(src, "%s: a list of events (or repeat blocks)" % where)
    evs, ts = [], 1000.0
    for item in x:
        if isinstance(item, dict) and "repeat" in item:
            if set(item) - {"repeat", "every", "start", "event"} or not isinstance(item.get("event"), dict):
                raise RuleError(src, "%s: {repeat: N, every: seconds, start: ts, event: {...}}" % where)
            base = _raw(item["event"], taxonomy.EVENT, src, where)
            ts = float(item.get("start", ts))
            step = float(item.get("every", 1))
            for i in range(int(item["repeat"])):
                e = {k: (v.replace("{i}", str(i)) if isinstance(v, str) else v) for k, v in base.items()}
                evs.append(dict({"ts": ts}, **e))
                ts += step
        elif isinstance(item, dict):
            evs.append(dict({"ts": ts}, **_raw(item, taxonomy.EVENT, src, where)))
            ts += 1
        else:
            raise RuleError(src, "%s: events are mappings" % where)
    return evs


def _rule(d):
    doc = d.doc
    if doc.get("level") not in LEVELS:
        raise RuleError(d.path, "level is required (informational, low, medium, high or critical)")
    kind = "session" if "correlation" in doc else ("record" if d.logsource == taxonomy.PROCESS else "event")
    if "tests" not in doc:
        raise RuleError(d.path, "tests is required by cADRe: examples it must flag (hits) and must not (misses)")
    hits, misses = _examples(doc["tests"], kind, d.path)
    return Rule(d.name, kind, d.category, LEVELS[doc["level"]], doc["title"].strip(), d.fn, hits, misses,
                (doc.get("description") or "").strip(), doc.get("status") or "experimental", list(doc.get("tags") or []),
                d.path, str(doc.get("id") or ""), doc["level"], d.origin, d.warnings)


# -- files and folders --------------------------------------------------------------------------

def rule_files(root):
    """Every <category>/<name>.yml under root, sorted (names starting with _ or . are skipped)."""
    out = []
    if not os.path.isdir(root):
        return out
    for cat in sorted(os.listdir(root)):
        d = os.path.join(root, cat)
        if not os.path.isdir(d) or cat.startswith((".", "_")):
            continue
        for name in sorted(os.listdir(d)):
            if name.endswith((".yml", ".yaml")) and not name.startswith((".", "_")):
                out.append((cat, os.path.join(d, name)))
    return out


def read_file(path, category, origin="shipped"):
    """The documents of one rule file. Raises RuleError."""
    try:
        with open(path, encoding="utf-8") as f:
            docs = yamlite.load_all(f.read(), path)
    except yamlite.YAMLError as e:
        raise _yaml_error(path, e)
    except (OSError, UnicodeDecodeError) as e:
        raise RuleError(path, "can't read: %s" % e)
    if not docs or not all(isinstance(x, dict) for x in docs):
        raise RuleError(path, "a rule file holds Sigma rules (mappings of title, logsource, detection, ...)")
    corr = [x for x in docs if "correlation" in x]
    if len(docs) > 1 and len(corr) != 1:
        raise RuleError(path, "a file with several documents holds one correlation and the rules it counts")
    out = [Doc(x, path, category, origin, bool(corr)) for x in docs]
    main = corr[0] if corr else docs[0]
    if not isinstance(main.get("name"), str) or not NAME.match(main["name"]):
        raise RuleError(path, "name is required by cADRe: lower-case words joined by - (like git-force-push)")
    stem = os.path.splitext(os.path.basename(path))[0]
    if main.get("name") != stem:
        raise RuleError(path, "the file name must be the rule's name: %s.yml" % main.get("name"))
    return out


def load_config(root):
    """A rules folder's _config.yml: {disabled: [names]}."""
    path = os.path.join(root, CONFIG_FILE)
    if not os.path.isfile(path):
        return {}
    try:
        doc = yamlite.load_file(path) or {}
    except yamlite.YAMLError as e:
        raise _yaml_error(path, e)
    if not isinstance(doc, dict) or set(doc) - {"disabled"} or \
            not (isinstance(doc.get("disabled", []), list) and all(isinstance(x, str) for x in doc.get("disabled", []))):
        raise RuleError(path, "expected  disabled: [rule-name, ...]")
    return doc


def _same_dir(a, b):
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def load_dirs(roots):
    """(rules, errors) from rules folders, in order: [(folder, origin)], e.g. the shipped rules
    then ~/.cadre/rules. A later folder's rule replaces an earlier one with the same name; a
    folder's _config.yml can switch rules off (disabled: [...]). Errors are skipped files."""
    errors, docs, disabled = [], [], []
    try:                                      # the shipped data always, a folder's own on top
        pipeline = load_pipeline(os.path.join(SHIPPED, PIPELINE_FILE))
    except RuleError as e:
        pipeline = {}
        errors.append(e)
    for root, origin in roots:
        try:
            own = os.path.join(root, PIPELINE_FILE)
            p = {} if _same_dir(root, SHIPPED) else load_pipeline(own)
            for k, v in p.items():
                pipeline[k] = (pipeline.get(k, []) + v) if k == "agent_dirs" else v
            cfg = load_config(root)
            disabled += [(n, os.path.join(root, CONFIG_FILE)) for n in cfg.get("disabled", [])]
        except RuleError as e:
            errors.append(e)
        for cat, path in rule_files(root):
            try:
                docs.append(read_file(path, cat, origin))
            except RuleError as e:
                errors.append(e)
    taxonomy.configure({k: v for k, v in pipeline.items() if k in ("agent_dirs", "secret_kinds")})

    # names: unique within an origin; a later origin replaces the whole file of an earlier one
    by_name, owner = {}, {}
    for file_docs in docs:
        origin = file_docs[0].origin
        names = [d.name for d in file_docs if d.name]
        clash = [n for n in names if n in owner and owner[n][1] == origin]
        if clash:
            errors.append(RuleError(file_docs[0].path, "name %r is already used by %s" % (clash[0], owner[clash[0]][0])))
            continue
        for n in names:
            if n in owner:                    # a user's rule replaces a shipped one
                old = owner[n][0]
                for m in [m for m, (p, _) in owner.items() if p == old]:
                    del owner[m]
                    by_name.pop(m, None)
        for d in file_docs:
            if d.name:
                owner[d.name] = (d.path, origin)
                by_name[d.name] = d
    live = [d for file_docs in docs for d in file_docs if d.name and by_name.get(d.name) is d]
    broken = set()
    for d in live:
        if "correlation" not in d.doc:
            try:
                compile_detection(d)
            except RuleError as e:
                errors.append(e)
                broken.add(d.path)
    for d in live:
        if "correlation" in d.doc and d.path not in broken:
            try:
                compile_correlation(d, by_name)
            except RuleError as e:
                errors.append(e)
                broken.add(d.path)
    corrs = [d for d in live if "correlation" in d.doc and d.fn is not None]
    # base rules of a correlation don't produce findings of their own, unless it says generate: true
    silent = {n for c in corrs if not c.generate for n in c.bases}
    loud = {n for c in corrs if c.generate for n in c.bases}
    rules = []
    for d in live:
        if d.path in broken or d.fn is None:
            continue
        if "correlation" not in d.doc and (d.base_only or d.name in silent) and d.name not in loud:
            continue
        try:
            rules.append(_rule(d))
        except RuleError as e:
            errors.append(e)
    known = {r.id for r in rules}
    for n, path in disabled:
        if n not in known:
            errors.append(RuleError(path, "disabled: no rule named %r" % n))
    off = {n for n, _ in disabled}
    return [r for r in rules if r.id not in off], errors


def load_dir(root, origin="shipped"):
    """(rules, errors) for one folder. A folder other than the shipped one is loaded on top of
    the shipped rules (so its correlations can count shipped base rules), and only its own
    rules and errors are returned."""
    if _same_dir(root, SHIPPED):
        return load_dirs([(root, origin)])
    rules, errors = load_dirs([(SHIPPED, "shipped"), (root, origin)])
    top = os.path.normcase(os.path.abspath(root)) + os.sep
    mine = lambda p: os.path.normcase(os.path.abspath(p)).startswith(top)
    return [r for r in rules if mine(r.source)], [e for e in errors if mine(e.source)]
