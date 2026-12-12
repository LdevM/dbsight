"""Project configuration: ``dbsight.toml`` or ``[tool.dbsight]`` in ``pyproject.toml``.

The file is looked up from the current directory upwards; ``--config PATH`` names one
and ``--no-config`` skips it. Options given on the command line always win.
"""

from __future__ import annotations

import difflib
import re
import sys
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

from .analysis import RULE_NAMES, SEVERITIES, Ignore, Thresholds
from .present import ALL, GROUP_BY

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover - exercised on Python 3.10 in CI
    import tomli as tomllib

CONFIG_FILE = "dbsight.toml"
PYPROJECT = "pyproject.toml"


class ConfigError(Exception):
    """The config file can't be read or holds something dbsight doesn't understand."""


@dataclass
class Config:
    path: Path | None = None
    schemas: list[str] | None = None
    exclude: list[str] = field(default_factory=list)
    views: bool | None = None
    stats: bool | None = None
    fail_on: str | None = None
    fail_on_stale: bool | None = None
    baseline: Path | None = None  # resolved against the config file's folder
    diff_with_stats: bool | None = None
    # [report]: layout defaults of text and Markdown reports (None = not set)
    group_by: str | None = None
    top: int | None = None
    explain: list[str] | None = None
    min_severity: str | None = None
    fold: bool | None = None
    # [context]: defaults of dbsight context
    context_depth: int | None = None
    context_full: bool | None = None
    context_max_tokens: int | None = None
    thresholds: Thresholds = field(default_factory=Thresholds)
    ignore: list[Ignore] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------- #
# Finding the file
# --------------------------------------------------------------------------- #


def _has_section(pyproject: Path) -> bool:
    try:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return False  # someone else's broken pyproject is not our config
    return isinstance(data.get("tool"), dict) and "dbsight" in data["tool"]


def find_config(start: Path | None = None) -> tuple[Path | None, list[str]]:
    """The nearest dbsight.toml, or pyproject.toml with a [tool.dbsight] section,
    from ``start`` (default: the current directory) up to the filesystem root."""
    here = (start or Path.cwd()).resolve()
    for d in (here, *here.parents):
        toml, pyproject = d / CONFIG_FILE, d / PYPROJECT
        in_pyproject = pyproject.is_file() and _has_section(pyproject)
        if toml.is_file():
            warnings = [f"{pyproject} also has a [tool.dbsight] section; using {toml}"] if in_pyproject else []
            return toml, warnings
        if in_pyproject:
            return pyproject, []
    return None, []


def resolve_config(path: str | None = None, disabled: bool = False) -> Config:
    """The config to use: ``path`` if given, else the nearest one, else defaults."""
    if disabled:
        return Config()
    if path:
        p = Path(path)
        if not p.is_file():
            raise ConfigError(f"{path}: no such file")
        return load_config(p)
    found, warnings = find_config()
    if not found:
        return Config()
    cfg = load_config(found)
    cfg.warnings[:0] = warnings
    return cfg


# --------------------------------------------------------------------------- #
# Reading and validating
# --------------------------------------------------------------------------- #

_TOP = {"schemas", "exclude", "views", "stats", "fail-on", "fail-on-stale", "baseline", "report", "diff", "context", "thresholds", "ignore"}
_REPORT = {"group-by", "top", "explain", "min-severity", "fold"}
_DIFF = {"with-stats"}
_CONTEXT = {"depth", "full", "max-tokens"}
_IGNORE = {"rule", "tables", "reason", "id", "ids"}
ID_PATTERN = re.compile(r"F-[0-9abcdefghjkmnpqrstvwxyz]{5,}")
_THRESHOLDS = {f.name.replace("_", "-"): f.name for f in fields(Thresholds)}
_THRESHOLD_MIN = {"min-stats-days": 0}


def load_config(path: Path) -> Config:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path}: invalid TOML: {exc}") from None
    except OSError as exc:
        raise ConfigError(f"{path}: {exc.strerror or exc}") from None
    if path.name == PYPROJECT:
        tool = data.get("tool")
        if not isinstance(tool, dict) or "dbsight" not in tool:
            raise ConfigError(f"{path}: no [tool.dbsight] section")
        data, prefix = tool["dbsight"], "tool.dbsight."
        if not isinstance(data, dict):
            raise ConfigError(f"{path}: [tool.dbsight] must be a table")
    else:
        prefix = ""
    return _parse(data, path, prefix)


