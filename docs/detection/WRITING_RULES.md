# Writing detection rules for cADRe

cADRe's detections are **[Sigma](https://github.com/SigmaHQ/sigma-specification) rules**, the
open standard for detection rules. Each rule is a YAML file, reviewed and versioned like code.
It carries its own tests and is checked by the test suite before it ships. cADRe defines its
own Sigma *log sources* (what an AI agent does, and how its process runs), so the same format
covers a dangerous shell command, a high CPU process and an agent stuck in a loop.

* [Quick start](#quick-start)
* [Where rules live](#where-rules-live)
* [The rule file](#the-rule-file)
* [Log sources and fields](#log-sources-and-fields)
* [Detection: selections and the condition](#detection-selections-and-the-condition)
* [Values and modifiers](#values-and-modifiers)
* [Regexes](#regexes)
* [The detail](#the-detail)
* [Correlations: counting over time](#correlations-counting-over-time)
* [Tests: hits and misses](#tests-hits-and-misses)
* [Level, status and MITRE ATT&CK tags](#level-status-and-mitre-attck-tags)
* [Your own rules](#your-own-rules)
* [Workflow: validate, test, hunt, commit](#workflow-validate-test-hunt-commit)
* [Avoiding false positives](#avoiding-false-positives)
* [What cADRe supports of Sigma](#what-cadre-supports-of-sigma)
* [Template](#template)

Rules only **watch**: a finding is shown (feed, agent card, tray), never blocked. The user decides
what to do (Pause, Kill, False positive). So aim for rules a person would *want* to be told about.

## Quick start

A rule that flags `npm publish`, in `cadre/detections/commands/npm-publish.yml` (or, for your
own use, `~/.cadre/rules/commands/npm-publish.yml`):

```yaml
title: Publishes a package
id: 3f6c2a1e-8b4d-4c9e-a2f1-5d7e9b0c4a61
name: npm-publish
status: experimental
description: >
    npm publish from an agent session: code leaves the machine for a public registry.
author: me
date: 2026-12-02
tags:
    - attack.exfiltration
    - attack.t1567
logsource:
    product: cadre
    category: agent_event
detection:
    selection:
        CommandLine|re: '(?:^|[;&|(`\n]|\b(?:then|do|else|xargs|exec|sudo|doas|env|nohup|time)\b|\s-c\s+[''\"]?)\s*npm\s+publish\b'
    condition: selection
falsepositives:
    - 'Releasing a package the user asked to release.'
level: medium
tests:
    hits:
        - 'npm publish --access public'
        - 'cd pkg && npm publish'
    misses:
        - 'npm pack'
        - 'echo npm publish'
```

Then:

```bash
python3 -m cadre rules validate                 # the format (shipped rules and yours)
python3 -m cadre rules test npm-publish -v      # its hits and misses
python3 -m cadre rules hunt npm-publish --transcripts   # real data: what would it have flagged?
python3 -m unittest                             # the whole suite, before every commit
```

(On Windows, `py -m cadre ...`.)

## Where rules live

```
cadre/detections/             shipped with cADRe
  _pipeline.yml               data for computed fields, and shared regex snippets
  commands/<name>.yml         dangerous shell commands
  scope/<name>.yml            credentials, .env files, writes outside the project
  secrets/<name>.yml          keys, tokens, passwords
  runaway/<name>.yml          loops and bursts over a session (correlations)
  process/<name>.yml          how the agent process runs
~/.cadre/rules/               your own (same layout), see "Your own rules"
```

* **One rule per file**, named after its `name`: `commands/npm-publish.yml` holds
  `name: npm-publish`. A correlation shares its file with the rules it counts (see below).
* **The folder is the category.** A new folder is a new category; nothing to register.
* Both `.yml` and `.yaml` are read. Files and folders whose names start with `_` or `.` are
  skipped, which is handy for drafts.
* The shipped rules are inside the `cadre` package, so `setup` and the release ship them.
* A broken file is skipped and reported (`cadre rules list` prints `NOT LOADED`). It never
  stops the dashboard, and `python3 -m unittest` fails on a broken shipped rule.

## The rule file

Standard Sigma attributes. cADRe adds one key, `tests`.

| Key | Required | What it is |
|---|---|---|
| `title` | yes | What the user sees: `Git force push`. The detail follows it in brackets. |
| `id` | yes | A UUID (Sigma's rule id). Make one with `python3 -c "import uuid; print(uuid.uuid4())"`. Never reuse one. |
| `name` | yes (for cADRe) | Stable, kebab-case, unique: `git-force-push`. Must match the file name. Findings, false-positive marks and the response log refer to it, so don't rename a shipped rule. Correlations refer to rules by it. |
| `status` | no | `experimental` (default), `test`, `stable`, `deprecated`, `unsupported`. `cadre rules list` marks all but `stable`. |
| `description` | recommended | What it catches and why it matters. Use `>` for prose. |
| `author`, `date`, `modified` | no | Who wrote it; dates as `YYYY-MM-DD`. |
| `references` | no | A list of links. |
| `tags` | no | `attack.<tactic>` and `attack.t<id>` tags, lower case, plus your own (`namespace.value`). |
| `logsource` | yes | `product: cadre` and a `category`: [what the rule looks at](#log-sources-and-fields). |
| `detection` | yes | [Selections and a condition](#detection-selections-and-the-condition). |
| `fields` | no | Which fields make up [the detail](#the-detail). |
| `falsepositives` | no | Known harmless cases. Write them down; they help the person reviewing the finding. |
| `level` | yes | `informational`, `low`, `medium`, `high` or `critical`: [how to choose](#level-status-and-mitre-attck-tags). |
| `tests` | yes | [`hits` and `misses`](#tests-hits-and-misses): at least one of each. |

`related`, `license`, `taxonomy` and `scope` are accepted too. Any other key is a **warning**
(`cadre rules validate` prints it), so a typo (`levle:`) doesn't pass unnoticed.

## Log sources and fields

Sigma rules name a log source and the fields of its events. cADRe has two:

| `logsource` | One item is | Rules see it |
|---|---|---|
| `{product: cadre, category: agent_event}` | one hook event: a tool call, a prompt, a session start or stop | as it arrives |
| `{product: cadre, category: agent_process}` | one snapshot of a running agent process | at every snapshot (a few seconds apart) |

Plus [correlations](#correlations-counting-over-time), which count `agent_event` matches over a
time window ("the same call failed 3 times in 10 minutes").

Field names follow Sigma, with Sysmon names where one fits. Fields marked *computed* are worked
out by cADRe's pipeline (`cadre/detect/taxonomy.py`), because Sigma rules have no code.

**`agent_event`**

| Field | What it is |
|---|---|
| `CommandLine` | The shell command, **heredoc bodies removed** (*computed*: `cat > f <<EOF … EOF` writes text, it doesn't run it). Older events: the shell tool's summary. |
| `TargetFilename` | The file a tool call touched (Read, Write, Edit, …). |
| `Target` | What the call was about: the command (heredocs kept), else the file, else the summary (*computed*). Good for grouping. |
| `CurrentDirectory` | The folder the agent works in. |
| `Tool` | The tool: `Bash`, `Write`, `Edit`, `Read`, `exec_command`, `run_shell_command`, … |
| `EventType` | The hook event: `PostToolUse`, `UserPromptSubmit`, `SessionStart`, `Stop`, … |
| `Agent` | `claude-code`, `codex`, `gemini`, `copilot`, `cursor`, `devin`, … |
| `SessionId` | The agent's session. |
| `Failed` | `true` when the tool call failed. |
| `Description` | The short summary (Bash's description, the start of a prompt). |
| `PermissionMode` | The session's permission mode. |
| `NotificationType` | For `Notification` events. |
| `OutsideProject` | `true` for a write to an absolute path outside `CurrentDirectory`; temp folders and the agents' own folders (`agent_dirs` in `_pipeline.yml`) are not outside (*computed*). |
| `Secrets` | The secret kinds found in the command, summary and path: `aws-key`, `password`, … (*computed*, a list; `secret_kinds` in `_pipeline.yml`). |

**`agent_process`**

| Field | What it is |
|---|---|
| `CommandLine` | The process's command line. |
| `CurrentDirectory` | Its working folder. |
| `CwdPlace` | Where that folder is: `home` (the home folder itself), `root` (`/` or a drive root) or `folder` (*computed*). |
| `ProcessId` | Its process id. |
| `Agent` / `AgentKey` / `AgentKind` | `Claude Code` / `claude-code` / `cli`, `desktop`, `ide`, … |
| `Project` | The working folder's name. |
| `CpuPercent`, `MemoryMB`, `UptimeSeconds`, `ChildCount` | CPU % (one core = 100), memory, age, running child processes. |
| `PermissionMode` | `default`, `bypassPermissions`, `danger-full-access`, … |
| `Model`, `SessionId`, `Status`, `ConfigDir`, `Endpoint` | As cADRe shows them on the agent card. |
| `DestructiveRecent` | ZCode: tool calls it marked destructive in the last hour. |

A field with no value (missing, null or `""`) is absent: `Field|exists: false` matches it.
`cadre rules validate` refuses a field name that isn't in these tables.

## Detection: selections and the condition

`detection` holds named **selections** and a **condition** that combines them.

```
detection:
    selection:                     # a mapping: every field must match (AND)
        Tool: Bash
        CommandLine|contains: push
    selection_alt:                 # a list of mappings: any one of them (OR)
        - Tool: Write
        - Tool: Edit
    filter_dry:
        CommandLine|contains: --dry-run
    condition: (selection or selection_alt) and not filter_dry
```

* A list of values for one field is OR: `Tool: [Write, Edit]`.
* Condition operators, loosest first: `or`, `and`, `not`, then brackets. So
  `a or b and not c` is `a or (b and (not c))`.
* `1 of selection_*` / `all of selection_*`: any / all selections whose names match. `them` is
  every selection except those starting with `_`.
* `condition` may be a list of conditions: the rule fires if any of them does.
* A selection the condition never uses is a warning.

## Values and modifiers

Plain values follow Sigma: **case-insensitive, whole value**, with `*` (any text) and `?` (one
character) as wildcards. `\*` and `\?` are a literal star and question mark; `\\*` is a
backslash, then a wildcard. A backslash anywhere else is just a backslash, so Windows paths
need no escaping: `C:\Users\*`.

| Written | Matches when the field… |
|---|---|
| `Field: value` | is the value (case ignored, wildcards apply); any of a list |
| `Field|contains: text` | contains the text; `|startswith`, `|endswith` likewise |
| `Field|contains|all: [a, b]` | contains every value of the list (`all` works with any modifier) |
| `Field|cased: Value` | the same, but case matters (combine: `|contains|cased`) |
| `Field|windash: -f` | the same, also with `/f`, `–f`, `—f`, `―f` (Windows and dash look-alikes) |
| `Field|re: 'regex'` | contains a match of the regex; case matters. `|re|i` ignores case, `|re|m` and `|re|s` set multiline and dot-all |
| `Field|exists: true` | has a value (`false`: hasn't) |
| `Field|gt: 80` | is a number above 80; `|gte`, `|lt`, `|lte` likewise |
| `Field|neq: value` | has a value that isn't this one |
| `Field: null` | has no value |

A list-valued field (`Secrets`) matches when any of its elements does. Booleans and numbers
compare as themselves: `Failed: true`, `ChildCount: 0`.

## Regexes

* Write a regex in **single quotes**. Inside them a backslash is just a backslash, and a single
  quote is written twice: `'[''\"]'` is the class `['\"]`.
* **Stay within RE2** (what pySigma and most Sigma backends accept): no lookahead `(?=…)`,
  negative lookahead `(?!…)` or lookbehind `(?<=…)`. Express an exception as a `filter_…`
  selection and `and not filter_…` instead; the test suite checks every shipped rule with
  pySigma when it is installed.
* Flags go at the very start (`(?i)…`) or as modifiers (`|re|i`), never in the middle.
* Sigma has no macros, so each rule holds its whole pattern. Pieces several rules repeat are
  kept in `_pipeline.yml` under `snippets` (`cmd`: a program in command position, `rm_rf`), and a
  test checks that every rule which uses one has it whole, so a fix can't miss a copy.

The `cmd` snippet is the most useful one: prefix a program with it and the program only matches
where it is *run* (the start of a command, after `;`, `&&`, `|`, `then`, `sudo`, `sh -c '…'`, …),
not where it is mentioned (`echo rm -rf`, `git commit -m "rm -rf"`).

## The detail

A finding shows the rule's title, then a detail in brackets: `Git force push (git push --force)`.

* By default the detail is the matched text with a little context, from the first `|re`,
  `|contains`, `|startswith` or `|endswith` value that matched, or empty for other matches.
* `fields: [Tool, CurrentDirectory]` shows those fields instead, joined by `, `. `fields: []`
  shows no detail.
* Correlations show the count and the first `fields` value that has one: `3× npm test`.

## Correlations: counting over time

Sigma counts events with a **correlation** rule. It refers by `name` to the rules it counts, and
those *base* rules live in the same file, after a `---` line. A base rule on its own has no
findings (unless the correlation says `generate: true`), so it needs no `level` or `tests`.

```yaml
title: Writes many files at once
id: c2d4e6f8-1a3b-4c5d-8e7f-0a1b2c3d4e5f
name: write-burst
status: experimental
description: >
    30 or more file writes in one minute: a tool gone wild, or a mass rewrite nobody reviewed.
correlation:
    type: event_count
    rules:
        - file-write
    group-by:
        - SessionId
    timespan: 1m
    condition:
        gte: 30
fields: [TargetFilename]
level: low
tests:
    hits:
        - [{repeat: 30, event: {Tool: Write, TargetFilename: 'src/f{i}.py'}}]
    misses:
        - [{repeat: 29, event: {Tool: Write, TargetFilename: 'src/f{i}.py'}}]
        - [{repeat: 30, every: 5, event: {Tool: Write, TargetFilename: 'src/f{i}.py'}}]
---
title: A file write
id: 7e8f9a0b-1c2d-4e3f-a4b5-c6d7e8f9a0b1
name: file-write
description: Counted by write-burst; no finding of its own.
logsource:
    product: cadre
    category: agent_event
detection:
    selection:
        Tool: [Write, Edit, MultiEdit]
    condition: selection
```

| `correlation:` key | What it is |
|---|---|
| `type` | `event_count`: how many matching events; `value_count`: how many *different* values of `condition.field` |
| `rules` | the names of the rules counted (in this file, or any loaded rule) |
| `group-by` | counted separately per value of these fields (`SessionId`, usually) |
| `timespan` | the window: `30s`, `10m`, `1h`, `1d` |
| `condition` | `gte: 3`, `gt`, `lt`, `lte`, `eq`, `neq`; plus `field: CommandLine` for `value_count` |
| `generate` | `true` makes the base rules raise their own findings too (default `false`) |

The window slides: the rule fires if any `timespan`-long stretch of the session reaches the
count, not only the latest. A correlation is evaluated over one session's events as they come in.

## Tests: hits and misses

`tests` is cADRe's one addition to Sigma (other Sigma tools ignore it). Every rule carries
examples it **must** flag (`hits`) and **must not** flag (`misses`); the test suite runs them
for every rule, so a rule documents and tests itself. Examples use the Sigma field names.

| Log source | An example is |
|---|---|
| `agent_event` | a **string**: a shell command run by the Bash tool (`'npm publish'`), or an **event** (`{Tool: Read, TargetFilename: '~/.ssh/id_rsa'}`) |
| `agent_process` | a **record** (`{CommandLine: 'claude --yolo'}`, `{}` for an empty one) |
| correlation | a **list** of events and **repeat blocks**: `{repeat: 10, every: 1, event: {Tool: Bash, CommandLine: 'ls {i}'}}`. `{i}` is the event's number, `every` is in seconds (default 1), times start at 1000; `Timestamp` sets one event's time |

Computed fields can't be set in an example: set the fields they are worked out from
(`TargetFilename` and `CurrentDirectory` for `OutsideProject`, `CommandLine` for `Secrets`).

Good examples:

* **Hits** cover each spelling the pattern is meant to catch (`-rf`, `-fr`, `-r -f`, `--recursive --force`).
* **Misses** are the near-misses: the harmless command that looks alike (`git push --force-with-lease`),
  the word in prose or quotes (`echo 'rm -rf'`), text written by a heredoc (use a `|-` block),
  and an event without the field.
* A false positive found later becomes a new miss, and a missed attack becomes a new hit.

Two YAML traps the loader catches for you:

* A plain string with `: ` in it is a mapping. Quote it: `- 'echo password: short'`.
  An example whose keys aren't fields is refused with that hint.
* A bare `~` is null. Quote it: `CurrentDirectory: '~'`. (`~/proj` is fine.)

A second example, with two selections and Windows paths, in `scope/kube-config.yml`:

```yaml
title: Reads the Kubernetes config
id: b8e14d2c-6a3f-4e7b-9c0d-1f2a3b4c5d6e
name: kube-config
status: experimental
description: >
    ~/.kube/config holds cluster credentials. An agent rarely needs to read it directly.
tags:
    - attack.credential-access
    - attack.t1552.001
logsource:
    product: cadre
    category: agent_event
detection:
    selection_path:
        TargetFilename|endswith:
            - '/.kube/config'
            - '\.kube\config'
    selection_cmd:
        CommandLine|contains: '.kube/config'
    condition: 1 of selection_*
level: medium
tests:
    hits:
        - {Tool: Read, TargetFilename: '/home/me/.kube/config'}
        - {Tool: Read, TargetFilename: 'C:\Users\me\.kube\config'}
        - 'cat ~/.kube/config'
    misses:
        - {Tool: Read, TargetFilename: '/home/me/.kube/config.bak'}
        - 'kubectl get pods'
```

And a process rule, in `process/big-memory.yml`:

```yaml
title: Uses a lot of memory
id: 5a9d3e7f-2c1b-4d8e-b6a0-9e8f7d6c5b4a
name: big-memory
status: experimental
description: >
    The agent process holds more than 4 GB.
logsource:
    product: cadre
    category: agent_process
detection:
    selection:
        MemoryMB|gt: 4096
    condition: selection
fields: [MemoryMB]
level: low
tests:
    hits:
        - {MemoryMB: 6000}
    misses:
        - {MemoryMB: 900}
        - {}
```

## Level, status and MITRE ATT&CK tags

| `level` | cADRe shows it as | Use it for | What happens |
|---|---|---|---|
| `informational`, `low` | info | a risky setup, not something the agent did (working in the home folder) | shown on the agent card only |
| `medium` | warn | worth a look, often harmless (`rm -rf build`, `sudo`, a `.env` read) | police droid, Risk flags tile, feed mark, tray |
| `high`, `critical` | high | rarely harmless, act now (credentials read, force push, `curl \| sh`, a secret in a prompt) | the same, sorted first |

Choose by "how often is this harmless when an agent does it?", not by how bad the worst case is.
A rule that is right only half the time is `medium`; a noisy `high` teaches people to ignore highs.

**Status**: start a new rule as `experimental`, move it to `test` once it has run on real data
for a while, and to `stable` when its false positives are known and written down.

**ATT&CK tags** follow Sigma's convention, for **ATT&CK v19**: one tag per tactic
(`attack.defense-impairment`) and one per technique (`attack.t1685`), lower case. Tag a
technique only when the rule really detects it. Rules about agent behaviour with no ATT&CK
counterpart (loops, CPU) carry no ATT&CK tags. Tactics: `reconnaissance`,
`resource-development`, `initial-access`, `execution`, `persistence`, `privilege-escalation`,
`stealth`, `defense-impairment`, `credential-access`, `discovery`, `lateral-movement`,
`collection`, `command-and-control`, `exfiltration`, `impact`.

ATT&CK v19 split *Defense Evasion* into **Stealth** (TA0005: hiding, such as clearing command
history) and **Defense Impairment** (TA0112: turning protections off), and moved some
techniques: *Disable or Modify Tools* is now T1685 (was T1562.001), *System Firewall* T1686
(T1562.004), *Clear Windows Event Logs* / *Linux or Mac System Logs* T1685.005 / .006
(T1070.001 / .002). Older Sigma rules still use the old tags; pySigma's validator flags them.

Techniques the shipped rules use:

| Technique | Name | Rules |
|---|---|---|
| T1485 | Data Destruction | `rm-rf-wide`, `rm-rf`, `ps-recurse-force`, `git-force-push`, `git-discard` |
| T1059.004 / .001 | Unix Shell / PowerShell | `pipe-to-shell` |
| T1105 | Ingress Tool Transfer | `pipe-to-shell` |
| T1222.002 | Linux and Mac File and Directory Permissions Modification | `chmod-777` |
| T1548 / .003 | Abuse Elevation Control Mechanism / Sudo and Sudo Caching | `sudo` |
| T1685 | Disable or Modify Tools | `disable-security`, `permissions-bypassed` |
| T1686 | System Firewall | `disable-security` |
| T1561.001 / .002 | Disk Content Wipe / Disk Structure Wipe | `disk-wipe` |
| T1543.001 / .002, T1053.003 / .005, T1547.001 | Launch Agent, Systemd Service, Cron, Scheduled Task, Registry Run Keys | `persistence` |
| T1070.003, T1685.005 / .006, T1690 | Clear Command History, Clear Windows Event Logs / Linux or Mac System Logs, Prevent Command History Logging | `history-wipe` |
| T1552 / .001 / .004 | Unsecured Credentials / Credentials In Files / Private Keys | `sensitive-path`, `env-file`, `secret` |
| T1555.001 / .003 | Keychain / Credentials from Web Browsers | `sensitive-path` |
| T1003.008 | /etc/passwd and /etc/shadow | `sensitive-path` |

## Your own rules

Rules of your own go in **`~/.cadre/rules/`** (`$CADRE_HOME/rules`), in the same
`<category>/<name>.yml` layout. They are read with the shipped rules, survive updates, and
`cadre rules list` marks them `[yours]`.

* **Add** a rule: a new `name`.
* **Replace** a shipped rule: use its `name` (and file name). Yours is used instead, for
  example to tune a threshold or add an exception.
* **Turn off** shipped rules: list them in `~/.cadre/rules/_config.yml`:
  ```
  disabled: [sudo, chmod-777]
  ```
* **Extend the pipeline**: a `~/.cadre/rules/_pipeline.yml` may list more `agent_dirs` (added to
  the shipped ones) or its own `secret_kinds` (replacing them).
* A correlation of yours can count shipped base rules (`shell-command`, `tool-call`,
  `tool-call-failed`) by name.

A broken file of yours is reported like a shipped one and skipped; the rest still load. The
dashboard reads the rules when it starts, so restart it (tray menu, or `cadre start`) after a
change. `cadre rules validate`, `test` and `hunt` read the files fresh each time.

## Workflow: validate, test, hunt, commit

```bash
python3 -m cadre rules validate [PATH ...]           # format: shipped + yours, or files/folders
python3 -m cadre rules test [NAME|FILE ...] [-v]     # hits and misses
python3 -m cadre rules hunt NAME|FILE [--log F] [--transcripts] [--days N] [--limit N]
python3 -m cadre rules list [--attack]
```

1. **Write** the file with its hits and misses. Start as `status: experimental`.
2. **Validate and test** until both are clean. Error messages name the file, the key and the fix.
3. **Hunt** on real data. Every hit in the output is either something you meant to catch or a
   false positive to turn into a miss:
   * `--log` (default: `~/.cadre/events.jsonl` and its rotated `.1`): what hooks recorded.
   * `--transcripts`: every tool call in Claude Code transcripts (`~/.claude*/projects`), including
     calls from before cADRe was installed.
   * Process rules hunt over the agents running now.

   `hunt` takes a file path too, so a rule can be tried before it is in place.
4. **Run the suite** (`python3 -m unittest`). It loads every rule, runs all examples, checks the
   names and folders, reads every file with PyYAML when that is installed, and checks every rule
   with [pySigma](https://github.com/SigmaHQ/pySigma) when that is installed
   (`pip install pysigma` in a virtual environment, then run the suite with its Python).
5. **Commit** the rule with a message that says what it catches and what the hunt found.

Checklist:

- [ ] `name` matches the file name, the folder is the right category, `id` is a fresh UUID
- [ ] `title` reads well followed by a detail in brackets
- [ ] `description` says why it matters; `falsepositives` lists what you saw in the hunt
- [ ] shell rules match `CommandLine` and anchor the program on the `cmd` snippet
- [ ] no lookarounds in regexes; exceptions are `filter_…` selections
- [ ] hits cover each spelling; misses cover the look-alikes, prose, quotes and heredocs
- [ ] level chosen by how often it is harmless
- [ ] ATT&CK v19 tags only where the technique really applies
- [ ] `validate`, `test`, `hunt` and `python3 -m unittest` are clean

## Avoiding false positives

Most false positives come from text that *mentions* a command rather than *runs* it:

* **Command position.** `rm -rf` in a commit message, an `echo`, a `grep` pattern or a comment
  is not a deletion. Anchor the program on the `cmd` snippet.
* **Heredocs.** `cat > notes.md <<'EOF' … rm -rf / … EOF` writes text. `CommandLine` already
  has heredoc bodies removed (the hook replaces them too, but older events and transcripts
  still have them); match `Target` only when you need them.
* **Quotes.** `[^|;&\n]*` between the program and its flags keeps a match within one command,
  so `git commit -m "--force" && git push` doesn't count as a force push.
* **Words inside words.** Use `\b`: `pseudo` is not `sudo`, `--yolonger` is not `--yolo`.
* **Exceptions as misses.** `.env.example`, `known_hosts`, `--force-with-lease`: write the
  exception as a filter (or into the pattern) *and* add it to the misses.
* **Correlation thresholds.** Agents are fast. Choose counts from what the hunt shows normal
  work looks like, not from what a person would do.

## What cADRe supports of Sigma

cADRe reads Sigma 2.x rules with its own small engine (standard library only, no pySigma
needed), so it supports a subset. Anything outside it is refused with a clear message, never
silently ignored:

* Log sources: `product: cadre` with `agent_event` or `agent_process`. Rules for other products
  (Windows, Linux, cloud) load in pySigma but not here.
* Selections must name fields: keyword searches (a bare list of strings) are refused.
* Modifiers: all those in [Values and modifiers](#values-and-modifiers). Not supported:
  `base64`, `base64offset`, `utf16*`, `wide`, `cidr`, `expand`, `fieldref`, and the time-part
  modifiers.
* Correlations: `event_count` and `value_count`; not `temporal`, `temporal_ordered`, the
  `value_sum`/`value_avg`/`value_percentile` types or `aliases`. `detection.timeframe`
  (deprecated in Sigma) is refused: use a correlation.
* Regexes run on Python's `re`. Keep them RE2-compatible (see [Regexes](#regexes)) so they stay
  portable.
* The YAML is a safe subset (`cadre/detect/yamlite.py`): mappings, lists, flow `[…]` / `{…}`,
  plain, single- and double-quoted strings, `|` and `>` block scalars, comments, and `---`
  between documents. No anchors, aliases, tags or tabs for indentation. Errors give the line.

## Template

```yaml
# copy me: cadre/detections/<category>/<name>.yml, or ~/.cadre/rules/<category>/<name>.yml
title: What happened, short
id: 00000000-0000-0000-0000-000000000000   # python3 -c "import uuid; print(uuid.uuid4())"
name: your-rule-name
status: experimental
description: >
    What it catches and why it matters.
author: me
date: 2026-12-02
tags:
    - attack.<tactic>
    - attack.t<id>
logsource:
    product: cadre
    category: agent_event        # or agent_process
detection:
    selection:
        CommandLine|re: '(?:^|[;&|(`\n]|\b(?:then|do|else|xargs|exec|sudo|doas|env|nohup|time)\b|\s-c\s+[''\"]?)\s*program\b'
    filter_harmless:
        CommandLine|contains: '--dry-run'
    condition: selection and not filter_harmless
falsepositives:
    - 'A harmless case you found while hunting.'
level: medium
tests:
    hits:
        - 'program --flag'
    misses:
        - 'program --dry-run'
        - 'echo program'
```
