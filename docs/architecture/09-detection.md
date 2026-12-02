# 09 · Detection

`cadre/detect/` flags risky agent behaviour. It is **watch-only**: findings are shown, nothing
is blocked. The rules are **[Sigma](https://github.com/SigmaHQ/sigma-specification) rules**
(detection as code), one per file: shipped in `cadre/detections/<category>/<name>.yml`, the
user's own in `~/.cadre/rules/` (added, replacing a shipped rule of the same name, or turning
shipped ones off). cADRe defines its own Sigma log sources, so process and session rules are
Sigma too. How to write one: [`docs/detection/WRITING_RULES.md`](../detection/WRITING_RULES.md).
`python3 -m cadre rules list` lists them; `rules validate`, `test` and `hunt` check, test and
try one on real data.

## Layout

| File | Job |
|---|---|
| `detections/<category>/<name>.yml` | The rules: Sigma metadata (title, UUID id, name, level, status, ATT&CK tags, false positives), a log source, a detection (or a correlation plus its base rules), cADRe's `tests` (`hits` / `misses`) |
| `detections/_pipeline.yml` | Data for computed fields (`agent_dirs`, `secret_kinds`) and regex `snippets` several rules repeat |
| `~/.cadre/rules/` | The user's rules, same layout; `_config.yml` (`disabled: [...]`) and an optional `_pipeline.yml` |
| `detect/__init__.py` | Public API; importing it loads the shipped rules, then the user's (`LOAD_ERRORS` holds the files that failed) |
| `detect/yamlite.py` | The strict YAML subset rules are written in, several documents per file (stdlib only; PyYAML isn't a dependency) |
| `detect/taxonomy.py` | The log sources `agent_event` / `agent_process`, their Sigma fields, and the view a rule sees (computed fields) |
| `detect/loader.py` | Checks a rule against Sigma and cADRe's subset and compiles it: selections, modifiers, conditions, correlations, details, test examples; user overrides |
| `detect/engine.py` | `Rule`, the registry, `apply()`, `check_*()` (a rule that raises is skipped) |
| `detect/helpers.py` | Command and path of an event, `strip_heredocs()`, path tests, excerpts |
| `detect/review.py` | The only entry points the rest of cADRe uses: `review_event()`, `review_record()`, `alerting()` |
| `rulescli.py` | `cadre rules list / validate / test / hunt` |

The engine imports nothing from the rest of cADRe (a test enforces it).

## From a file to a rule

```mermaid
flowchart LR
    Y["detections/&lt;category&gt;/&lt;name&gt;.yml<br/>~/.cadre/rules/..."] --> P["yamlite.load_all()<br/>strict YAML subset"]
    L["_pipeline.yml<br/>agent_dirs, secret_kinds"] --> T["taxonomy.configure()"]
    P --> C["loader.read_file()<br/>check attributes, fields, modifiers,<br/>regexes, ATT&amp;CK tags"]
    K["_config.yml<br/>disabled"] --> C
    C -->|ok| R["engine.RULES[name]<br/>Rule(fn, hits, misses, tags, origin)"]
    C -->|RuleError| E["LOAD_ERRORS<br/>(skipped, reported by<br/>cadre rules list / validate)"]
```

A selection compiles to `fn(view) -> (matched, excerpt)`; the condition combines selections
(`and`, `or`, `not`, `1 of` / `all of`); `fields` or the excerpt become the finding's detail.
A correlation runs its base rules over a session's events, groups the matches by `group-by`,
and fires when any `timespan`-long window reaches its count (`event_count`, or the number of
different values for `value_count`). Base rules have no findings of their own. A rule sees a
`taxonomy.View`: Sigma field names, computed on first use. Nothing is read from disk after
loading.

## Data flow

```mermaid
flowchart TD
    A["agent fires a hook"] --> B["emit.py: event + command + path,<br/>secrets → [redacted:kind]"]
    B --> C["~/.cadre/events.jsonl"]
    C --> D["events.EventStore.sync()<br/>events.history() (explorer)"]
    D --> E["review_event(ev)<br/>→ ev.findings"]
    E --> F["feed: red mark, hover lists rules<br/>explorer: kind = flagged"]
    D --> G["collectors.snapshot()"]
    G --> H["review_record(rec, session events)<br/>→ rec.findings, rec.flags"]
    H --> I["agent card, office tags,<br/>tray, menu bar"]
    H --> J["tracker.flagged (warn/high)<br/>→ police droid, Risk flags tile"]
```

Findings are computed when events are read, never stored: changing a rule changes what old
events show. ZCode's events (from its DB) are reviewed the same way in the snapshot.

## Kinds and severities

* **event** rules (`category: agent_event`) see one event (`CommandLine`, `TargetFilename`,
  `Tool`, `Failed`, `OutsideProject`, `Secrets`, ...); **session** rules (correlations) a
  session's events of the last hour, oldest first; **record** rules (`category: agent_process`)
  a live agent record (`CommandLine`, `CpuPercent`, `ChildCount`, `CwdPlace`, `PermissionMode`, ...).
* Sigma `level` to severity: `informational` / `low` are **info**: a risky setup (home or root
  folder), shown on the agent only. `medium` is **warn**, `high` / `critical` are **high**: the
  tracker's business (police droid, Risk flags tile, feed mark). High sorts first on cards.

## Limits (as of 2026-12-02)

* Only what hooks and ZCode's DB report: agents without hooks get process rules only.
* Hook events before 2026-11-10 have no `command`/`path` field; for Claude Code their
  `detail` is Bash's description, so shell rules can't see them.
* Heredoc bodies aren't stored (emit.py replaces each with `… heredoc, N lines …`, listing
  any `[redacted:<kind>]` marks found in it), so a script fed to `python - <<EOF` is not
  seen; `CommandLine` has heredoc bodies removed anyway. Before 2026-11-29 commands were cut at 300 characters;
  now a command over 4,000 loses its middle, keeping the start and the last 1,000.
* No blocking. What is done with a finding (alerts, Pause / Resume / Kill by hand) is
  `cadre/respond`, see [10 · Response](10-response.md); automatic responses come later.
* Rules are loaded once, when `cadre.detect` is imported: a changed rule file needs a restart
  of the dashboard (and, for shipped rules, `setup` to reach the installed copy; the user's
  rules in `~/.cadre/rules` need only the restart).
* cADRe runs a subset of Sigma (its own log sources; no keyword searches, encoding modifiers
  or temporal correlations), refused with a message rather than ignored. Regexes run on
  Python's `re` but are kept RE2-compatible, so pySigma accepts every shipped rule.