def _parse(data: dict, path: Path, prefix: str) -> Config:
    def fail(where: str, msg: str) -> ConfigError:
        return ConfigError(f"{path}: {where}: {msg}")

    def unknown(keys: dict, allowed, section: str) -> None:
        for k in keys:
            if k not in allowed:
                hint = difflib.get_close_matches(k, sorted(allowed), n=1)
                tip = f" (did you mean {hint[0]}?)" if hint else f"; expected one of: {', '.join(sorted(allowed))}"
                raise fail(f"{section}{k}", f"unknown key{tip}")

    def typed(value: Any, kind: str, where: str) -> Any:
        ok = {
            "bool": isinstance(value, bool),
            "int": isinstance(value, int) and not isinstance(value, bool),
            "str": isinstance(value, str),
            "list": isinstance(value, list) and all(isinstance(v, str) for v in value),
        }[kind]
        if not ok:
            names = {"bool": "true or false", "int": "an integer", "str": "a string",
                     "list": "a list of strings"}
            raise fail(where, f"expected {names[kind]}, got {_show(value)}")
        return value

    unknown(data, _TOP, prefix)
    cfg = Config(path=path)
    if "schemas" in data:
        cfg.schemas = typed(data["schemas"], "list", f"{prefix}schemas") or None
    if "exclude" in data:
        cfg.exclude = typed(data["exclude"], "list", f"{prefix}exclude")
    if "views" in data:
        cfg.views = typed(data["views"], "bool", f"{prefix}views")
    if "stats" in data:
        cfg.stats = typed(data["stats"], "bool", f"{prefix}stats")
    if "fail-on" in data:
        cfg.fail_on = typed(data["fail-on"], "str", f"{prefix}fail-on")
        if cfg.fail_on not in SEVERITIES:
            raise fail(f"{prefix}fail-on", f"expected one of {', '.join(SEVERITIES)}, got {_show(cfg.fail_on)}")
    if "fail-on-stale" in data:
        cfg.fail_on_stale = typed(data["fail-on-stale"], "bool", f"{prefix}fail-on-stale")
    if "baseline" in data:
        value = typed(data["baseline"], "str", f"{prefix}baseline")
        if not value:
            raise fail(f"{prefix}baseline", "is empty; leave the key out for no baseline")
        cfg.baseline = path.parent / value

    report = data.get("report", {})
    if not isinstance(report, dict):
        raise fail(f"{prefix}report", "expected a [report] table")
    unknown(report, _REPORT, f"[{prefix}report] ")
    where = f"[{prefix}report] "
    if "group-by" in report:
        cfg.group_by = typed(report["group-by"], "str", where + "group-by")
        if cfg.group_by not in GROUP_BY:
            raise fail(where + "group-by", f"expected one of {', '.join(GROUP_BY)}, got {_show(cfg.group_by)}")
    if "top" in report:
        cfg.top = typed(report["top"], "int", where + "top")
        if cfg.top < 0:
            raise fail(where + "top", f"must be 0 or more, got {cfg.top}")
    if "explain" in report:
        cfg.explain = typed(report["explain"], "list", where + "explain")
        for rule in cfg.explain:
            if rule != ALL and rule not in RULE_NAMES:
                hint = difflib.get_close_matches(rule, RULE_NAMES, n=1)
                tip = f" (did you mean {hint[0]}?)" if hint else f'; use "all" or one of: {", ".join(RULE_NAMES)}'
                raise fail(where + "explain", f"no rule named {_show(rule)}{tip}")
    if "min-severity" in report:
        cfg.min_severity = typed(report["min-severity"], "str", where + "min-severity")
        if cfg.min_severity not in SEVERITIES:
            raise fail(where + "min-severity",
                       f"expected one of {', '.join(SEVERITIES)}, got {_show(cfg.min_severity)}")
    if "fold" in report:
        cfg.fold = typed(report["fold"], "bool", where + "fold")

    diff = data.get("diff", {})
    if not isinstance(diff, dict):
        raise fail(f"{prefix}diff", "expected a [diff] table")
    unknown(diff, _DIFF, f"[{prefix}diff] ")
    if "with-stats" in diff:
        cfg.diff_with_stats = typed(diff["with-stats"], "bool", f"[{prefix}diff] with-stats")

    context = data.get("context", {})
    if not isinstance(context, dict):
        raise fail(f"{prefix}context", "expected a [context] table")
    where = f"[{prefix}context] "
    unknown(context, _CONTEXT, where)
    if "depth" in context:
        cfg.context_depth = typed(context["depth"], "int", where + "depth")
        if cfg.context_depth < 0:
            raise fail(where + "depth", f"must be 0 or more, got {cfg.context_depth}")
    if "full" in context:
        cfg.context_full = typed(context["full"], "bool", where + "full")
    if "max-tokens" in context:
        cfg.context_max_tokens = typed(context["max-tokens"], "int", where + "max-tokens")
        if cfg.context_max_tokens < 0:
            raise fail(where + "max-tokens", f"must be 0 (no limit) or more, got {cfg.context_max_tokens}")

    thresholds = data.get("thresholds", {})
    if not isinstance(thresholds, dict):
        raise fail(f"{prefix}thresholds", "expected a [thresholds] table")
    unknown(thresholds, _THRESHOLDS, f"[{prefix}thresholds] ")
    values = {}
    for key, value in thresholds.items():
        where = f"[{prefix}thresholds] {key}"
        low = _THRESHOLD_MIN.get(key, 1)
        if typed(value, "int", where) < low:
            raise fail(where, f"must be {low} or more, got {value}")
        values[_THRESHOLDS[key]] = value
    cfg.thresholds = Thresholds(**values)

    ignores = data.get("ignore", [])
    if not isinstance(ignores, list) or not all(isinstance(i, dict) for i in ignores):
        raise fail(f"{prefix}ignore", 'expected [[ignore]] tables, e.g.\n'
                   '  [[ignore]]\n  rule = "no-primary-key"\n  tables = ["audit_log"]')
    source = path.name
    for n, entry in enumerate(ignores, 1):
        section = f"[[{prefix}ignore]] #{n} "
        unknown(entry, _IGNORE, section)
        if "id" in entry or "ids" in entry:
            cfg.ignore.append(_id_ignore(entry, section, source, fail, typed))
            continue
        if "rule" not in entry:
            raise fail(section.rstrip(), "missing key: rule (or id)")
        rule = typed(entry["rule"], "str", f"{section}rule")
        if rule != "*" and rule not in RULE_NAMES:
            hint = difflib.get_close_matches(rule, RULE_NAMES, n=1)
            tip = f" (did you mean {hint[0]}?)" if hint else f"; rules: {', '.join(RULE_NAMES)}"
            raise fail(f"{section}rule", f"no rule named {_show(rule)}{tip}")
        tables = None
        if "tables" in entry:
            tables = typed(entry["tables"], "list", f"{section}tables")
            if not tables:
                raise fail(f"{section}tables", "is empty; leave the key out to ignore the rule everywhere")
        if rule == "*" and tables is None:
            raise fail(section.rstrip(), 'rule = "*" needs tables (it would hide every finding)')
        reason = typed(entry["reason"], "str", f"{section}reason") if "reason" in entry else None
        cfg.ignore.append(Ignore(rule, tables, reason or None, source))
    return cfg


