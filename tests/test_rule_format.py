"""The detection rule format: Sigma as cADRe reads it (loader.py), the taxonomy and pipeline
(taxonomy.py), the YAML subset (yamlite.py), your own rules folder, and the guide's examples.
The shipped rules themselves are tested in test_detect.py."""
import os
import re
import shutil
import tempfile
import textwrap
import unittest

from cadre.detect import engine, helpers, loader, taxonomy, yamlite
from cadre.detect.loader import RuleError

try:
    import yaml as pyyaml
except ImportError:            # optional: only the cross-check needs it
    pyyaml = None
try:
    from sigma.collection import SigmaCollection
    from sigma.validators.core import validators as sigma_validators
except ImportError:            # optional: pySigma, the reference Sigma library
    SigmaCollection = None

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UUID1 = "929a690e-bef0-4204-a928-ef5e620d6fcc"


def rule_text(name="t-rule", logsource="agent_event", detection=None, level="medium", tests=None, extra=""):
    detection = detection or "    selection:\n        CommandLine|contains: danger\n    condition: selection\n"
    tests = tests or "    hits: ['run danger']\n    misses: ['run safe']\n"
    return ("title: Test rule\nid: %s\nname: %s\nstatus: test\nlogsource:\n    product: cadre\n"
            "    category: %s\ndetection:\n%s%slevel: %s\ntests:\n%s"
            % (UUID1, name, logsource, detection, extra, level, tests))


class Folder:
    """A scratch rules folder: {relative path: text}."""

    def __init__(self, case, files):
        self.root = tempfile.mkdtemp(prefix="cadre-rules-")
        case.addCleanup(shutil.rmtree, self.root, True)
        for rel, text in files.items():
            p = os.path.join(self.root, *rel.split("/"))
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8") as f:
                f.write(textwrap.dedent(text) if text.startswith("\n") else text)

    def load(self):
        return loader.load_dir(self.root, "user")


def one(case, text, path="commands/t-rule.yml"):
    rules, errors = Folder(case, {path: text}).load()
    case.assertEqual([str(e) for e in errors], [])
    case.assertEqual(len(rules), 1)
    return rules[0]


def refused(case, text, words, path="commands/t-rule.yml"):
    rules, errors = Folder(case, {path: text}).load()
    case.assertEqual(rules, [], words)
    case.assertTrue(errors, words)
    case.assertIn(words, " | ".join(str(e) for e in errors))


def fires(rule, x):
    return bool(engine.apply(rule, x))


