"""Baseline file: findings the project accepted as known debt.

``dbsight baseline`` writes the current findings to ``dbsight-baseline.json``; reports
read with ``--baseline`` then show those as "accepted" and only count what is new.
An entry matches a finding by what it is about (rule, table, subject), not by its id
alone: ids can grow longer when two keys clash, keys don't change. The file holds no
statistics or dates, so it only changes when findings do.
"""

from __future__ import annotations

import difflib
import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover
    from .analysis import Finding

FORMAT = "dbsight-baseline"
VERSION = 1
DEFAULT_FILE = "dbsight-baseline.json"


class BaselineError(Exception):
    """The baseline file can't be read or isn't one dbsight understands."""


@dataclass
class BaselineEntry:
    rule: str
    severity: str
    table: str | None = None
    subject: str | None = None
    id: str | None = None  # for people reading the file; matching uses the key
    reason: str | None = None  # written by hand, kept when the file is updated

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.rule, self.table or "", self.subject or "")

    @property
    def label(self) -> str:
        return self.subject or self.table or self.rule

    @classmethod
    def from_finding(cls, f: Finding, reason: str | None = None) -> BaselineEntry:
        return cls(rule=f.rule, severity=f.severity, table=f.table, subject=f.subject, id=f.id, reason=reason)

    def to_dict(self) -> dict:
        out: dict[str, Any] = {"id": self.id, "rule": self.rule, "severity": self.severity, "table": self.table}
        if self.subject is not None:
            out["subject"] = self.subject
        if self.reason:
            out["reason"] = self.reason
        return out


def finding_key(f: Finding) -> tuple[str, str, str]:
    return (f.rule, f.table or "", f.subject or "")


@dataclass
class Baseline:
    entries: list[BaselineEntry] = field(default_factory=list)
    label: str = DEFAULT_FILE  # how reports name the file

    def match(self, findings: Iterable[Finding]) -> tuple[dict[int, BaselineEntry], list[BaselineEntry]]:
        """Pair findings with entries: ({index in findings: entry}, entries left over).
        Two findings with the same key (the same foreign key declared twice) need two entries."""
        pool: dict[tuple, list[BaselineEntry]] = {}
        for e in self.entries:
            pool.setdefault(e.key, []).append(e)
        matched: dict[int, BaselineEntry] = {}
        for n, f in enumerate(findings):
            left = pool.get(finding_key(f))
            if left:
                matched[n] = left.pop(0)
        used = {id(e) for e in matched.values()}
        return matched, [e for e in self.entries if id(e) not in used]

    def to_json(self) -> str:
        entries = sorted(self.entries, key=lambda e: (e.rule, e.table or "", e.subject or "", e.id or ""))
        data = {"format": FORMAT, "version": VERSION, "entries": [e.to_dict() for e in entries]}
        return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def load_baseline(path: Path, label: str | None = None) -> Baseline:
    from .analysis import RULE_NAMES, SEVERITIES

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise BaselineError(f"{label or path}: no such file (create it with: dbsight baseline)") from None
    except OSError as exc:
        raise BaselineError(f"{label or path}: {exc.strerror or exc}") from None
    except json.JSONDecodeError as exc:
        raise BaselineError(f"{label or path}: invalid JSON: {exc}") from None

    def fail(where: str, msg: str) -> BaselineError:
        return BaselineError(f"{label or path}: {where}: {msg}")

    if not isinstance(data, dict) or data.get("format") != FORMAT:
        raise fail("format", f'expected "{FORMAT}" (write the file with: dbsight baseline)')
    if data.get("version") != VERSION:
        raise fail("version", f"expected {VERSION}, got {data.get('version')!r} (a newer dbsight wrote it?)")
    raw = data.get("entries")
    if not isinstance(raw, list):
        raise fail("entries", "expected a list")
    entries = []
    for n, e in enumerate(raw, 1):
        where = f"entry #{n}"
        if not isinstance(e, dict):
            raise fail(where, "expected an object")
        unknown = set(e) - {"id", "rule", "severity", "table", "subject", "reason"}
        if unknown:
            raise fail(where, f"unknown key {sorted(unknown)[0]!r}")
        rule = e.get("rule")
        if rule not in RULE_NAMES:
            hint = difflib.get_close_matches(str(rule), RULE_NAMES, n=1)
            raise fail(f"{where} rule", f"no rule named {rule!r}" + (f" (did you mean {hint[0]}?)" if hint else ""))
        if e.get("severity") not in SEVERITIES:
            raise fail(f"{where} severity", f"expected one of {', '.join(SEVERITIES)}, got {e.get('severity')!r}")
        for k in ("table", "subject", "id", "reason"):
            if e.get(k) is not None and not isinstance(e[k], str):
                raise fail(f"{where} {k}", f"expected a string or null, got {e[k]!r}")
        entries.append(BaselineEntry(rule=rule, severity=e["severity"], table=e.get("table"),
                                     subject=e.get("subject"), id=e.get("id"), reason=e.get("reason") or None))
    return Baseline(entries, label or path.name)