def _id_ignore(entry: dict, section: str, source: str, fail, typed) -> Ignore:
    """``id = "F-mpqt2"`` or ``ids = [...]``: exactly these findings, with a reason."""
    if "id" in entry and "ids" in entry:
        raise fail(section.rstrip(), "use id or ids, not both")
    for k in ("rule", "tables"):
        if k in entry:
            raise fail(f"{section}{k}", "can't go with id/ids: an id already names one finding "
                                        "(use a separate [[ignore]] to hide a rule)")
    if "id" in entry:
        ids = [typed(entry["id"], "str", f"{section}id")]
    else:
        ids = typed(entry["ids"], "list", f"{section}ids")
        if not ids:
            raise fail(f"{section}ids", "is empty")
    ids = ["F-" + i[2:].lower() if i[:2] in ("F-", "f-") else i for i in ids]
    for i in ids:
        if not ID_PATTERN.fullmatch(i):
            raise fail(f"{section}{'id' if 'id' in entry else 'ids'}",
                       f'{_show(i)} is not a finding id (they look like "F-mpqt2"; reports and '
                       "dbsight context print them)")
    reason = typed(entry["reason"], "str", f"{section}reason") if "reason" in entry else ""
    if not reason.strip():
        raise fail(section.rstrip(), "missing key: reason (say why this finding is fine as it is)")
    return Ignore(reason=reason, source=source, ids=ids)