class Yaml(unittest.TestCase):
    def test_scalars_and_structures(self):
        doc = yamlite.load(textwrap.dedent("""\
            # a comment
            a: 1
            b: -2.5
            c: true
            d: ~
            e: 2026-11-10            # a date stays a string
            f: 'it''s \\d+ #not a comment'
            g: "tab\\tnew\\nline \\u00e9"
            h: [x, 'y, z', {k: v, n: 3}, []]
            i:
                - one
                - k: v
                  m: w
                - - nested
            j:
            - same indent list
            k: {}
            CommandLine|re|i: '\\bx'
            """))
        self.assertEqual(doc, {"a": 1, "b": -2.5, "c": True, "d": None, "e": "2026-11-10",
                               "f": "it's \\d+ #not a comment", "g": "tab\tnew\nline \u00e9",
                               "h": ["x", "y, z", {"k": "v", "n": 3}, []],
                               "i": ["one", {"k": "v", "m": "w"}, ["nested"]], "j": ["same indent list"], "k": {},
                               "CommandLine|re|i": "\\bx"})

    def test_block_scalars(self):
        doc = yamlite.load("lit: |\n  a\n    b # kept\n\n  c\nclip: |-\n  x\nfold: >\n  one\n  two\n\n  three\nnext: 1\n")
        self.assertEqual(doc, {"lit": "a\n  b # kept\n\nc\n", "clip": "x", "fold": "one two\nthree\n", "next": 1})

    def test_several_documents(self):
        docs = yamlite.load_all("a: 1\n---\nb: 2\n---  # comment\n\nc: [3]\n")
        self.assertEqual(docs, [{"a": 1}, {"b": 2}, {"c": [3]}])
        with self.assertRaises(yamlite.YAMLError) as cm:
            yamlite.load_all("a: 1\n---\nb: [2\n", "t.yml")
        self.assertEqual(cm.exception.line, 3)             # counted from the top of the file

    def test_refused_with_a_line_number(self):
        for text, line in [("a: &x 1", 1), ("a: 1\na: 2", 2), ("a: 'open", 1), ("a:\n\tb: 1", 2),
                           ("a: 1\n---\nb: 2", 2), ("a: plain\n  more", 2), ("a: *ref", 1), ("a: !tag x", 1),
                           ("a: [1, 2", 1), ('a: "bad \\q"', 1), ("a: 1\n  b: 2", 2)]:
            with self.assertRaises(yamlite.YAMLError, msg=text) as cm:
                yamlite.load(text, "t.yaml")
            self.assertEqual(cm.exception.line, line, text)

    @unittest.skipUnless(pyyaml, "PyYAML not installed")
    def test_every_shipped_file_reads_the_same_as_pyyaml(self):
        files = [p for _, p in loader.rule_files(loader.SHIPPED)] + [os.path.join(loader.SHIPPED, loader.PIPELINE_FILE)]
        self.assertGreater(len(files), 20)
        for p in files:
            with open(p, encoding="utf-8") as f:
                text = f.read()
            theirs = list(pyyaml.safe_load_all(text))
            for d in theirs:
                for k in ("date", "modified"):           # PyYAML makes dates date objects
                    if isinstance(d, dict) and k in d:
                        d[k] = str(d[k])
            self.assertEqual(yamlite.load_all(text, p), theirs, p)


@unittest.skipUnless(SigmaCollection, "pySigma not installed")
class ReferenceSigma(unittest.TestCase):
    """pySigma (SigmaHQ's own library) must read every shipped rule without an error or a
    validator issue: regexes RE2 accepts, ATT&CK tags that exist, and so on."""

    def test_pysigma_reads_every_rule(self):
        vals = [v() for v in sigma_validators.values()]
        for _, p in loader.rule_files(loader.SHIPPED):
            with open(p, encoding="utf-8") as f:
                col = SigmaCollection.from_yaml(f.read(), collect_errors=True)
            col.resolve_rule_references()
            for r in col.rules:
                self.assertEqual([str(e) for e in getattr(r, "errors", [])], [], p)
                issues = []
                for v in vals:
                    try:
                        issues += v.validate(r)
                    except Exception:            # a validator that doesn't apply to this rule type
                        pass
                self.assertEqual([type(i).__name__ for i in issues], [], p)


