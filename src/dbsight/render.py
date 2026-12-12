"""Output formats: interactive HTML, Markdown, Mermaid, Graphviz DOT, JSON and
a plain-text terminal report."""

from __future__ import annotations

import json
import re
import textwrap
from collections import defaultdict
from dataclasses import asdict, replace
from datetime import datetime, timezone
from importlib import resources
from typing import TYPE_CHECKING

from . import REPO_URL, __version__
from .analysis import (
    RULE_DOCS,
    SEVERITIES,
    AcceptedFinding,
    Finding,
    IgnoredFinding,
    Report,
    StaleEntry,
    rule_docs,
)
from .diff import VIEW_OBJECTS, _ws, definition_diff
from .present import (
    ALL,
    SCHEMA_GROUP,
    Block,
    ReportOptions,
    all_fixed,
    counts,
    group,
    sql_script,
    top_actions,
    visible,
)

if TYPE_CHECKING:
    from .diff import Change, SchemaDiff

VENDOR_FILES = ["cytoscape.min.js", "layout-base.js", "cose-base.js", "cytoscape-fcose.js"]


def _static(name: str) -> str:
    return resources.files("dbsight").joinpath("static", name).read_text(encoding="utf-8")


# --------------------------------------------------------------------------- #
# HTML
# --------------------------------------------------------------------------- #


def html_payload(report: Report) -> dict:
    orphans = set(report.orphans)
    tables = []
    for t in report.schema.tables:
        d = asdict(t)
        d["id"] = t.id
        d["kind"] = "table"
        d["degree"] = report.degree.get(t.id, 0)
        d["orphan"] = t.id in orphans
        tables.append(d)
    views = []
    for v in report.schema.views:
        d = asdict(v)
        d["id"] = v.id
        d["kind"] = v.kind
        views.append(d)
    return {
        "meta": {
            "database": report.schema.database,
            "dialect": report.schema.dialect,
            "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
            "version": __version__,
            "repo": REPO_URL,
            "notes": report.schema.notes,
            "config": report.config,
            "baseline": report.baseline,
        },
        "summary": report.summary(),
        "tables": tables,
        "views": views,
        "edges": [asdict(e) for e in report.edges],
        "findings": [asdict(f) for f in report.findings],
        "ignored": [i.to_dict() for i in report.ignored],
        "accepted": [a.to_dict() for a in report.accepted],
        "stale": [e.to_dict() for e in report.stale if e.checked],
        "rules": rule_docs(report.all_findings),
    }


def to_html(report: Report) -> str:
    """A single self-contained HTML file (works offline, no server needed)."""
    data = json.dumps(html_payload(report), ensure_ascii=False)
    # Never let data close the <script> tag it lives in.
    data = data.replace("</", "<\\/").replace("<!--", "<\\!--")
    vendor = "\n".join(_static(f"vendor/{f}") for f in VENDOR_FILES)
    vendor = vendor.replace("</script", "<\\/script")
    title = f"dbsight · {report.schema.database or 'schema'}"
    html = _static("template.html")
    # Placeholders are replaced in a single pass so injected content is never re-scanned.
    subs = {"__TITLE__": _html_escape(title), "__VENDOR__": vendor, "__DATA__": data}
    return re.sub("__TITLE__|__VENDOR__|__DATA__", lambda m: subs[m.group(0)], html)


