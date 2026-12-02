# cadre/detect: the detection engine

Rules that flag risky agent behaviour. **Watch-only**: a finding is shown, nothing is blocked
(blocking via "before" hooks is a later, opt-in phase; see `docs/PLAN.md`, Phase 3).
What happens with a finding (alerts, Pause / Resume / Kill by hand) is `cadre/respond`.

**The rules are [Sigma](https://github.com/SigmaHQ/sigma-specification) rules**, YAML files in
[`../detections/`](../detections/) (shipped) and `~/.cadre/rules/` (the user's own), written
against cADRe's own log sources (`product: cadre`, `category: agent_event | agent_process`).
How to write one: [docs/detection/WRITING_RULES.md](../../docs/detection/WRITING_RULES.md).

```bash
python3 -m cadre rules list --attack        # every rule: name, severity, kind, title, ATT&CK
python3 -m cadre rules validate             # check every rule file, shipped and the user's
python3 -m cadre rules test -v              # run every rule's own examples
python3 -m cadre rules hunt <name|file> --transcripts   # a rule over real data
python3 -m unittest tests.test_detect tests.test_rule_format
```

## Files

| File | What it is for |
|---|---|
| `__init__.py` | The public API (`check_*`, `review_*`, `RULES`, `LOAD_ERRORS`, `load_rules`, `user_dir`); importing it loads `../detections/`, then `~/.cadre/rules/` |
| `loader.py` | Reads Sigma: checks a rule file (attributes, log source, fields, modifiers, regexes, ATT&CK tags) and compiles detections and correlations to `engine.Rule`s; the user folder's overrides, `_config.yml` and `_pipeline.yml`; test examples |
| `taxonomy.py` | cADRe's Sigma taxonomy: the two log sources, their fields, and the pipeline that turns an event or agent record into a lazily computed view (`CommandLine` without heredocs, `OutsideProject`, `Secrets`, `CwdPlace`) |
| `yamlite.py` | The strict YAML subset rule files are written in, several documents per file. Stdlib only, refuses what it doesn't support with the line number |
| `engine.py` | `Rule`, the registry, `apply()`, `check_event` / `check_session` / `check_record` (a rule that raises is skipped) |
| `helpers.py` | Command and path of an event, heredoc stripping, path tests, excerpts |
| `review.py` | The glue the rest of cADRe calls: findings on events (feed, explorer) and on agent records (cards, office, tray) |

`detect/` imports nothing else from cADRe (a test checks this), and a compiled rule does no
I/O, so rules are pure functions of their input. Findings are worked out when events are read,
never stored, so a changed rule also applies to old events.

## How a rule file becomes findings

```
cadre/detections/<category>/<name>.yml ─► yamlite.load_all ─► loader.read_file ─► engine.RULES
~/.cadre/rules/<category>/<name>.yml        (documents)       (compile detection /  (Rule: name, kind,
  + _pipeline.yml (agent_dirs, secret_kinds) ─► taxonomy        correlation; tests)  severity, fn, ...)
  + _config.yml (disabled: [...])

hook ─► emit.py ─► events.jsonl ─► events.EventStore / events.history ─► review_event(ev)
          │  records command + path,                                     ev["findings"]
          │  redacts secrets ([redacted:kind])                           feed row mark, explorer "Flagged"
          ▼
collectors.snapshot ─► review_record(rec, that session's events) ─► rec["findings"], rec["flags"]
                                                                    card, office police droid,
                                                                    Risk flags total, tray, menu bar
```

A rule sees a `taxonomy.View` of the event or record, not the raw dict: Sigma field names,
computed on first use and shared by every rule that looks at the same item.

A record gets: its `agent_process` rules (only while it has a process), the findings of its
session's events (repeats merged, `×N`), and the correlations over that session. A running
agent keeps an event's finding for as long as it runs (until the user marks it as a false
positive or the agent ends); a session without a process keeps it for an hour, and
correlations look at the last hour.

## Kinds and severities

| Kind | Sigma | Looks at | Example |
|---|---|---|---|
| event | `logsource: {product: cadre, category: agent_event}` | one hook event | `rm -rf` |
| session | a `correlation` (`event_count`, `value_count`) over event rules | one session's recent events, oldest first | the same call failing 3 times in 10 minutes |
| record | `logsource: {product: cadre, category: agent_process}` | a live agent record | permissions bypassed |

Sigma `level` maps to cADRe's severity: `informational` / `low` → `info` (a risky setup, shown
on the agent only), `medium` → `warn`, `high` / `critical` → `high` (the tracker goes after it:
police droid, Risk flags tile, red mark in the feed; high sorts first).

## Changing the engine

* A new **field**: `taxonomy.py` (`EVENT_FIELDS` / `PROCESS_FIELDS`, and `COMPUTED` if it has
  to be worked out), a test in `tests/test_rule_format.py`, and a row in the guide's table.
* A new **modifier** or correlation type: `loader.py` (`MODIFIERS`, `_field_item`;
  `CORRELATION_TYPES`, `compile_correlation`). Only what Sigma defines, so rules stay portable.
* A new **YAML feature**: think twice. Every file must read the same in PyYAML (a test checks
  when PyYAML is installed); add it to `yamlite.py` with tests for it and for what it refuses.
* Keep regexes RE2-compatible (no lookarounds): pySigma rejects them, and a test runs pySigma
  over every shipped rule when it is installed.
* The rules can still be written in Python (`engine.event_rule` and friends, used by tests),
  but shipped rules are Sigma so they are reviewed, listed and hunted the same way.

A new secret kind goes in **both** `secret_kinds` in `../detections/_pipeline.yml` and
`cadre/hooks/emit.py` (emit.py runs with `python -I -S` and can't import this package); a test
checks the two tables match.