class Values(unittest.TestCase):
    def check(self, item, value, cases, logsource="agent_event"):
        """A one-selection rule `item: value`; each case is (cADRe event/record, should it fire).
        The cases are also the rule's own examples, so they go through the example loader too."""
        r = one(self, rule_text(logsource=logsource,
                                detection="    selection:\n        %s: %s\n    condition: selection\n" % (item, value),
                                tests=self._tests(cases, logsource)))
        for raw, want in cases:
            self.assertEqual(fires(r, raw), want, "%s: %s on %r" % (item, value, raw))

    def _tests(self, cases, logsource):
        names = {v: k for k, v in taxonomy.SETTABLE[taxonomy.EVENT if logsource == "agent_event" else taxonomy.PROCESS].items()}
        fmt = lambda raw: "{" + ", ".join("%s: %s" % (names[k], _q(v)) for k, v in raw.items()) + "}"
        hits = [fmt(raw) for raw, want in cases if want] or ["{}"]
        misses = [fmt(raw) for raw, want in cases if not want] or ["{}"]
        return "    hits: [%s]\n    misses: [%s]\n" % (", ".join(hits), ", ".join(misses))

    def test_plain_values_are_whole_and_case_insensitive(self):
        self.check("Tool", "bash", [({"tool": "Bash"}, True), ({"tool": "Bashful"}, False)])
        self.check("Tool|cased", "bash", [({"tool": "bash"}, True), ({"tool": "Bash"}, False)])
        self.check("Tool", "[Read, Edit]", [({"tool": "edit"}, True), ({"tool": "Write"}, False)])

    def test_wildcards_and_escapes(self):
        self.check("TargetFilename", "'*.pem'", [({"path": "/k/a.PEM"}, True), ({"path": "/k/a.pem.txt"}, False)])
        self.check("TargetFilename", "'a?c'", [({"path": "abc"}, True), ({"path": "ac"}, False)])
        self.check("TargetFilename", "'a\\*c'", [({"path": "a*c"}, True), ({"path": "abc"}, False)])
        # Sigma escapes: \* is a star; \\* is a backslash, then a wildcard; a lone \ is a backslash
        w = lambda v, s: re.fullmatch(loader.wildcard_regex(v), s) is not None
        self.assertTrue(w(r"C:\Users\*", "C:\\Users*"))
        self.assertFalse(w(r"C:\Users\*", "C:\\Users\\me"))
        self.assertTrue(w(r"C:\Users\\*", "C:\\Users\\me"))
        self.assertTrue(w(r"a\\\*", "a\\*"))
        self.assertTrue(w(r"C:\\Windows", "C:\\Windows"))

    def test_contains_startswith_endswith_all(self):
        self.check("CommandLine|contains", "push", [({"command": "git push"}, True), ({"command": "git pull"}, False)])
        self.check("CommandLine|startswith", "git", [({"command": "git x"}, True), ({"command": "x git"}, False)])
        self.check("CommandLine|endswith", ".sh", [({"command": "run a.sh"}, True), ({"command": "a.sh x"}, False)])
        self.check("CommandLine|contains|all", "[curl, '| sh']",
                   [({"command": "curl x | sh"}, True), ({"command": "curl x"}, False)])
        self.check("CommandLine|contains|windash", "' -force'",
                   [({"command": "x /force"}, True), ({"command": "x \u2013force"}, True), ({"command": "x force"}, False)])

    def test_regex(self):
        self.check("CommandLine|re", "'\\bsudo\\s'", [({"command": "sudo ls"}, True), ({"command": "SUDO ls"}, False),
                                                       ({"command": "pseudo x"}, False)])
        self.check("CommandLine|re|i", "'\\bsudo\\s'", [({"command": "SUDO ls"}, True)])

    def test_exists_numbers_null_and_lists(self):
        self.check("Failed|exists", "true", [({"tool": "x", "failed": True}, True), ({"tool": "x"}, False)])
        self.check("Description", "null", [({"tool": "x"}, True), ({"detail": "d"}, False)])
        self.check("CpuPercent|gt", "80", [({"cpu": 81.5}, True), ({"cpu": 80}, False), ({"cpu": True}, False)],
                   "agent_process")
        self.check("ChildCount|lte", "2", [({"child_count": 2}, True), ({"child_count": 3}, False)], "agent_process")
        self.check("Tool|neq", "Bash", [({"tool": "Read"}, True), ({"tool": "bash"}, False)])
        # a list-valued field (Secrets) matches when any element does
        r = one(self, rule_text(detection="    selection:\n        Secrets: aws-key\n    condition: selection\n",
                                tests="    hits: ['x AKIAABCDEFGHIJKLMNOP']\n    misses: ['x']\n"))
        self.assertTrue(fires(r, {"command": "AKIAABCDEFGHIJKLMNOP and --password=hunter2hunter2"}))


