"""cADRe detection: Sigma rules that flag risky agent behaviour. Watch-only: nothing is blocked.

Layout (see README.md in this folder, and docs/detection/WRITING_RULES.md for writing rules):

    ../detections/   the shipped rules: Sigma, one per file, <category>/<name>.yml, + _pipeline.yml
    ~/.cadre/rules/  the user's own rules, same layout; a rule there replaces a shipped one with
                     the same name, and _config.yml there can switch rules off (disabled: [...])
    loader.py        reads, checks and compiles Sigma rules (the supported subset)
    taxonomy.py      cADRe's log sources and fields, and the pipeline that fills them
    yamlite.py       the YAML subset the files are written in (stdlib only)
    engine.py        Rule, the registry, check_event / check_session / check_record
    helpers.py       command/path of an event, path tests, excerpts
    review.py        what the rest of cADRe calls: findings for events and for agent records

The engine and rules are pure functions of their input (no I/O once loaded, no imports from
the rest of cADRe), so they can be tested alone and re-run over old events when a rule changes.
"""
import os

from . import engine, loader
from .engine import RULES, SEVERITIES, check_event, check_record, check_session, flag_text, rank
from .review import alerting, review_event, review_record

LOAD_ERRORS = []        # RuleError for each rule file that couldn't be loaded (skipped, never fatal)


def user_dir():
    """~/.cadre/rules (CADRE_HOME relocates ~/.cadre, as for the event log)."""
    home = os.environ.get("CADRE_HOME") or os.path.join(os.path.expanduser("~"), ".cadre")
    return os.path.join(home, "rules")


def load_rules(roots=None):
    """(Re)load the rules into the registry: the shipped ones, then the user's."""
    roots = roots or [(loader.SHIPPED, "shipped"), (user_dir(), "user")]
    rules, errors = loader.load_dirs(roots)
    RULES.clear()
    del LOAD_ERRORS[:]
    LOAD_ERRORS.extend(errors)
    for r in rules:
        engine.register(r)
    return rules, errors


load_rules()

__all__ = ["RULES", "SEVERITIES", "LOAD_ERRORS", "load_rules", "user_dir", "check_event", "check_session",
           "check_record", "flag_text", "rank", "review_event", "review_record", "alerting"]
