"""cADRe's Sigma taxonomy: the log sources rules are written against, their fields, and the
pipeline that turns a cADRe event or agent record into what a Sigma rule sees.

    logsource: {product: cadre, category: agent_event}     one hook event (a tool call, a prompt, ...)
    logsource: {product: cadre, category: agent_process}   one snapshot of a running agent

Field names follow Sigma (Sysmon names where one fits: CommandLine, TargetFilename,
CurrentDirectory, ProcessId); cADRe's own fields use the same CamelCase. Some fields are
computed by the pipeline because Sigma has no code in rules: `CommandLine` has heredoc bodies
removed, `OutsideProject`, `Secrets` and `CwdPlace` are worked out here, with their data in
cadre/detections/_pipeline.yml.

A view is computed lazily: a field is only worked out when a rule asks for it. Fields with no
value (None or "") are left out, so `|exists: true` means "has a value".
"""
import re

from .helpers import (HOME, command_of, is_absolute, is_temp, is_write, path_of, same_path, strip_heredocs,
                      target_of, under)

PRODUCT = "cadre"
EVENT, PROCESS = "agent_event", "agent_process"

# Sigma name -> (raw key, description). Raw keys are cADRe's own event / record fields.
EVENT_FIELDS = {
    "CommandLine": (None, "the shell command, heredoc bodies removed (older events: the shell tool's summary)"),
    "TargetFilename": ("path", "the file a tool call touched"),
    "Target": (None, "what the call was about: CommandLine (with heredocs), else TargetFilename, else Description"),
    "CurrentDirectory": ("cwd", "the folder the agent works in"),
    "Tool": ("tool", "the tool name: Bash, Write, Edit, Read, exec_command, run_shell_command, ..."),
    "EventType": ("event", "the hook event: PostToolUse, UserPromptSubmit, SessionStart, Stop, ..."),
    "Agent": ("agent", "claude-code, codex, gemini, copilot, cursor, devin, ..."),
    "SessionId": ("session_id", "the agent's session"),
    "Failed": ("failed", "true when the tool call failed"),
    "Description": ("detail", "the short summary (Bash's description, the start of a prompt)"),
    "PermissionMode": ("permission_mode", "the session's permission mode"),
    "NotificationType": ("notification_type", "for Notification events"),
    "OutsideProject": (None, "true for a write tool whose absolute path is outside CurrentDirectory "
                             "(temp folders and the agents' own folders, list agent_dirs, excepted)"),
    "Secrets": (None, "the secret kinds found: [redacted:<kind>] marks and raw secrets (list secret_kinds) "
                      "in the command, summary and path"),
}
PROCESS_FIELDS = {
    "CommandLine": ("args", "the process's command line"),
    "CurrentDirectory": ("cwd", "its working folder"),
    "CwdPlace": (None, "where that folder is: home (the home folder itself), root (/ or a drive root), or folder"),
    "ProcessId": ("pid", "its process id"),
    "Agent": ("agent", "the agent's name: Claude Code, Codex, ..."),
    "AgentKey": ("agent_key", "claude-code, codex, ..."),
    "AgentKind": ("kind", "cli, desktop, ide, ..."),
    "Project": ("project", "the working folder's name"),
    "CpuPercent": ("cpu", "CPU % (one core = 100)"),
    "MemoryMB": ("rss_mb", "resident memory in MB"),
    "UptimeSeconds": ("uptime_s", "seconds since it started"),
    "ChildCount": ("child_count", "processes it started that are still running"),
    "PermissionMode": ("permission_mode", "default, bypassPermissions, danger-full-access, ..."),
    "Model": ("model", "the model in use"),
    "SessionId": ("session_id", "its session"),
    "Status": ("status", "working, waiting, idle, ..."),
    "DestructiveRecent": ("destructive_recent", "ZCode: tool calls it marked destructive in the last hour"),
    "ConfigDir": ("config_dir", "its config folder"),
    "Endpoint": ("endpoint", "a custom API endpoint"),
}
FIELDS = {EVENT: EVENT_FIELDS, PROCESS: PROCESS_FIELDS}

# pipeline data (cadre/detections/_pipeline.yml), set by the loader
DATA = {"agent_dirs": [], "secret_kinds": []}
_secret_rx = []


def configure(data):
    """Set the pipeline's data: agent_dirs, secret_kinds (validated by the loader)."""
    DATA.update(data)
    del _secret_rx[:]
    _secret_rx.extend((r["kind"], re.compile(r["regex"])) for r in DATA.get("secret_kinds") or [])


def _outside_project(ev):
    p, cwd = path_of(ev), ev.get("cwd")
    if not (cwd and is_write(ev) and is_absolute(p)) or under(p, cwd) or is_temp(p):
        return None
    if any(under(p, HOME + "/" + d) for d in DATA.get("agent_dirs") or ()):
        return None
    return True


_MARKER = re.compile(r"\[redacted:([\w-]+)\]")


def _secrets(ev):
    kinds = []
    for f in ("command", "detail", "path"):
        s = ev.get(f)
        if not isinstance(s, str) or not s:
            continue
        kinds += _MARKER.findall(s)
        kinds += [k for k, rx in _secret_rx if rx.search(s)]
    return sorted(set(kinds)) or None


def _cwd_place(rec):
    cwd = rec.get("cwd")
    if not cwd:
        return None
    if same_path(cwd, HOME):
        return "home"
    if cwd == "/" or re.fullmatch(r"[A-Za-z]:[\\/]?", cwd):
        return "root"
    return "folder"


COMPUTED = {
    EVENT: {"CommandLine": lambda e: strip_heredocs(command_of(e)), "Target": target_of,
            "OutsideProject": _outside_project, "Secrets": _secrets},
    PROCESS: {"CwdPlace": _cwd_place},
}


class View(dict):
    """What a Sigma rule sees of one event or record. Computed fields are worked out on first use."""

    def __init__(self, raw, source):
        super().__init__()
        self.raw, self.source = raw, source
        self.ts = raw.get("ts") or 0 if isinstance(raw, dict) else 0
        self._done = set()

    def get(self, name, default=None):
        if name not in self._done:
            self._done.add(name)
            fn = COMPUTED[self.source].get(name)
            key = FIELDS[self.source].get(name, (None,))[0]
            v = fn(self.raw) if fn else (self.raw.get(key) if key else None)
            if v is not None and v != "":
                self[name] = v
        return dict.get(self, name, default)


def view_event(ev):
    return ev if isinstance(ev, View) else View(ev if isinstance(ev, dict) else {}, EVENT)


def view_record(rec):
    return rec if isinstance(rec, View) else View(rec if isinstance(rec, dict) else {}, PROCESS)


# test examples are written with Sigma names; these are the names that can be set directly
SETTABLE = {src: {n: k for n, (k, _) in f.items() if k} for src, f in FIELDS.items()}
SETTABLE[EVENT]["CommandLine"] = "command"
SETTABLE[EVENT]["Timestamp"] = "ts"


def raw_from_example(x, source):
    """A test example in Sigma names (CommandLine, TargetFilename, ...) as a cADRe event/record.
    Raises KeyError with the name that can't be set (computed fields, typos)."""
    out = {}
    for name, v in x.items():
        if name not in SETTABLE[source]:
            raise KeyError(name)
        out[SETTABLE[source][name]] = v
    return out