def _q(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    return "'" + str(v).replace("'", "''") + "'"


class Conditions(unittest.TestCase):
    def rule(self, condition):
        det = ("    sel_a:\n        CommandLine|contains: alpha\n    sel_b:\n        CommandLine|contains: beta\n"
               "    _helper:\n        CommandLine|contains: gamma\n    filter:\n        CommandLine|contains: zeta\n"
               "    condition: %s\n" % condition)
        rules, errors = Folder(self, {"commands/t-rule.yml": rule_text(detection=det)}).load()
        if errors:
            raise errors[0]
        return rules[0]

    def test_precedence_brackets_and_quantifiers(self):
        r = self.rule("sel_a or sel_b and not filter")              # or < and < not
        self.assertTrue(fires(r, {"command": "alpha zeta"}))
        self.assertFalse(fires(r, {"command": "beta zeta"}))
        r = self.rule("(sel_a or sel_b) and not filter")
        self.assertFalse(fires(r, {"command": "alpha zeta"}))
        r = self.rule("all of sel_* and not 1 of filter")
        self.assertTrue(fires(r, {"command": "alpha beta"}))
        self.assertFalse(fires(r, {"command": "alpha"}))
        r = self.rule("1 of them")                                  # them leaves out _helper
        self.assertFalse(fires(r, {"command": "gamma"}))
        self.assertTrue(fires(r, {"command": "zeta"}))

    def test_bad_conditions(self):
        for cond, words in [("sel_c", "no selection named 'sel_c'"), ("sel_*", "needs '1 of'"),
                            ("(sel_a", "missing )"), ("sel_a and", "ends too early"), ("sel_a sel_b", "unexpected"),
                            ("1 of nope*", "matches no selection")]:
            with self.assertRaises(RuleError, msg=cond) as cm:
                self.rule(cond)
            self.assertIn(words, str(cm.exception), cond)


class Checks(unittest.TestCase):
    def test_what_is_refused(self):
        good = rule_text()
        cases = [
            (good.replace("name: t-rule\n", ""), "name is required"),
            (good.replace(UUID1, "1234"), "id: a UUID"),
            (good.replace("level: medium", "level: severe"), "level: one of"),
            (good.replace("level: medium\n", ""), "level is required"),
            (good.replace("status: test", "status: draft"), "status: one of"),
            (good.replace("product: cadre", "product: linux"), "is not one of cADRe's"),
            (good.replace("CommandLine|contains", "Comandline|contains"), "has no field 'Comandline'"),
            (good.replace("|contains", "|base64"), "|base64 modifier is valid Sigma but not supported"),
            (good.replace("|contains", "|sponge"), "unknown modifier |sponge"),
            (good.replace("        CommandLine|contains: danger\n", "        - danger\n"), "keyword searches"),
            (good.replace("    condition: selection\n", "    condition: selection\n    timeframe: 5m\n"), "timeframe"),
            (good.replace("tests:\n    hits: ['run danger']\n    misses: ['run safe']\n", ""), "tests is required"),
            (good.replace("['run danger']", "[{Tool: Bash, OutsideProject: true}]"), "computed field can't be set"),
            (good.replace("['run danger']", "[{Tool: Bash, 'echo password': x}]"), "a ': ' in a plain string"),
            (good.replace("level: medium", "tags: [attack.defense_evasion]\nlevel: medium"), "not an ATT&CK tactic"),
            (good.replace("CommandLine|contains: danger", "CommandLine|re: 'a(?i)b'"), "must be at the very start"),
            (good.replace("CommandLine|contains: danger", "CommandLine|re: '('"), "bad regex"),
            (good.replace("CommandLine|contains: danger", "CommandLine|contains|all: danger"), "|all needs a list"),
        ]
        for text, words in cases:
            refused(self, text, words)
        refused(self, good, "the file name must be the rule's name", path="commands/other-name.yml")

    def test_warnings(self):
        r = one(self, rule_text(extra="colour: red\n").replace(
            "    condition: selection\n", "    unused:\n        Tool: x\n    condition: selection\n"))
        self.assertIn("colour is not a Sigma attribute cADRe knows; it is ignored", r.warnings)
        self.assertIn("selection 'unused' is not used in the condition", r.warnings)

    def test_level_and_metadata(self):
        r = one(self, rule_text(level="critical", extra="tags: [attack.impact, attack.t1485]\n"))
        self.assertEqual((r.id, r.kind, r.severity, r.level, r.attack, r.uuid, r.origin),
                         ("t-rule", "event", "high", "critical", ["T1485"], UUID1, "user"))
        for level, sev in [("informational", "info"), ("low", "info"), ("medium", "warn"), ("high", "high")]:
            self.assertEqual(one(self, rule_text(level=level)).severity, sev)

    def test_fields_choose_the_detail(self):
        r = one(self, rule_text())
        self.assertEqual(engine.apply(r, {"command": "please run danger now"}), ["please run danger now"])
        r = one(self, rule_text(extra="fields: [Tool, CurrentDirectory]\n"))
        self.assertEqual(engine.apply(r, {"tool": "Bash", "command": "danger", "cwd": "/w"}), ["Bash, /w"])
        r = one(self, rule_text(extra="fields: []\n"))
        self.assertEqual(engine.apply(r, {"command": "danger"}), [""])


CORRELATION = """\
title: Many dangers
id: 7a4f5c2e-2d10-4f4e-9c1e-0b7f5a7d9e11
name: many-dangers
correlation:
    type: %(type)s
    rules:
        - one-danger
    group-by:
        - SessionId
    timespan: 10m
    condition:
        gte: 3
%(field)s%(generate)sfields: [CommandLine]
level: medium
tests:
    hits:
        - [{repeat: 3, every: 60, event: {Tool: Bash, CommandLine: 'danger {i}'}}]
    misses:
        - [{repeat: 3, every: 400, event: {Tool: Bash, CommandLine: 'danger {i}'}}]
---
title: One danger
name: one-danger
logsource:
    product: cadre
    category: agent_event
detection:
    selection:
        CommandLine|contains: danger
    condition: selection
%(base)s"""


class Correlations(unittest.TestCase):
    def load(self, type="event_count", field="", generate="", base=""):
        text = CORRELATION % {"type": type, "field": field, "generate": generate, "base": base}
        rules, errors = Folder(self, {"runaway/many-dangers.yml": text}).load()
        if errors:
            raise errors[0]
        return {r.id: r for r in rules}

    def test_event_count_in_any_window(self):
        rules = self.load()
        self.assertEqual(list(rules), ["many-dangers"])           # the base rule has no findings of its own
        r = rules["many-dangers"]
        self.assertEqual(r.kind, "session")
        evs = [{"ts": t, "tool": "Bash", "command": "danger %d" % t, "session_id": "s"} for t in (0, 100, 200, 5000)]
        self.assertEqual(engine.apply(r, evs), ["3× danger 5000"])      # an earlier window counts too
        self.assertEqual(engine.apply(r, evs[:2]), [])

    def test_value_count(self):
        r = self.load(type="value_count", field="        field: CommandLine\n")["many-dangers"]
        same = [{"ts": t, "tool": "Bash", "command": "danger", "session_id": "s"} for t in range(5)]
        self.assertEqual(engine.apply(r, same), [])
        self.assertTrue(engine.apply(r, [dict(e, command="danger %d" % i) for i, e in enumerate(same)]))

    def test_generate_true_keeps_the_base_rule(self):
        base = "level: low\ntests:\n    hits: ['danger']\n    misses: ['safe']\n"
        self.assertEqual(list(self.load(base=base)), ["many-dangers"])      # default: the base stays silent
        text = CORRELATION % {"type": "event_count", "field": "", "generate": "", "base": base}
        text = text.replace("    condition:\n        gte: 3\n", "    condition:\n        gte: 3\n    generate: true\n")
        rules, errors = Folder(self, {"runaway/many-dangers.yml": text}).load()
        self.assertEqual(errors, [])
        self.assertEqual(sorted(r.id for r in rules), ["many-dangers", "one-danger"])

    def test_refused(self):
        with self.assertRaises(RuleError) as cm:
            self.load(type="temporal")
        self.assertIn("cADRe supports event_count, value_count", str(cm.exception))
        text = CORRELATION % {"type": "event_count", "field": "", "generate": "", "base": ""}
        rules, errors = Folder(self, {"runaway/many-dangers.yml": text.replace("- one-danger", "- nope")}).load()
        self.assertIn("no detection rule named 'nope'", str(errors[0]))


class UserRules(unittest.TestCase):
    def test_add_replace_and_disable(self):
        shipped = {r.id for r in loader.load_dir(loader.SHIPPED)[0]}
        self.assertIn("rm-rf", shipped)
        mine = rule_text(name="rm-rf", level="high").replace("Test rule", "My rm -rf")
        f = Folder(self, {"commands/rm-rf.yml": mine, "commands/t-rule.yml": rule_text(),
                          "_config.yml": "disabled: [sudo, nope]\n", "commands/broken.yml": "title: [\n"})
        rules, errors = loader.load_dirs([(loader.SHIPPED, "shipped"), (f.root, "user")])
        by = {r.id: r for r in rules}
        self.assertEqual((by["rm-rf"].title, by["rm-rf"].origin, by["rm-rf"].severity), ("My rm -rf", "user", "high"))
        self.assertEqual(by["t-rule"].origin, "user")
        self.assertNotIn("sudo", by)
        self.assertEqual(by["git-force-push"].origin, "shipped")
        msgs = " | ".join(str(e) for e in errors)
        self.assertIn("broken.yml", msgs)
        self.assertIn("disabled: no rule named 'nope'", msgs)
        self.assertEqual(len(errors), 2)

    def test_a_users_pipeline_adds_agent_folders(self):
        f = Folder(self, {"_pipeline.yml": "agent_dirs: [.mytool]\n", "scope/t-rule.yml": rule_text(
            detection="    selection:\n        OutsideProject: true\n    condition: selection\n",
            tests="    hits: [{Tool: Write, TargetFilename: /etc/x, CurrentDirectory: /w/p}]\n"
                  "    misses: [{Tool: Write, TargetFilename: '~/.mytool/a', CurrentDirectory: /w/p}]\n")})
        try:
            rules, errors = f.load()
            self.assertEqual(errors, [])
            self.assertIn(".mytool", taxonomy.DATA["agent_dirs"])
            self.assertIn(".claude", taxonomy.DATA["agent_dirs"])
        finally:
            loader.load_dir(loader.SHIPPED)                        # back to the shipped pipeline


class Snippets(unittest.TestCase):
    def test_copies_of_a_snippet_stay_whole(self):
        snips = loader.load_pipeline(os.path.join(loader.SHIPPED, loader.PIPELINE_FILE))["snippets"]
        for _, p in loader.rule_files(loader.SHIPPED):
            with open(p, encoding="utf-8") as f:
                regexes = [v for d in yamlite.load_all(f.read()) for v in _strings(d.get("detection", {}))]
            for name, snip in snips.items():
                for rx in regexes:
                    if snip[:len(snip) * 3 // 5] in rx:      # most of it: an edited copy, not a cousin
                        self.assertIn(snip, rx, "%s: an edited copy of snippet %s" % (p, name))


def _strings(x):
    if isinstance(x, dict):
        return [s for v in x.values() for s in _strings(v)]
    if isinstance(x, list):
        return [s for v in x for s in _strings(v)]
    return [x] if isinstance(x, str) else []


class Guide(unittest.TestCase):
    """The guide's examples are real rules: each ```yaml block with a name and tests must load
    and pass its own examples (in a scratch folder, on top of the shipped rules)."""

    def test_guide_examples_load(self):
        with open(os.path.join(ROOT, "docs", "detection", "WRITING_RULES.md"), encoding="utf-8") as f:
            text = f.read()
        blocks = [b for b in re.findall(r"```yaml\n(.*?)```", text, re.S)
                  if re.search(r"(?m)^name: ", b) and re.search(r"(?m)^tests:", b) and not b.startswith("# copy me")]
        self.assertGreaterEqual(len(blocks), 3)
        files = {}
        for b in blocks:
            name = re.search(r"(?m)^name: (\S+)", b).group(1)
            files["guide/%s.yml" % name] = b
        rules, errors = Folder(self, files).load()
        self.assertEqual([str(e) for e in errors], [])
        self.assertEqual(len(rules), len(blocks))
        for r in rules:
            for x in r.hits:
                self.assertTrue(fires(r, x), "%s should flag %r" % (r.id, x))
            for x in r.misses:
                self.assertFalse(fires(r, x), "%s should not flag %r" % (r.id, x))


if __name__ == "__main__":
    unittest.main()