def _show(value: Any) -> str:
    if isinstance(value, str):
        return f'"{value}"'
    if isinstance(value, bool):
        return "true" if value else "false"
    return repr(value)


# --------------------------------------------------------------------------- #
# dbsight init
# --------------------------------------------------------------------------- #

INIT_TEMPLATE = """\
# dbsight configuration: https://github.com/LdevM/dbsight#configuration-dbsighttoml
# Options given on the command line always win over this file.

# Database schemas to read (default: the connection's default schema).
# schemas = ["public"]

# Skip tables and views whose name matches a glob (adds to -x).
# exclude = ["django_*", "tmp_*"]

# Read views and materialized views (false = --no-views).
# views = true

# Collect row counts, usage counters and sizes on disk (false = --no-stats).
# stats = true

# dbsight report / diff exit with status 1 on a finding at this severity or worse.
# fail-on = "high"

# Findings accepted as known debt (write it with: dbsight baseline). Reports list them as
# "accepted" and fail-on only counts the others. The path is relative to this file.
# baseline = "dbsight-baseline.json"

# dbsight report also exits with status 1 when a baseline entry or an [[ignore]] id no
# longer matches any finding (fixed or changed), so the files get cleaned up.
# fail-on-stale = false

[report]
# Layout of text and Markdown reports (JSON always holds everything).
# group-by = "severity"        # or "rule", "table"
# top = 5                      # "start here" list size; 0 hides it
# explain = []                 # rules the text report explains, with SQL (["all"] = -v)
# min-severity = "info"        # hide less severe findings (still counted)
# fold = true                  # one block per rule when it fires 2+ times

[diff]
# Also compare findings that follow traffic (unused-index, unread-table, ...).
# with-stats = false

[context]
# dbsight context: Markdown for AI assistants.
# depth = 1                    # relationship hops around --focus tables
# full = false                 # defaults, column comments, ON DELETE, index names, view SQL
# max-tokens = 0               # shorten to about this many tokens (0 = no limit)

[thresholds]
# wide-table-columns = {wide_table_columns}           # wide-table: more columns than this
# hub-min-degree = {hub_min_degree}                # hub-table: at least this many relationships
# min-stats-days = {min_stats_days}                # unused-index / unread-table need this many days of counters
# small-table-rows = {small_table_rows}           # fk-without-index is low below this many rows
# isolated-cluster-min-tables = {isolated_cluster_min_tables}   # isolated-cluster: islands at least this big

# Hide findings. Reports still list what was ignored, so nothing is forgotten.
# Without "tables" the rule is ignored everywhere; rule = "*" means every rule.
# Tables are globs matched against the name or schema.name.
#
# [[ignore]]
# rule = "no-primary-key"
# tables = ["audit_log"]
# reason = "append-only log, no primary key by design"
#
# [[ignore]]
# rule = "orphan-table"
# tables = ["legacy_*"]
#
# One finding, by the id reports print (a reason is required):
# [[ignore]]
# id = "F-mpqt2"                # or ids = ["F-mpqt2", "F-7k2mq"]
# reason = "kept on purpose: used by the monthly export"
#
# Rules: {rules}
"""


def init_text() -> str:
    t = Thresholds()
    return INIT_TEMPLATE.format(rules=", ".join(RULE_NAMES), **{f.name: getattr(t, f.name) for f in fields(t)})