def _html_escape(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# --------------------------------------------------------------------------- #
# Diagram formats
# --------------------------------------------------------------------------- #


def _mermaid_id(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]", "_", name)


def _mermaid_type(t: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]", "_", t.split("(")[0].strip()) or "unknown"


def to_mermaid(report: Report, include_inferred: bool = True, columns: bool = True) -> str:
    """Mermaid ``erDiagram``; renders natively in GitHub Markdown. ER diagrams have no
    notion of views: they are entities whose links are dotted and labeled "view reads"."""
    lines = ["erDiagram"]
    for v in report.schema.views:
        vid = _mermaid_id(v.id)
        lines.append(f"    %% {v.kind}")
        if not columns:
            lines.append(f"    {vid}")
            continue
        lines.append(f"    {vid} {{")
        lines += [f"        {_mermaid_type(c.type)} {_mermaid_id(c.name)}" for c in v.columns]
        lines.append("    }")
    for t in report.schema.tables:
        tid = _mermaid_id(t.id)
        if not columns:
            lines.append(f"    {tid}")
            continue
        fk_cols = {c for fk in t.foreign_keys for c in fk.columns}
        lines.append(f"    {tid} {{")
        for c in t.columns:
            keys = ",".join(k for k, on in (("PK", c.primary_key), ("FK", c.name in fk_cols)) if on)
            lines.append(f"        {_mermaid_type(c.type)} {_mermaid_id(c.name)}{(' ' + keys) if keys else ''}")
        lines.append("    }")
    for e in report.edges:
        if e.kind == "inferred" and not include_inferred:
            continue
        if e.kind == "view":
            label = "materialized view reads" if report.schema.view(e.source).materialized else "view reads"
            lines.append(f'    {_mermaid_id(e.target)} ||..o{{ {_mermaid_id(e.source)} : "{label}"')
            continue
        src_t = report.schema.table(e.source)
        nullable = any(src_t.column(c) and src_t.column(c).nullable for c in e.columns) if src_t else True
        left = "|o" if nullable else "||"
        link = ".." if e.kind == "inferred" else "--"
        label = ", ".join(e.columns) + (" (inferred)" if e.kind == "inferred" else "")
        lines.append(f'    {_mermaid_id(e.target)} {left}{link}o{{ {_mermaid_id(e.source)} : "{label}"')
    return "\n".join(lines) + "\n"


def to_dot(report: Report, include_inferred: bool = True) -> str:
    """Graphviz DOT. Render with: ``dot -Tsvg schema.dot -o schema.svg``."""
    def q(s: str) -> str:
        return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'

    lines = [
        "digraph dbsight {",
        '  graph [rankdir=LR, bgcolor="#0d1117", fontname="Helvetica", overlap=false, splines=true];',
        '  node [shape=box, style="rounded,filled", fillcolor="#2f81f7", color="#79b8ff", '
        'fontcolor="white", fontname="Helvetica"];',
        '  edge [color="#6e7b8b", fontcolor="#8b98a8", fontsize=9, fontname="Helvetica"];',
    ]
    for t in report.schema.tables:
        attrs = ""
        if report.degree.get(t.id, 0) == 0:
            attrs = ' [fillcolor="#f85149", color="#ffa198"]'
        lines.append(f"  {q(t.id)}{attrs};")
    for v in report.schema.views:
        style = "filled,bold" if v.materialized else "filled"
        lines.append(f'  {q(v.id)} [shape=hexagon, style="{style}", fillcolor="#8957e5", color="#d2a8ff"];')
    for e in report.edges:
        if e.kind == "view":
            lines.append(f'  {q(e.source)} -> {q(e.target)} [style=dotted, color="#a371f7"];')
            continue
        if e.kind == "inferred":
            if not include_inferred:
                continue
            style = ', style=dashed, color="#d29922"'
        else:
            style = ""
        lines.append(f"  {q(e.source)} -> {q(e.target)} [label={q(', '.join(e.columns))}{style}];")
    lines.append("}")
    return "\n".join(lines) + "\n"


def to_json(report: Report) -> str:
    return json.dumps(report.to_dict(), indent=2, ensure_ascii=False) + "\n"


# --------------------------------------------------------------------------- #
# Reports
# --------------------------------------------------------------------------- #

_ICON = {"high": "🔴", "medium": "🟠", "low": "🟡", "info": "🔵"}


def to_markdown(report: Report, opts: ReportOptions | None = None) -> str:
    opts = opts or ReportOptions()
    s = report.summary()
    out = [
        f"# dbsight report: {report.schema.database or 'schema'}",
        "",
        "| Tables | Relations | Inferred | Orphans | Clusters | 🔴 High | 🟠 Medium | 🟡 Low | 🔵 Info |",
        "|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        f"| {s['tables']} | {s['relations']} | {s['inferred_relations']} | {s['orphans']} | {s['clusters']} "
        f"| {s['findings']['high']} | {s['findings']['medium']} | {s['findings']['low']} | {s['findings']['info']} |",
        "",
    ]
    if "views" in s:
        # after the blank line: a text line right below a Markdown table becomes one of its rows
        out += [f"Views: {_views_count(s).removeprefix(' · ')} "
                f"({s['view_dependencies']} dependencies on tables and views).", ""]
    shown, hidden = visible(report.findings, opts.min_severity)
    if hidden:
        out += [f"> Hidden: {counts(hidden)} below min-severity {opts.min_severity}.", ""]
    top = top_actions(report, shown, opts.top)
    if top:
        out += ["## 👉 Start here", "", f"_{_TOP_NOTE[0].upper()}{_TOP_NOTE[1:]}._", ""]
        out += [f"{n}. {_ICON[f.severity]} {f.title} · `{f.rule}`{_md_id(f)}" for n, f in enumerate(top, 1)]
        out.append("")
    said: set[str] = set()
    for g in group(shown, opts):
        if opts.group_by == "severity":
            out += [f"## {_ICON[g.key]} {g.key.capitalize()} ({len(g.findings)})", ""]
            for b in g.blocks:
                out += _md_block(b, "###", icon=False, said=said)
        elif opts.group_by == "rule":
            doc = RULE_DOCS.get(g.key)
            out += [f"## {doc.summary if doc else g.key} · `{g.key}` ({len(g.findings)})", ""]
            for b in g.blocks:
                out += _md_block(b, "###", icon=True, heading=False, said=said)
        else:
            out += [f"## `{g.key}` ({len(g.findings)})" if g.key != SCHEMA_GROUP
                    else f"## {g.key[1:-1].capitalize()} ({len(g.findings)})", ""]
            for f in g.findings:
                out.append(f"- {_ICON[f.severity]} {f.title} · `{f.rule}`{_md_id(f)}" + (f": {f.facts}" if f.facts else ""))
            out.append("")
            script = sql_script(g.findings)
            if script:
                out += ["```sql", script, "```", ""]
    if opts.group_by == "table" and shown:
        out += ["## About the rules", ""]
        out += [f"- **{RULE_DOCS[r].summary}** (`{r}`): {RULE_DOCS[r].why}"
                for r in dict.fromkeys(f.rule for f in shown) if r in RULE_DOCS]
        out.append("")
    if not report.findings:
        out += ["No new findings. ✨" if report.accepted else "No issues found. ✨", ""]
    elif not shown:
        out += [f"No findings at or above {opts.min_severity}.", ""]
    out += _md_accepted(report.accepted, report.baseline)
    out += _md_ignored(report.ignored, report.config)
    out += _md_stale(report.stale)
    return "\n".join(out).rstrip("\n") + "\n"


_TOP_NOTE = "suggested: worst first, then the biggest tables; fixes that drop something are left out"


def _md_id(f: Finding) -> str:
    return (f" · {f.id}" if f.id else "") + (f" · ⬆️ was {f.baseline_severity} in the baseline"
                                              if f.baseline_severity else "")


def _md_items(fs: list[Finding], icon: bool) -> list[str]:
    return [f"- {_ICON[f.severity] + ' ' if icon else ''}`{f.label}`" + (f" ({f.id})" if f.id else "")
            + (f": {f.facts}" if f.facts else "") for f in fs]


def _md_block(b: Block, level: str, icon: bool, heading: bool = True, said: set[str] | None = None) -> list[str]:
    """One finding, or several of one rule folded: explanation once, list, one SQL script.
    ``said``: rules whose generic text the document already gave."""
    said = set() if said is None else said
    if not b.folded:
        f = b.findings[0]
        text = f.facts if f.rule in said and f.facts else f.detail
        out = [f"{level} {_ICON[f.severity] + ' ' if icon else ''}{f.title}", "", f"`{f.rule}`{_md_id(f)} · {text}", ""]
        if f.suggestion:
            out += ["```sql", f.suggestion, "```", ""]
        return out
    summary = RULE_DOCS[b.rule].summary if b.rule in RULE_DOCS else b.rule
    out = [f"{level} {summary} ({len(b.findings)}) · `{b.rule}`", ""] if heading else []
    if b.rule in RULE_DOCS and b.rule not in said:
        out += [RULE_DOCS[b.rule].why, ""]
    said.add(b.rule)
    annotate = all_fixed(b.findings) and len({f.severity for f in b.findings}) == 1
    if not annotate:
        out += _md_items(b.findings, icon) + [""]
    script = sql_script(b.findings, annotate)
    if script:
        out += ["```sql", script, "```", ""]
    return out


# --------------------------------------------------------------------------- #
# Ignored findings: always shown, so a hidden problem isn't a forgotten one
# --------------------------------------------------------------------------- #


def _ignored_counts(ignored: list[IgnoredFinding]) -> str:
    """Like "2 no-primary-key, 1 inferred-relation"."""
    counts: dict[str, int] = {}
    for i in ignored:
        counts[i.finding.rule] = counts.get(i.finding.rule, 0) + 1
    return ", ".join(f"{n} {rule}" for rule, n in sorted(counts.items(), key=lambda x: (-x[1], x[0])))


def _ignored_by(ignored: list[IgnoredFinding], config: str | None) -> str:
    sources = []
    if any(i.source != "cli" for i in ignored):
        sources.append(config or "config")
    if any(i.source == "cli" for i in ignored):
        sources.append("--ignore")
    return " and ".join(sources)


def _ignored_note(i: IgnoredFinding, config: str | None) -> str:
    by = "--ignore" if i.source == "cli" else (config or i.source)
    return f"{i.reason} ({by})" if i.reason else by


def _md_ignored(ignored: list[IgnoredFinding], config: str | None, title: str = "Ignored") -> list[str]:
    if not ignored:
        return []
    out = [f"<details><summary>🙈 {title} ({len(ignored)}): {_ignored_counts(ignored)}, "
           f"by {_html_escape(_ignored_by(ignored, config))}</summary>", ""]
    out += [f"- {_ICON[i.finding.severity]} {i.finding.title} · `{i.finding.rule}`{_md_id(i.finding)} · "
            f"{_ignored_note(i, config)}" for i in ignored]
    return out + ["", "</details>", ""]


def _text_ignored(ignored: list[IgnoredFinding], config: str | None, st, verbose: bool,
                  indent: str = "  ", what: str = "findings") -> list[str]:
    if not ignored:
        return []
    noun = what if len(ignored) != 1 else what.removesuffix("s")
    lines = [indent + st(f"Ignored: {len(ignored)} {noun} hidden by {_ignored_by(ignored, config)} "
                         f"({_ignored_counts(ignored)})", "35")]
    if verbose:
        for i in ignored:
            title = re.sub(r"`([^`]+)`", lambda m: st(m.group(1), "1"), i.finding.title)
            lines.append(f"{indent}  {st('-', '35')} {title}  {st(i.finding.rule, '2')}{_text_id(i.finding, st)}  "
                         + st(_ignored_note(i, config), "2"))
    return lines + [""]


def _counts_of(fs: list[Finding]) -> str:
    counts: dict[str, int] = {}
    for f in fs:
        counts[f.rule] = counts.get(f.rule, 0) + 1
    return ", ".join(f"{n} {rule}" for rule, n in sorted(counts.items(), key=lambda x: (-x[1], x[0])))


def _md_accepted(accepted: list[AcceptedFinding], baseline: str | None, title: str = "Accepted") -> list[str]:
    if not accepted:
        return []
    fs = [a.finding for a in accepted]
    out = [f"<details><summary>📌 {title} ({len(accepted)}): known debt in {_html_escape(baseline or 'the baseline')}, "
           f"{_counts_of(fs)}</summary>", ""]
    out += [f"- {_ICON[a.finding.severity]} {a.finding.title} · `{a.finding.rule}`{_md_id(a.finding)}"
            + (f" · {a.reason}" if a.reason else "") for a in accepted]
    return out + ["", "</details>", ""]


def _text_accepted(accepted: list[AcceptedFinding], baseline: str | None, st, verbose: bool,
                   indent: str = "  ", what: str = "findings") -> list[str]:
    if not accepted:
        return []
    noun = what if len(accepted) != 1 else what.removesuffix("s")
    lines = [indent + st(f"Accepted: {len(accepted)} {noun} as known debt in {baseline or 'the baseline'} "
                         f"({_counts_of([a.finding for a in accepted])})", "34")]
    if verbose:
        for a in accepted:
            lines.append(f"{indent}  {st('-', '34')} {_tick(a.finding.title, st)}  {st(a.finding.rule, '2')}"
                         f"{_text_id(a.finding, st)}" + (f"  {st(a.reason, '2')}" if a.reason else ""))
    return lines + [""]


_STALE_TIP = {"baseline": "dbsight baseline --prune", "ignore": "remove the id from [[ignore]]"}


def _stale_line(e: StaleEntry, code=lambda x: x) -> str:
    where = "baseline" if e.kind == "baseline" else "[[ignore]] id"
    out = f"{where} {code(e.id or e.what)}" + (f" ({e.what})" if e.id and e.what else "")
    return out + (f" ({e.reason})" if e.reason and e.kind == "ignore" else "")


def _text_stale(stale: list[StaleEntry], st, indent: str = "  ") -> list[str]:
    checked = [e for e in stale if e.checked]
    unsure = [e for e in stale if not e.checked]
    lines = []
    if checked:
        lines.append(indent + st(f"Stale: {len(checked)} {'entry matches' if len(checked) == 1 else 'entries match'} "
                                 "no finding any more (fixed, or the table or columns changed)", "33"))
        lines += [f"{indent}  {st('-', '33')} {_stale_line(e)}" for e in checked]
        tips = " / ".join(dict.fromkeys(_STALE_TIP[e.kind] for e in checked))
        lines.append(indent + "  " + st(f"clean up: {tips}", "2"))
    if unsure:
        whys = "; ".join(sorted({e.why for e in unsure}))
        lines.append(indent + st(f"Not checked: {len(unsure)} baseline/ignore "
                                 f"{'entry' if len(unsure) == 1 else 'entries'} ({whys})", "2"))
    return lines + ([""] if lines else [])


def _md_stale(stale: list[StaleEntry]) -> list[str]:
    checked = [e for e in stale if e.checked]
    unsure = [e for e in stale if not e.checked]
    out = []
    if checked:
        tips = " / ".join(f"<code>{_html_escape(t)}</code>" for t in dict.fromkeys(_STALE_TIP[e.kind] for e in checked))
        out += [f"<details><summary>🧹 Stale ({len(checked)}): no finding matches them any more, "
                f"clean up with {tips}</summary>", ""]
        out += [f"- {_stale_line(e, lambda x: f'`{x}`')}" for e in checked]
        out += ["", "</details>", ""]
    if unsure:
        whys = "; ".join(sorted({e.why for e in unsure}))
        out += [f"> Not checked: {len(unsure)} baseline/ignore {'entry' if len(unsure) == 1 else 'entries'} ({whys}).", ""]
    return out


def _views_count(s: dict) -> str:
    """" · 3 views · 1 materialized view", or nothing when the schema has no views."""
    if "views" not in s:
        return ""
    parts = [f"{s['views']} {'view' if s['views'] == 1 else 'views'}"]
    if s["materialized_views"]:
        parts.append(f"{s['materialized_views']} materialized "
                     f"{'view' if s['materialized_views'] == 1 else 'views'}")
    return " · " + " · ".join(parts)


class _Style:
    def __init__(self, color: bool):
        self.color = color

    def __call__(self, text: str, code: str) -> str:
        return f"\033[{code}m{text}\033[0m" if self.color else text


_SEV_COLOR = {"high": "31;1", "medium": "33;1", "low": "33", "info": "36"}


def to_text(report: Report, color: bool = False, verbose: bool = False,
            opts: ReportOptions | None = None) -> str:
    opts = opts or ReportOptions()
    if verbose:
        opts = replace(opts, explain=(ALL,))
    st = _Style(color)
    s = report.summary()
    lines = [
        st(f"dbsight · {report.schema.database or 'schema'} ({report.schema.dialect})", "1"),
        "",
        f"  {s['tables']} tables · {s['columns']} columns · {s['relations']} relations"
        f" · {s['inferred_relations']} inferred · {s['clusters']} clusters" + _views_count(s),
        "  " + st(f"{s['orphans']} orphan tables", "31" if s["orphans"] else "32")
        + (": " + ", ".join(report.orphans[:12]) + (" …" if len(report.orphans) > 12 else "") if s["orphans"] else ""),
        "",
    ]
    if not report.findings:
        lines += [st("  No new findings. ✨" if report.accepted else "  No issues found. ✨", "32"), ""]
        lines += _text_footer(report, st, verbose)
        return "\n".join(lines).rstrip("\n") + "\n"

    tally = "  ".join(st(f"{s['findings'][sev]} {sev}", _SEV_COLOR[sev]) for sev in SEVERITIES)
    lines += [f"  Findings: {tally}"]
    shown, hidden = visible(report.findings, opts.min_severity)
    if hidden:
        lines.append("  " + st(f"Hidden: {counts(hidden)} below min-severity {opts.min_severity}", "35"))
    lines.append("")
    top = top_actions(report, shown, opts.top)
    if top:
        lines.append("  " + st("Start here", "1") + st(f" ({_TOP_NOTE})", "2"))
        for n, f in enumerate(top, 1):
            lines.append(f"  {n:>2}. {_tag(f, st)} {_tick(f.title, st)}  {st(f.rule, '2')}{_text_id(f, st)}")
        lines.append("")
    if not shown:
        lines += [f"  No findings at or above {opts.min_severity}.", ""]
    lines += _text_groups(shown, opts, st, "  ")
    lines += _text_footer(report, st, verbose)
    return "\n".join(lines).rstrip("\n") + "\n"


def _text_footer(report: Report, st, verbose: bool) -> list[str]:
    return (_text_accepted(report.accepted, report.baseline, st, verbose)
            + _text_ignored(report.ignored, report.config, st, verbose) + _text_stale(report.stale, st))


_WIDTH = 100


def _tick(t: str, st) -> str:
    return re.sub(r"`([^`]+)`", lambda m: st(m.group(1), "1"), t)


def _tag(f: Finding | str, st) -> str:
    sev = f if isinstance(f, str) else f.severity
    return st(f"{sev.upper():<6}", _SEV_COLOR[sev])


def _pack(labels: list[str], indent: str) -> list[str]:
    """Labels side by side, wrapped: a rule firing 40 times takes a few lines, not 40."""
    return textwrap.wrap(", ".join(labels), width=_WIDTH, initial_indent=indent, subsequent_indent=indent,
                         break_long_words=False, break_on_hyphens=False)


def _text_id(f: Finding, st) -> str:
    return ("  " + st(f.id, "2") if f.id else "") + (
        "  " + st(f"(was {f.baseline_severity} in the baseline)", "33") if f.baseline_severity else "")


def _text_item(f: Finding, st) -> str:
    return (st(f.label, "1") + (st(f" ({f.id})", "2") if f.id else "")
            + (st(": " + f.facts.replace("`", ""), "2") if f.facts else ""))


def _text_sql(sql: str | None, st, indent: str) -> list[str]:
    return [indent + st(line, "32") for line in (sql or "").splitlines()]


def _text_block(b: Block, opts: ReportOptions, st, pad: str, said: set[str]) -> list[str]:
    """``said``: rules whose generic text was already printed, so it's printed once."""
    explain = opts.explains(b.rule)
    sub = pad + " " * 7
    if not b.folded:
        f = b.findings[0]
        lines = [f"{pad}{_tag(f, st)} {_tick(f.title, st)}  {st(f.rule, '2')}{_text_id(f, st)}"]
        if explain:
            text = f.facts if f.rule in said and f.facts else f.detail
            lines.append(sub + st(_tick(text, st), "2"))
            lines += _text_sql(f.suggestion, st, sub) + [""]
        return lines
    doc = RULE_DOCS.get(b.rule) if b.rule not in said else None
    said.add(b.rule)
    summary = RULE_DOCS[b.rule].summary if b.rule in RULE_DOCS else b.rule
    title = st(summary, "1")
    sevs = list(dict.fromkeys(f.severity for f in b.findings))
    annotate = explain and len(sevs) == 1 and all_fixed(b.findings)
    if len(sevs) == 1:
        lines = [f"{pad}{_tag(sevs[0], st)} {title} ({len(b.findings)})  {st(b.rule, '2')}"]
        if explain:
            lines += [sub + st(doc.why, "2")] if doc else []
            if not annotate:
                lines += [f"{sub}- {_text_item(f, st)}" for f in b.findings]
        else:
            lines += _pack([f.label for f in b.findings], sub)
    else:  # --group-by rule: one block for every severity the rule fired at
        lines = [f"{pad}{title} ({len(b.findings)}: {counts(b.findings)})  {st(b.rule, '2')}"]
        if explain and doc:
            lines.append(pad + "  " + st(doc.why, "2"))
        for sev in sevs:
            fs = [f for f in b.findings if f.severity == sev]
            if explain:
                lines += [f"{pad}  {_tag(sev, st)} {_text_item(f, st)}" for f in fs]
            else:
                packed = _pack([f.label for f in fs], pad + " " * 9)
                lines += [f"{pad}  {_tag(sev, st)} {packed[0].lstrip()}", *packed[1:]]
        sub = pad + "  "
    if explain:
        lines += _text_sql(sql_script(b.findings, annotate), st, sub) + [""]
    return lines


def _text_groups(findings: list[Finding], opts: ReportOptions, st, pad: str) -> list[str]:
    lines: list[str] = []
    groups = group(findings, opts)
    if opts.group_by != "table":
        said: set[str] = set()
        for g in groups:
            for b in g.blocks:
                lines += _text_block(b, opts, st, pad, said)
        if lines and lines[-1]:
            lines.append("")
        return lines
    for g in groups:
        lines.append(pad + st(g.key, "1") + f" ({len(g.findings)})")
        for f in g.findings:
            lines.append(f"{pad}  {_tag(f, st)} {_tick(f.title, st)}  {st(f.rule, '2')}{_text_id(f, st)}")
            if opts.explains(f.rule):
                sub = pad + " " * 9
                lines += [sub + st(f.facts.replace("`", ""), "2")] if f.facts else []
                lines += _text_sql(f.suggestion, st, sub)
        lines.append("")
    explained = [r for r in dict.fromkeys(f.rule for f in findings) if opts.explains(r) and r in RULE_DOCS]
    if explained:
        lines.append(pad + st("About the rules", "1"))
        for r in explained:
            lines.append(f"{pad}  {st(r, '1')}: {st(RULE_DOCS[r].why, '2')}")
        lines.append("")
    return lines


# --------------------------------------------------------------------------- #
# Diffs
# --------------------------------------------------------------------------- #

_MARK = {"added": "+", "removed": "-", "changed": "~"}
_MARK_COLOR = {"added": "32", "removed": "31", "changed": "33"}
_MD_MARK = {"added": "➕", "removed": "➖", "changed": "✏️"}


def _by_table(changes: list[Change]) -> dict[str, list[Change]]:
    grouped: dict[str, list[Change]] = defaultdict(list)
    for c in changes:
        if c.object not in VIEW_OBJECTS:
            grouped[c.table].append(c)
    return grouped


def _view_changes(changes: list[Change]) -> list[Change]:
    return [c for c in changes if c.object in VIEW_OBJECTS]


def _change_line(c: Change) -> str:
    """``column `email` TEXT NOT NULL``, ``index `ix_a` (a)`` ..."""
    name = f" `{c.name}`" if c.name and c.object in ("column", "foreign key", "index") else ""
    return f"{c.object}{name}" + (f": {c.detail}" if c.kind == "changed" else f" {c.detail}")


def _diff_counts(d: SchemaDiff) -> str:
    s = d.summary()
    tables = s["tables_added"] + s["tables_removed"] + s["tables_changed"]
    parts = []
    views = s["views_added"] + s["views_removed"] + s["views_changed"]
    if tables or not views:
        parts.append(f"{tables} {'table' if tables == 1 else 'tables'}: {s['tables_added']} added · "
                     f"{s['tables_removed']} removed · {s['tables_changed']} changed")
    if views:
        parts.append(f"{views} {'view' if views == 1 else 'views'}: {s['views_added']} added · "
                     f"{s['views_removed']} removed · {s['views_changed']} changed")
    return "; ".join(parts) + f" ({s['changes']} {'change' if s['changes'] == 1 else 'changes'})"


def to_diff_text(d: SchemaDiff, color: bool = False, verbose: bool = False,
                 opts: ReportOptions | None = None) -> str:
    opts = replace(opts or ReportOptions(), group_by="severity")
    if verbose:
        opts = replace(opts, explain=(ALL,))
    st = _Style(color)
    def tick(t):
        return re.sub(r"`([^`]+)`", lambda m: st(m.group(1), "1"), t)
    lines = [st(f"dbsight diff · {d.old_label} → {d.new_label}", "1"), ""]
    lines += [f"  note: {n}" for n in d.notes]
    if not d.changes:
        lines.append(st("  No schema changes.", "32"))
    else:
        lines += [f"  {_diff_counts(d)}", ""]
        for tid, cs in _by_table(d.changes).items():
            table_change = next((c for c in cs if c.object == "table"), None)
            if table_change:
                k = table_change.kind
                lines.append(f"  {st(_MARK[k], _MARK_COLOR[k])} table {st(tid, '1')} ({table_change.detail})")
                continue
            lines.append(f"  {st('~', _MARK_COLOR['changed'])} table {st(tid, '1')}")
            for c in cs:
                lines.append(f"      {st(_MARK[c.kind], _MARK_COLOR[c.kind])} {tick(_change_line(c))}")
        for c in _view_changes(d.changes):
            lines.append(f"  {st(_MARK[c.kind], _MARK_COLOR[c.kind])} {c.object} {st(c.table, '1')} ({c.detail})")
            if verbose and c.kind == "changed":
                for line in definition_diff(c.before, c.after):
                    code = "32" if line.startswith("+") else "31" if line.startswith("-") else "2"
                    lines.append(f"      {st(line, code)}")
    lines.append("")

    new, hidden = visible(d.new_findings, opts.min_severity)
    if not d.new_findings and not d.resolved_findings:
        lines += ["  No new or resolved findings.", ""]
    if d.new_findings:
        lines.append(f"  {st('New findings', '31;1')} ({len(d.new_findings)}):")
        if hidden:
            lines.append("    " + st(f"Hidden: {counts(hidden)} below min-severity {opts.min_severity}", "35"))
        lines += _text_groups(new, opts, st, "    ")
        if hidden and not new:
            lines.append("")
    if d.resolved_findings:
        lines.append(f"  {st('Resolved findings', '32;1')} ({len(d.resolved_findings)}):")
        lines += _text_groups(d.resolved_findings, replace(opts, explain=()), st, "    ")
    lines += _text_accepted(d.accepted_findings, d.baseline, st, verbose, what="new findings")
    lines += _text_ignored(d.ignored_findings, d.config, st, verbose, what="new findings")
    return "\n".join(lines).rstrip("\n") + "\n"


def to_diff_markdown(d: SchemaDiff, opts: ReportOptions | None = None) -> str:
    opts = replace(opts or ReportOptions(), group_by="severity")
    s = d.summary()
    sev = s["new_findings_by_severity"]
    out = [
        "## dbsight: schema diff",
        "",
        f"`{d.old_label}` → `{d.new_label}`",
        "",
        "| Tables added | Tables removed | Tables changed | New findings | Resolved findings |",
        "|---:|---:|---:|---:|---:|",
        f"| {s['tables_added']} | {s['tables_removed']} | {s['tables_changed']} "
        f"| {s['new_findings']} | {s['resolved_findings']} |",
        "",
    ]
    if s["views_added"] + s["views_removed"] + s["views_changed"]:
        out += [f"Views: {s['views_added']} added · {s['views_removed']} removed · "
                f"{s['views_changed']} changed.", ""]
    out += [f"> note: {n}" for n in d.notes] + ([""] if d.notes else [])

    out += ["### Schema changes", ""]
    if not d.changes:
        out += ["No schema changes.", ""]
    for tid, cs in _by_table(d.changes).items():
        table_change = next((c for c in cs if c.object == "table"), None)
        if table_change:
            out.append(f"- {_MD_MARK[table_change.kind]} table `{tid}` {table_change.kind} "
                       f"({table_change.detail})")
            continue
        out.append(f"- {_MD_MARK['changed']} table `{tid}`")
        out += [f"  - {_MD_MARK[c.kind]} {_change_line(c)}" for c in cs]
    for c in _view_changes(d.changes):
        out.append(f"- {_MD_MARK[c.kind]} {c.object} `{c.table}` {c.kind} ({c.detail})")
        if c.kind == "changed" and _ws(c.before) != _ws(c.after):
            out += ["", "  ```diff", *(f"  {line}" for line in definition_diff(c.before, c.after)), "  ```"]
    if d.changes:
        out.append("")

    tally = " · ".join(f"{_ICON[k]} {sev[k]} {k}" for k in SEVERITIES if sev[k])
    out += [f"### New findings ({len(d.new_findings)})" + (f": {tally}" if tally else ""), ""]
    if not d.new_findings:
        out += ["None. ✨", ""]
    new, hidden = visible(d.new_findings, opts.min_severity)
    if hidden:
        out += [f"> Hidden: {counts(hidden)} below min-severity {opts.min_severity}.", ""]
    for g in group(new, opts):
        for b in g.blocks:
            out += _md_details(b)
    if d.resolved_findings:
        out += [f"### Resolved findings ({len(d.resolved_findings)})", ""]
        for g in group(d.resolved_findings, opts):
            for b in g.blocks:
                f = b.findings[0]
                if b.folded:
                    doc = RULE_DOCS.get(b.rule)
                    out.append(f"- ✅ {doc.summary if doc else b.rule} ({len(b.findings)}) · `{b.rule}`: "
                               + ", ".join(f"`{x.label}`" + (f" ({x.id})" if x.id else "") for x in b.findings))
                else:
                    out.append(f"- ✅ {f.title} · `{f.rule}`{_md_id(f)}")
        out.append("")
    out += _md_accepted(d.accepted_findings, d.baseline, "Accepted new findings")
    out += _md_ignored(d.ignored_findings, d.config, "Ignored new findings")
    return "\n".join(out).rstrip("\n") + "\n"


def _md_details(b: Block) -> list[str]:
    """A collapsed block, so a PR comment stays short: one finding, or one rule folded."""
    f = b.findings[0]
    if not b.folded:
        out = [f"<details><summary>{_ICON[f.severity]} {_md_inline(f.title)} · <code>{f.rule}</code>"
               f"{_md_id(f)}</summary>", "", f.detail, ""]
        if f.suggestion:
            out += ["```sql", f.suggestion, "```", ""]
        return out + ["</details>", ""]
    doc = RULE_DOCS.get(b.rule)
    out = [f"<details><summary>{_ICON[f.severity]} {_md_inline(doc.summary if doc else b.rule)} "
           f"({len(b.findings)}) · <code>{b.rule}</code></summary>", ""]
    out += _md_block(b, "", icon=False, heading=False)
    return out + ["</details>", ""]


def _md_inline(title: str) -> str:
    """Backticks don't render inside <summary>: use <code> there."""
    escaped = title.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", escaped)


def to_diff_json(d: SchemaDiff) -> str:
    return json.dumps(d.to_dict(), indent=2, ensure_ascii=False) + "\n"
