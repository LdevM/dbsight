"""Graph analysis and optimization rules.

``analyze(schema)`` turns a :class:`Schema` into a :class:`Report`: the
relationship graph (declared foreign keys plus *inferred* relations that look
like foreign keys but were never declared) and a list of :class:`Finding`
objects, each with a severity, an explanation and, when possible, the SQL that
fixes it.

Adding a rule = writing a function ``def rule_x(ctx) -> Iterable[Finding]`` and
listing it in ``RULES``. See CONTRIBUTING.md.
"""

from __future__ import annotations

import fnmatch
import hashlib
import re
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field, replace

from .baseline import Baseline, BaselineEntry
from .model import Index, Schema, Table, View

SEVERITIES = ("high", "medium", "low", "info")



@dataclass
class Thresholds:
    """Limits the rules use; ``[thresholds]`` in dbsight.toml overrides them."""

    wide_table_columns: int = 40  # wide-table: more columns than this
    hub_min_degree: int = 8  # hub-table: at least this many relationships
    min_stats_days: int = 7  # usage counters younger than this say too little to call anything unused
    small_table_rows: int = 1000  # fk-without-index drops to low below this many rows
    tiny_table_rows: int = 50  # unused-index skips smaller tables, unless the index is bloated
    isolated_cluster_min_tables: int = 2  # isolated-cluster: islands at least this big


class IgnoreError(ValueError):
    """An ``[[ignore]]`` id that now matches more than one finding."""


@dataclass
class Ignore:
    """Hide findings of ``rule`` ("*" = every rule), on every table or only on tables
    whose name or ``schema.name`` matches one of the ``tables`` globs; or, with ``ids``,
    exactly the findings with these stable ids (``rule`` and ``tables`` are then unused)."""

    rule: str = "*"
    tables: list[str] | None = None
    reason: str | None = None
    source: str = "cli"  # "cli" (--ignore) or the config file it came from
    ids: list[str] | None = None

    def matches(self, f: Finding) -> bool:
        if self.ids is not None:
            return f.id in self.ids
        if self.rule not in ("*", f.rule):
            return False
        if self.tables is None:
            return True
        if not f.table:
            return False
        names = (f.table, f.table.rsplit(".", 1)[-1])
        return any(fnmatch.fnmatchcase(n, p) for n in names for p in self.tables)


@dataclass
class Edge:
    source: str  # table that holds the foreign key (child), or the view
    target: str  # referenced table (parent), or the table/view the view reads
    columns: list[str]
    ref_columns: list[str]
    kind: str = "fk"  # "fk" (declared), "inferred" or "view" (a view reads the target)
    name: str | None = None


@dataclass
class Finding:
    rule: str
    severity: str
    table: str | None
    title: str
    detail: str
    suggestion: str | None = None
    tables: list[str] = field(default_factory=list)  # every table involved
    # Short label for lists of findings of one rule, e.g. "orders(user_id)"; default: the table.
    subject: str | None = None
    # What only this finding says, next to the rule's generic text (RULE_DOCS), e.g. "~9,000 rows".
    facts: str | None = None
    # Stable id ("F-7k2mq"), the same on every run while the finding is about the same
    # thing: a hash of the rule, the table and the subject (see ``assign_ids``).
    id: str | None = None
    # Set when the baseline accepted this finding at a lower severity: it got worse,
    # so it counts as new again.
    baseline_severity: str | None = None

    @property
    def label(self) -> str:
        return self.subject or self.table or self.title


@dataclass
class IgnoredFinding:
    """A finding an ``Ignore`` hid; reports still list it so nobody forgets it's there."""

    finding: Finding
    source: str
    reason: str | None = None

    def to_dict(self) -> dict:
        return {**asdict(self.finding), "source": self.source, "reason": self.reason}


@dataclass
class AcceptedFinding:
    """A finding the baseline file accepted as known debt: listed, never counted."""

    finding: Finding
    reason: str | None = None

    def to_dict(self) -> dict:
        return {**asdict(self.finding), "reason": self.reason}


@dataclass
class StaleEntry:
    """A baseline entry or an ``[[ignore]]`` id that no finding matches any more: the
    problem was fixed, or what it was about changed. ``checked`` is False when the run
    couldn't tell (the rule didn't run, or the table wasn't read)."""

    kind: str  # "baseline" or "ignore"
    id: str | None
    source: str  # the file it's in
    rule: str | None = None
    table: str | None = None
    subject: str | None = None
    reason: str | None = None
    severity: str | None = None  # baseline entries: the severity they were accepted at
    checked: bool = True
    why: str = "no finding matches it any more: fixed, or the table or columns changed"

    @property
    def what(self) -> str:
        return " ".join(x for x in (self.rule, self.subject or self.table) if x)

    @property
    def label(self) -> str:
        return f"{self.id} ({self.what})" if self.id and self.what else self.id or self.what

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Report:
    schema: Schema
    edges: list[Edge]
    findings: list[Finding]
    components: list[list[str]]  # connected components (declared FKs), largest first
    degree: dict[str, int]  # declared relations per table (in + out, self refs excluded)
    ignored: list[IgnoredFinding] = field(default_factory=list)
    config: str | None = None  # config file the run used, for the record
    accepted: list[AcceptedFinding] = field(default_factory=list)  # in the baseline: known debt
    stale: list[StaleEntry] = field(default_factory=list)  # baseline entries / ignore ids matching nothing
    baseline: str | None = None  # baseline file the run used
    # Rules that couldn't run on this schema and why (e.g. no usage statistics), so
    # "nothing found" isn't mistaken for "checked and fine".
    not_checked: dict[str, str] = field(default_factory=dict)

    @property
    def orphans(self) -> list[str]:
        """Tables with no relationship at all; a table some view reads isn't one."""
        read_by_views = {e.target for e in self.edges if e.kind == "view"}
        return sorted(t for t, d in self.degree.items() if d == 0 and t not in read_by_views)

    def findings_for(self, table_id: str) -> list[Finding]:
        return [f for f in self.findings if table_id in f.tables]

    def summary(self) -> dict:
        by_sev = {s: 0 for s in SEVERITIES}
        for f in self.findings:
            by_sev[f.severity] += 1
        out = {
            "tables": len(self.schema.tables),
            "columns": sum(len(t.columns) for t in self.schema.tables),
            "relations": sum(1 for e in self.edges if e.kind == "fk"),
            "inferred_relations": sum(1 for e in self.edges if e.kind == "inferred"),
            "orphans": len(self.orphans),
            "clusters": sum(1 for c in self.components if len(c) > 1),
            "findings": by_sev,
        }
        if self.schema.views:
            out["views"] = sum(1 for v in self.schema.views if not v.materialized)
            out["materialized_views"] = sum(1 for v in self.schema.views if v.materialized)
            out["view_dependencies"] = sum(1 for e in self.edges if e.kind == "view")
        if self.ignored:
            out["ignored_findings"] = len(self.ignored)
        if self.baseline:
            out["accepted_findings"] = len(self.accepted)
        if self.stale:
            out["stale_entries"] = sum(1 for e in self.stale if e.checked)
        return out

    def to_dict(self) -> dict:
        return {
            "format": "dbsight-report",
            "version": 1,
            "summary": self.summary(),
            "schema": self.schema.to_dict(),
            "edges": [asdict(e) for e in self.edges],
            "findings": [asdict(f) for f in self.findings],
            "rules": rule_docs(self.all_findings),
            "components": self.components,
            "degree": self.degree,
            "ignored": [i.to_dict() for i in self.ignored],
            "accepted": [a.to_dict() for a in self.accepted],
            "stale": [e.to_dict() for e in self.stale],
            "not_checked": self.not_checked,
            "config": self.config,
            "baseline": self.baseline,
        }

    @property
    def all_findings(self) -> list[Finding]:
        """Every finding the rules produced: counted, ignored or accepted."""
        return self.findings + [i.finding for i in self.ignored] + [a.finding for a in self.accepted]


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def quote(identifier: str, dialect: str = "postgresql") -> str:
    """Quote a (possibly schema-qualified) identifier for the given dialect."""
    if dialect in ("mysql", "mariadb"):
        o, c = "`", "`"
    elif dialect == "mssql":
        o, c = "[", "]"
    else:
        o, c = '"', '"'
    return ".".join(o + part.replace(c, c + c) + c for part in identifier.split("."))


def _is_mysql(dialect: str) -> bool:
    return dialect in ("mysql", "mariadb")


def _norm_type(t: str) -> str:
    t = t.upper().replace(" ", "")
    aliases = {"INT": "INTEGER", "INT4": "INTEGER", "INT8": "BIGINT", "SERIAL": "INTEGER",
               "BIGSERIAL": "BIGINT", "INT2": "SMALLINT", "CHARACTERVARYING": "VARCHAR"}
    base = t.split("(")[0]
    return aliases.get(base, base) + (t[len(base):] if "(" in t else "")


def _sqlite_affinity(t: str) -> str:
    """https://www.sqlite.org/datatype3.html#determination_of_column_affinity"""
    t = t.upper()
    if "INT" in t:
        return "INTEGER"
    if any(k in t for k in ("CHAR", "CLOB", "TEXT")):
        return "TEXT"
    if "BLOB" in t or not t:
        return "BLOB"
    if any(k in t for k in ("REAL", "FLOA", "DOUB")):
        return "REAL"
    return "NUMERIC"


def _plural_candidates(stem: str) -> list[str]:
    stem = stem.lower()
    cands = [stem, stem + "s", stem + "es"]
    if stem.endswith("y"):
        cands.append(stem[:-1] + "ies")
    if stem.endswith("s"):  # "status_id" -> "status" / "statuses"
        cands.append(stem + "es")
    return cands


_ID_SUFFIX = re.compile(r"^(?P<stem>.+?)(?:_id|Id|ID)$")


class Context:
    """Precomputed lookups shared by all rules."""

    def __init__(self, schema: Schema, edges: list[Edge], thresholds: Thresholds | None = None):
        self.schema = schema
        self.thresholds = thresholds or Thresholds()
        self.dialect = schema.dialect
        self.edges = edges
        self.tables: dict[str, Table] = {t.id: t for t in schema.tables}
        self.declared = [e for e in edges if e.kind == "fk"]
        self.inferred = [e for e in edges if e.kind == "inferred"]
        self.views: dict[str, View] = {v.id: v for v in schema.views}
        self.view_users: dict[str, list[str]] = defaultdict(list)  # table/view id -> views reading it
        for e in edges:
            if e.kind == "view":
                self.view_users[e.target].append(e.source)
        self.out_edges: dict[str, list[Edge]] = defaultdict(list)
        self.in_edges: dict[str, list[Edge]] = defaultdict(list)
        for e in self.declared:
            self.out_edges[e.source].append(e)
            self.in_edges[e.target].append(e)
        self.degree = {
            tid: sum(1 for e in self.out_edges[tid] if e.target != tid)
            + sum(1 for e in self.in_edges[tid] if e.source != tid)
            for tid in self.tables
        }

    def q(self, identifier: str) -> str:
        return quote(identifier, self.dialect)


# --------------------------------------------------------------------------- #
# Graph construction
# --------------------------------------------------------------------------- #


def declared_edges(schema: Schema) -> list[Edge]:
    edges = []
    for t in schema.tables:
        for fk in t.foreign_keys:
            edges.append(Edge(t.id, fk.ref_table, fk.columns, fk.ref_columns, "fk", fk.name))
    return edges


def inferred_edges(schema: Schema, declared: list[Edge]) -> list[Edge]:
    """Find ``<thing>_id`` columns that point at an existing ``<thing>(s)`` table
    but have no foreign key constraint."""
    by_name: dict[str, list[Table]] = defaultdict(list)
    for t in schema.tables:
        by_name[t.name.lower()].append(t)

    fk_cols = {(e.source, c) for e in declared for c in e.columns}
    edges = []
    for t in schema.tables:
        for col in t.columns:
            if (t.id, col.name) in fk_cols:
                continue
            if col.primary_key and len(t.primary_key) == 1:
                continue
            m = _ID_SUFFIX.match(col.name)
            if not m:
                continue
            stem = re.sub(r"(?<!^)(?=[A-Z])", "_", m.group("stem")).lower()  # camelCase -> snake
            target = None
            for cand in _plural_candidates(stem):
                matches = by_name.get(cand, [])
                # prefer a table in the same schema
                same = [x for x in matches if x.schema == t.schema]
                pick = (same or matches or [None])[0]
                if pick is not None and len(pick.primary_key) == 1:
                    target = pick
                    break
            if target is None:
                continue
            edges.append(Edge(t.id, target.id, [col.name], list(target.primary_key), "inferred"))
    return edges


def view_edges(schema: Schema) -> list[Edge]:
    """One edge per direct dependency of a view on a table or view of the schema.
    Dependencies outside it (other schemas, excluded tables) only show in the details."""
    known = {t.id for t in schema.tables} | {v.id for v in schema.views}
    return [Edge(v.id, dep, [], [], "view") for v in schema.views for dep in v.depends_on if dep in known]


def connected_components(table_ids: Iterable[str], edges: Iterable[Edge]) -> list[list[str]]:
    adj: dict[str, set[str]] = {tid: set() for tid in table_ids}
    for e in edges:
        if e.source in adj and e.target in adj:
            adj[e.source].add(e.target)
            adj[e.target].add(e.source)
    seen: set[str] = set()
    comps = []
    for start in sorted(adj):
        if start in seen:
            continue
        stack, comp = [start], []
        seen.add(start)
        while stack:
            node = stack.pop()
            comp.append(node)
            for nxt in adj[node]:
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append(nxt)
        comps.append(sorted(comp))
    comps.sort(key=lambda c: (-len(c), c[0]))
    return comps


def strongly_connected(table_ids: Iterable[str], edges: Iterable[Edge]) -> list[list[str]]:
    """Tarjan's algorithm (iterative). Returns SCCs with more than one table,
    i.e. groups of tables that reference each other in a cycle."""
    adj: dict[str, list[str]] = {tid: [] for tid in table_ids}
    for e in edges:
        if e.source in adj and e.target in adj and e.source != e.target:
            adj[e.source].append(e.target)

    index: dict[str, int] = {}
    low: dict[str, int] = {}
    on_stack: set[str] = set()
    stack: list[str] = []
    result: list[list[str]] = []
    counter = 0

    for root in sorted(adj):
        if root in index:
            continue
        work = [(root, iter(adj[root]))]
        index[root] = low[root] = counter
        counter += 1
        stack.append(root)
        on_stack.add(root)
        while work:
            node, it = work[-1]
            advanced = False
            for nxt in it:
                if nxt not in index:
                    index[nxt] = low[nxt] = counter
                    counter += 1
                    stack.append(nxt)
                    on_stack.add(nxt)
                    work.append((nxt, iter(adj[nxt])))
                    advanced = True
                    break
                if nxt in on_stack:
                    low[node] = min(low[node], index[nxt])
            if advanced:
                continue
            work.pop()
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[node])
            if low[node] == index[node]:
                comp = []
                while True:
                    w = stack.pop()
                    on_stack.discard(w)
                    comp.append(w)
                    if w == node:
                        break
                if len(comp) > 1:
                    result.append(sorted(comp))
    return result


# --------------------------------------------------------------------------- #
# Rules
# --------------------------------------------------------------------------- #


def _pk_candidate_index(t: Table) -> Index | None:
    """A unique index that can become the primary key: plain b-tree, not partial,
    no expression or INCLUDE parts, and every column NOT NULL (a unique index over
    nullable columns still allows repeated NULLs, so it proves no uniqueness)."""
    candidates = []
    for ix in t.indexes:
        if not ix.unique or ix.where is not None or not ix.is_plain_btree or ix.include:
            continue
        if not ix.columns or len(set(ix.columns)) != len(ix.columns):
            continue
        if any(c.startswith("(") for c in ix.columns):
            continue
        cols = [t.column(c) for c in ix.columns]
        if any(c is None or c.nullable for c in cols):
            continue
        candidates.append(ix)
    return min(candidates, key=lambda ix: len(ix.columns), default=None)


def _pk_suggestion(ctx: Context, t: Table) -> str:
    """Runnable SQL that gives ``t`` a primary key: promote a unique NOT NULL
    column set, else a NOT NULL ``id`` column, else add a surrogate ``id``.
    Never ``ADD PRIMARY KEY USING INDEX``: PostgreSQL rejects it when the index
    backs a UNIQUE constraint."""
    ix = _pk_candidate_index(t)
    if ix is not None:
        cols = ", ".join(ctx.q(c) for c in ix.columns)
        return f"ALTER TABLE {ctx.q(t.id)} ADD PRIMARY KEY ({cols});"
    id_col = next((c for c in t.columns if c.name.lower() == "id"), None)
    if id_col is not None and not id_col.nullable:
        return f"ALTER TABLE {ctx.q(t.id)} ADD PRIMARY KEY ({ctx.q(id_col.name)});"
    if id_col is not None:
        # An existing nullable id: adding a new id column would clash with it, so
        # make this one the key instead, once its NULLs and duplicates are gone.
        check = f"-- check {ctx.q(id_col.name)} for NULLs and duplicates first"
        if _is_mysql(ctx.dialect):
            set_not_null = (f"ALTER TABLE {ctx.q(t.id)} MODIFY COLUMN {ctx.q(id_col.name)} "
                            f"{id_col.type or 'BIGINT'} NOT NULL;")
        elif ctx.dialect == "mssql":
            set_not_null = (f"ALTER TABLE {ctx.q(t.id)} ALTER COLUMN {ctx.q(id_col.name)} "
                            f"{id_col.type or 'BIGINT'} NOT NULL;")
        else:
            set_not_null = f"ALTER TABLE {ctx.q(t.id)} ALTER COLUMN {ctx.q(id_col.name)} SET NOT NULL;"
        return (f"{check}\n{set_not_null}\n"
                f"ALTER TABLE {ctx.q(t.id)} ADD PRIMARY KEY ({ctx.q(id_col.name)});")
    if _is_mysql(ctx.dialect):
        coldef = "bigint AUTO_INCREMENT PRIMARY KEY"
    elif ctx.dialect == "sqlite":
        coldef = "INTEGER PRIMARY KEY"
    elif ctx.dialect == "mssql":
        coldef = "bigint IDENTITY(1,1) PRIMARY KEY"
    else:
        coldef = "bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY"
    notes = "-- if a natural key is preferred, check it for duplicates first"
    if ctx.dialect == "postgresql":
        # Adding an identity column rewrites the whole table, under an ACCESS
        # EXCLUSIVE lock, so on a big table this is a maintenance-window change.
        notes += ("\n-- adding an identity column rewrites the table under an ACCESS "
                  "EXCLUSIVE lock; on a big table, schedule it")
    return f"{notes}\nALTER TABLE {ctx.q(t.id)} ADD COLUMN {ctx.q('id')} {coldef};"


def rule_no_primary_key(ctx: Context) -> Iterable[Finding]:
    for t in ctx.schema.tables:
        if not t.primary_key:
            yield Finding(
                "no-primary-key", "high", t.id,
                f"`{t.id}` has no primary key",
                "Without a primary key rows can't be uniquely identified: duplicates "
                "creep in, updates/deletes by row are unreliable, and logical "
                "replication and many ORMs won't work on this table.",
                _pk_suggestion(ctx, t),
                [t.id],
                facts=_rows(t),
            )


def rule_orphan_table(ctx: Context) -> Iterable[Finding]:
    inferred_by_table: dict[str, list[Edge]] = defaultdict(list)
    for e in ctx.inferred:
        inferred_by_table[e.source].append(e)
        inferred_by_table[e.target].append(e)

    for t in ctx.schema.tables:
        if ctx.degree[t.id] != 0 or ctx.view_users.get(t.id):
            continue  # a table some view reads is in use, whatever its foreign keys
        hints = inferred_by_table.get(t.id, [])
        if hints:
            others = sorted({e.target if e.source == t.id else e.source for e in hints} - {t.id})
            yield Finding(
                "orphan-table", "low", t.id,
                f"`{t.id}` has no declared relationships",
                "No foreign key points to or from this table, but its columns suggest it "
                f"is related to {', '.join(f'`{o}`' for o in others)}. Declaring those "
                "foreign keys protects integrity and documents the model "
                "(see the inferred-relation findings).",
                None,
                [t.id, *others],
                facts="columns suggest links to " + ", ".join(f"`{o}`" for o in others),
            )
        elif t.row_count == 0 and t.activity:
            yield Finding(
                "orphan-table", "medium", t.id,
                f"`{t.id}` is isolated and empty, but in use",
                "Nothing references this table and it has no rows right now, but the "
                f"database recorded {t.activity:,} reads/writes on it since statistics were "
                "last reset. It is probably a transient table (queue, lock, reservation, "
                "rate limit). Make sure that's intended and that it isn't missing a "
                "relationship to the rows it refers to.",
                None,
                [t.id],
                facts=f"empty, but {t.activity:,} reads/writes",
            )
        elif t.row_count == 0:
            unused = (" and the database recorded no reads or writes on it since statistics "
                      "were last reset" if t.activity == 0 else "")
            yield Finding(
                "orphan-table", "high", t.id,
                f"`{t.id}` is isolated and empty",
                "Nothing references this table, it references nothing, it has no rows"
                + unused + ". It is very likely dead weight left over from an old feature or "
                "migration. Search the code for it before dropping.",
                f"-- after confirming no code uses it:\nDROP TABLE {ctx.q(t.id)};",
                [t.id],
                facts="empty" + (", no reads or writes" if t.activity == 0 else ""),
            )
        else:
            rows = f" It holds ~{t.row_count:,} rows." if t.row_count else ""
            yield Finding(
                "orphan-table", "medium", t.id,
                f"`{t.id}` is isolated",
                "Nothing references this table and it references nothing." + rows + " "
                "Check whether it is still used (logs, lookups, legacy imports). If it is, "
                "document why it stands alone; if it isn't, archive and drop it.",
                None,
                [t.id],
                facts=_rows(t),
            )


def _only_excludes_nulls(where: str, cols: list[str]) -> bool:
    """True for predicates like ``(a IS NOT NULL)`` or ``a IS NOT NULL AND b IS NOT NULL``
    on the given columns. Such a partial index still serves every lookup of a
    non-null value, which is all a foreign key check or a join needs."""
    norm = re.sub(r'[\s()"`\[\]]', "", where).lower()
    wanted = {c.lower() + "isnotnull" for c in cols}
    terms = norm.split("and")
    return bool(terms) and all(term in wanted for term in terms)


def _covered(cols: list[str], t: Table, without: Index | None = None) -> bool:
    """True when ``cols`` are the leading columns of the PK or of a b-tree index over
    every non-null row. Other partial indexes skip rows, so they don't count.
    ``without`` leaves one index out of the candidates."""
    candidates = [t.primary_key] + [
        ix.columns for ix in t.indexes
        if ix is not without and ix.is_plain_btree
        and (ix.where is None or _only_excludes_nulls(ix.where, cols))
    ]
    return any(_leads(cols, c) for c in candidates)


def _leads(cols: list[str], index_cols: list[str]) -> bool:
    """True when ``cols``, in any order, are the first columns of the index."""
    return len(index_cols) >= len(cols) > 0 and sorted(index_cols[:len(cols)]) == sorted(cols)


def _partial_fk_indexes(cols: list[str], t: Table) -> list[Index]:
    """B-tree indexes that start with these uncovered FK columns but skip some rows,
    e.g. ``WHERE deleted_at IS NULL``: they look like the FK's index and aren't."""
    return [ix for ix in t.indexes if ix.name and ix.where is not None and ix.is_plain_btree and _leads(cols, ix.columns)]


# Below this many rows a missing FK index costs little today: report it as "low".
def rule_fk_without_index(ctx: Context) -> Iterable[Finding]:
    for e in ctx.declared:
        t = ctx.tables.get(e.source)
        if t is None or _covered(e.columns, t):
            continue
        cols = ", ".join(ctx.q(c) for c in e.columns)
        ix_name = f"ix_{t.name}_{'_'.join(e.columns)}"[:63]
        small = t.row_count is not None and t.row_count < ctx.thresholds.small_table_rows
        size_note = (f" `{t.id}` has only ~{t.row_count:,} rows today, so this is cheap to ignore "
                     "until it grows." if small else "")
        fix = f"CREATE INDEX {ctx.q(ix_name)} ON {ctx.q(t.id)} ({cols});"
        facts = [f"references `{e.target}`", _rows(t)]
        partial_note = ""
        partial = _partial_fk_indexes(e.columns, t)
        if partial:
            unused = _unused_indexes(ctx, t)
            for ix in partial:
                partial_note += (f" `{ix.name}` starts with these columns but is partial (`WHERE {ix.where}`): it skips "
                                 "rows, so it can't serve the constraint check.")
                if ix not in unused:
                    facts.append(f"`{ix.name}` is partial")
                    continue
                partial_note += (f" The database recorded no scans of it {_stats_window(ctx)}, so the new index can "
                                 "replace it. Before dropping it, check read replicas (their usage isn't counted "
                                 "here) and rare jobs such as month-end reports." + _frees(t, ix.name))
                facts.append(f"replaces partial `{ix.name}`, never used" + _size(t, ix.name))
                # Commented out: only creating the index is safe to run without checking first.
                fix += ("\n-- then, after checking replicas and rare jobs, drop the unused partial index"
                        + _drop_lock_note(t) + ":\n-- "
                        + _drop_index_sql(ctx, t, ix.name, concurrently=True))
        yield Finding(
            "fk-without-index", "low" if small else "medium", t.id,
            f"Foreign key `{t.id}({', '.join(e.columns)})` has "
            + ("only a partial index" if partial else "no index"),
            (f"Joins from `{e.target}` to `{t.id}` and every DELETE/UPDATE on `{e.target}` "
             f"must scan `{t.id}` to check the constraint."
             if e.target != t.id else
             f"Walking this self-reference (parents/children) and every DELETE/UPDATE on "
             f"`{t.id}` must scan the whole table to check the constraint.")
            + " An index on the FK column(s) usually fixes slow joins and lock contention."
            + partial_note + size_note,
            fix,
            [t.id, e.target],
            subject=f"{t.id}({', '.join(e.columns)})",
            facts=", ".join(filter(None, facts)),
        )


def rule_inferred_relation(ctx: Context) -> Iterable[Finding]:
    for e in ctx.inferred:
        col = e.columns[0]
        fk_name = f"fk_{ctx.tables[e.source].name}_{col}"[:63]
        yield Finding(
            "inferred-relation", "medium", e.source,
            f"`{e.source}.{col}` looks like a foreign key to `{e.target}` but isn't declared",
            "The column name matches the referenced table, but there is no constraint. "
            "Orphaned rows can accumulate silently, and tools (and people) can't see the "
            "relationship. Clean invalid values first, then add the constraint and an index.",
            f"ALTER TABLE {ctx.q(e.source)} ADD CONSTRAINT {ctx.q(fk_name)}\n"
            f"  FOREIGN KEY ({ctx.q(col)}) REFERENCES {ctx.q(e.target)} ({ctx.q(e.ref_columns[0])});",
            [e.source, e.target],
            subject=f"{e.source}.{col}",
            facts=f"looks like a reference to `{e.target}`",
        )


def rule_fk_type_mismatch(ctx: Context) -> Iterable[Finding]:
    for e in ctx.declared:
        src, dst = ctx.tables.get(e.source), ctx.tables.get(e.target)
        if src is None or dst is None:
            continue
        for c, rc in zip(e.columns, e.ref_columns, strict=True):
            a, b = src.column(c), dst.column(rc)
            if not (a and b):
                continue
            norm = _sqlite_affinity if ctx.dialect == "sqlite" else _norm_type
            if norm(a.type) != norm(b.type):
                yield Finding(
                    "fk-type-mismatch", "medium", src.id,
                    f"`{src.id}.{c}` ({a.type}) references `{dst.id}.{rc}` ({b.type})",
                    "Columns on both sides of a relationship should have the same type. "
                    "Mismatches force implicit casts on joins (which can prevent index use) "
                    "and can overflow, e.g. an INTEGER pointing at a BIGINT id, or a "
                    "VARCHAR holding numeric ids.",
                    (f"ALTER TABLE {ctx.q(src.id)} MODIFY COLUMN {ctx.q(c)} {b.type};"
                     if _is_mysql(ctx.dialect) else
                     f"ALTER TABLE {ctx.q(src.id)} ALTER COLUMN {ctx.q(c)} TYPE {b.type};"),
                    [src.id, dst.id],
                    subject=f"{src.id}.{c}",
                    facts=f"{a.type}, references `{dst.id}.{rc}` ({b.type})",
                )


def _drop_index_sql(ctx: Context, t: Table, name: str, concurrently: bool = False) -> str:
    if _is_mysql(ctx.dialect) or ctx.dialect == "mssql":
        return f"DROP INDEX {ctx.q(name)} ON {ctx.q(t.id)};"
    # PostgreSQL rejects CONCURRENTLY on the index of a partitioned table.
    how = "CONCURRENTLY " if concurrently and ctx.dialect == "postgresql" and not t.partitioned else ""
    return f"DROP INDEX {how}{ctx.q(name if not t.schema else t.schema + '.' + name)};"


def _drop_lock_note(t: Table) -> str:
    return " (locks the table and its partitions while it runs)" if t.partitioned else ""


def human_bytes(n: int) -> str:
    """1024-based, like PostgreSQL's pg_size_pretty: 8192 -> "8 kB"."""
    size = float(n)
    for unit in ("bytes", "kB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            break
        size /= 1024
    if unit == "bytes":
        return f"{n:,} bytes"
    return f"{size:,.1f} {unit}".replace(".0 ", " ")


def _frees(t: Table, name: str) -> str:
    """The " Dropping it frees ~X." sentence, when the index size is known."""
    ix = next((ix for ix in t.indexes if ix.name == name), None)
    if ix is None or not ix.size_bytes:
        return ""
    return f" Dropping it frees ~{human_bytes(ix.size_bytes)}."


def _size(t: Table, name: str) -> str:
    """", 120 MB" for an index of known size."""
    ix = next((ix for ix in t.indexes if ix.name == name), None)
    return _bytes(ix.size_bytes if ix else None)


def _bytes(n: int | None) -> str:
    return f", {human_bytes(n)}" if n else ""


def _rows(t: Table) -> str | None:
    return f"~{t.row_count:,} rows" if t.row_count else None


def _redundant_indexes(t: Table) -> Iterable[tuple[str, list[str], str, list[str], str]]:
    """An index is redundant when another b-tree index on the same rows has the same
    columns or starts with them. Partial indexes are only compared with indexes that
    have the exact same predicate, and indexes with INCLUDE columns or a different
    access method (GIN, GiST...) are never flagged: they serve other queries.

    Yields ``(name, columns, other_name, other_columns, reason)``."""
    idx = [(ix.name or "?", ix.columns, ix.unique, ix.where) for ix in t.indexes
           if ix.is_plain_btree and not ix.include]
    if t.primary_key:
        idx.append(("PRIMARY KEY", t.primary_key, True, None))
    reported: set[int] = set()
    for i, (name_a, cols_a, uniq_a, where_a) in enumerate(idx):
        if name_a == "PRIMARY KEY":
            continue
        for j, (name_b, cols_b, uniq_b, where_b) in enumerate(idx):
            if i == j or j in reported:  # never justify a drop with an index we drop too
                continue
            if where_a != where_b:
                continue
            same = cols_a == cols_b
            prefix = len(cols_a) < len(cols_b) and cols_b[: len(cols_a)] == cols_a
            # For exact duplicates keep the unique one / the primary key / the first one.
            keep_b = uniq_b and not uniq_a or name_b == "PRIMARY KEY" or (uniq_a == uniq_b and j < i)
            # A unique index enforces something a longer index doesn't: keep it.
            if (same and keep_b) or (prefix and not uniq_a):
                yield name_a, cols_a, name_b, cols_b, "duplicates" if same else "is a left prefix of"
                reported.add(i)
                break


def rule_redundant_index(ctx: Context) -> Iterable[Finding]:
    for t in ctx.schema.tables:
        for name_a, cols_a, name_b, cols_b, reason in _redundant_indexes(t):
            yield Finding(
                "redundant-index", "low", t.id,
                f"Index `{name_a}` on `{t.id}` is redundant",
                f"`{name_a}` ({', '.join(cols_a)}) {reason} `{name_b}` "
                f"({', '.join(cols_b)}). The other index already serves the same "
                "lookups; this one only costs disk space and slows down writes."
                + _frees(t, name_a),
                _drop_index_sql(ctx, t, name_a),
                [t.id],
                subject=f"{t.id}.{name_a}",
                facts=f"on `{t.id}`: ({', '.join(cols_a)}) {reason} `{name_b}` ({', '.join(cols_b)})"
                + _size(t, name_a),
            )


def _stats_window(ctx: Context) -> str | None:
    """How long the usage counters cover, for messages; None when too short to judge."""
    days = ctx.schema.stats_days
    if days is None:
        return "since statistics were last reset"
    if days < ctx.thresholds.min_stats_days:
        return None
    return f"in the {days:,.0f} days since statistics were last reset"


# So few rows need a few pages at most: an index this big on a tiny table is bloat worth reporting.
_BLOATED_INDEX_BYTES = 1024 * 1024


def _unused_indexes(ctx: Context, t: Table) -> list[Index]:
    """Indexes of ``t`` that were never scanned and that nothing else explains or needs."""
    if _stats_window(ctx) is None or not t.reads:
        return []
    # Too few rows for the planner to ever pick an index: "never used" says nothing.
    tiny = t.row_count is not None and t.row_count < ctx.thresholds.tiny_table_rows
    redundant = {name for name, *_ in _redundant_indexes(t)}
    return [
        ix for ix in t.indexes
        if ix.scans == 0 and not ix.unique and ix.name and ix.name not in redundant
        and not (tiny and (ix.size_bytes or 0) < _BLOATED_INDEX_BYTES)
        # dropping it would trade this finding for fk-without-index
        and not any(_covered(fk.columns, t) and not _covered(fk.columns, t, without=ix) for fk in t.foreign_keys)
    ]


def rule_unused_index(ctx: Context) -> Iterable[Finding]:
    """Indexes the database never scanned (PostgreSQL ``pg_stat_user_indexes``).
    Indexes that back a constraint carry no scan count, so they never show up here;
    neither do indexes a foreign key depends on, redundant ones (already reported),
    partial ones that fk-without-index suggests replacing and indexes on tables nobody
    reads (see unread-table)."""
    window = _stats_window(ctx)
    for t in ctx.schema.tables:
        replaced = [ix for e in ctx.declared if e.source == t.id and not _covered(e.columns, t)
                    for ix in _partial_fk_indexes(e.columns, t)]
        for ix in _unused_indexes(ctx, t):
            if ix in replaced:
                continue
            rows = f" on ~{t.row_count:,} rows" if t.row_count else ""
            yield Finding(
                "unused-index", "low", t.id,
                f"Index `{ix.name}` on `{t.id}` was never used",
                f"The database recorded no scans of `{ix.name}` ({', '.join(ix.columns)}) "
                f"{window}, while `{t.id}` was read {t.reads:,} times. Every write still "
                f"has to maintain it{rows}. Before dropping it, check read replicas (their "
                "usage isn't counted here) and rare jobs such as month-end reports."
                + _frees(t, ix.name),
                "-- after checking replicas and rare jobs" + _drop_lock_note(t) + ":\n"
                + _drop_index_sql(ctx, t, ix.name, concurrently=True),
                [t.id],
                subject=f"{t.id}.{ix.name}",
                facts=f"on `{t.id}` ({', '.join(ix.columns)}), table read {t.reads:,} times"
                + _size(t, ix.name),
            )


def rule_unread_table(ctx: Context) -> Iterable[Finding]:
    """Tables with data or writes that nothing read (PostgreSQL ``pg_stat_user_tables``).
    Empty tables nobody touches are left to orphan-table and empty-table."""
    window = _stats_window(ctx)
    if window is None:
        return
    for t in ctx.schema.tables:
        if t.reads != 0 or t.activity is None:
            continue
        writes = t.activity - t.reads
        size = f" It takes {human_bytes(t.total_bytes)} on disk." if t.total_bytes else ""
        if writes > 0:
            yield Finding(
                "unread-table", "info", t.id,
                f"`{t.id}` is written but never read",
                f"The database recorded {writes:,} rows written to `{t.id}` but no reads "
                f"{window}. That's expected for audit logs, outboxes and archives; "
                "otherwise something keeps producing data that no feature uses anymore."
                + size,
                None,
                [t.id],
                facts=f"{writes:,} rows written, 0 reads" + _bytes(t.total_bytes),
            )
        elif t.row_count:
            yield Finding(
                "unread-table", "low", t.id,
                f"`{t.id}` holds data but was never read or written",
                f"`{t.id}` has ~{t.row_count:,} rows and the database recorded no reads "
                f"or writes on it {window}. It may be left over from an old feature: "
                "search the code for it, then archive and drop it." + size,
                None,
                [t.id],
                facts=f"~{t.row_count:,} rows, no reads or writes" + _bytes(t.total_bytes),
            )


def rule_unread_materialized_view(ctx: Context) -> Iterable[Finding]:
    """Materialized views nothing read (PostgreSQL ``pg_stat_user_tables``). Each
    refresh recomputes them anyway. Left out when another view reads them: reads
    through that view count as reads here, and dropping it would need CASCADE."""
    window = _stats_window(ctx)
    if window is None:
        return
    for v in ctx.views.values():
        if not v.materialized or v.reads != 0 or ctx.view_users.get(v.id):
            continue
        size = f" It takes {human_bytes(v.total_bytes)} on disk." if v.total_bytes else ""
        yield Finding(
            "unread-materialized-view", "info", v.id,
            f"Materialized view `{v.id}` was never read",
            f"The database recorded no reads of `{v.id}` {window}, but every "
            "REFRESH MATERIALIZED VIEW still recomputes it from its tables." + size
            + " Check scheduled jobs and reports (and read replicas, whose reads aren't "
            "counted here) before dropping it.",
            f"-- after confirming nothing queries it:\nDROP MATERIALIZED VIEW {ctx.q(v.id)};",
            [v.id],
            facts=human_bytes(v.total_bytes) if v.total_bytes else None,
        )


def rule_matview_without_unique_index(ctx: Context) -> Iterable[Finding]:
    """Materialized views that can't use ``REFRESH MATERIALIZED VIEW CONCURRENTLY``.
    PostgreSQL requires a unique index over plain columns covering all rows: partial
    and expression indexes don't count. Without one, every refresh takes an ACCESS
    EXCLUSIVE lock and blocks every read of the view until it finishes."""
    window = _stats_window(ctx)
    for v in ctx.views.values():
        if not v.materialized:
            continue
        # A view nobody reads already gets unread-materialized-view, which says DROP:
        # an index to speed up its refreshes would contradict that. Same conditions as
        # rule_unread_materialized_view above.
        if window is not None and v.reads == 0 and not ctx.view_users.get(v.id):
            continue
        if any(ix.unique and ix.is_plain_btree and not ix.where and ix.columns
               and all(not col.startswith("(") for col in ix.columns)
               for ix in v.indexes):
            continue
        ix_name = f"ux_{v.id.rsplit('.', 1)[-1]}_columns"[:63]
        yield Finding(
            "matview-without-unique-index", "low", v.id,
            f"Materialized view `{v.id}` can't refresh concurrently",
            f"`{v.id}` has no unique index over plain columns covering all rows. Without "
            "one, REFRESH MATERIALIZED VIEW CONCURRENTLY is rejected and a plain REFRESH "
            "MATERIALIZED VIEW takes an ACCESS EXCLUSIVE lock, blocking every read of the "
            "view until the refresh finishes. Partial and expression indexes don't count. "
            "See https://www.postgresql.org/docs/current/sql-refreshmaterializedview.html",
            f"-- pick columns that identify each row, then:\n"
            f"CREATE UNIQUE INDEX {ctx.q(ix_name)} ON {ctx.q(v.id)} (<columns>);",
            [v.id],
            subject=v.id,
        )


def rule_circular_dependency(ctx: Context) -> Iterable[Finding]:
    for comp in strongly_connected(ctx.tables, ctx.declared):
        yield Finding(
            "circular-dependency", "low", comp[0],
            f"Circular references between {len(comp)} tables",
            f"{', '.join(f'`{c}`' for c in comp)} reference each other in a cycle. "
            "Inserting, deleting, truncating and restoring them requires deferred "
            "constraints or nullable FKs. Make sure the cycle is intentional.",
            None,
            comp,
            subject=" ↔ ".join(comp),
        )


def rule_isolated_cluster(ctx: Context) -> Iterable[Finding]:
    size = max(2, ctx.thresholds.isolated_cluster_min_tables)
    comps = [c for c in connected_components(ctx.tables, ctx.declared) if len(c) > 1]
    if len(comps) < 2:
        return
    for comp in comps[1:]:
        if len(comp) < size:
            continue
        yield Finding(
            "isolated-cluster", "info", comp[0],
            f"Island of {len(comp)} tables disconnected from the main model",
            f"{', '.join(f'`{c}`' for c in comp)} only relate to each other. This can be a "
            "separate bounded context (fine, maybe worth its own schema) or a feature "
            "that lost its link to the core model.",
            None,
            comp,
            subject=", ".join(comp),
        )


def rule_hub_table(ctx: Context) -> Iterable[Finding]:
    for tid, deg in sorted(ctx.degree.items(), key=lambda x: -x[1]):
        if deg < ctx.thresholds.hub_min_degree:
            break
        yield Finding(
            "hub-table", "info", tid,
            f"`{tid}` is a hub with {deg} relationships",
            "Many tables depend on this one. Changes to it, locks on it and its "
            "performance ripple across the whole database; keep it lean and well indexed.",
            None,
            [tid],
            facts=f"{deg} relationships",
        )


def rule_wide_table(ctx: Context) -> Iterable[Finding]:
    for t in ctx.schema.tables:
        if len(t.columns) > ctx.thresholds.wide_table_columns:
            yield Finding(
                "wide-table", "low", t.id,
                f"`{t.id}` has {len(t.columns)} columns",
                "Very wide tables make every row (and every cache page) heavier. Consider "
                "moving rarely used or optional columns into a 1:1 side table.",
                None,
                [t.id],
                facts=f"{len(t.columns)} columns",
            )


def rule_empty_table(ctx: Context) -> Iterable[Finding]:
    for t in ctx.schema.tables:
        if t.row_count == 0 and ctx.degree[t.id] > 0 and not t.activity:
            yield Finding(
                "empty-table", "info", t.id,
                f"`{t.id}` is empty",
                "The table has relationships but no rows (or the database hasn't "
                "collected statistics yet). Check whether the feature behind it is still alive.",
                None,
                [t.id],
            )


Rule = Callable[[Context], Iterable[Finding]]

RULES: list[Rule] = [
    rule_no_primary_key,
    rule_orphan_table,
    rule_fk_without_index,
    rule_inferred_relation,
    rule_fk_type_mismatch,
    rule_redundant_index,
    rule_unused_index,
    rule_unread_table,
    rule_unread_materialized_view,
    rule_matview_without_unique_index,
    rule_circular_dependency,
    rule_isolated_cluster,
    rule_hub_table,
    rule_wide_table,
    rule_empty_table,
]


def rule_name(rule: Rule) -> str:
    return rule.__name__.removeprefix("rule_").replace("_", "-")


RULE_NAMES = sorted(rule_name(r) for r in RULES)


@dataclass(frozen=True)
class RuleDoc:
    """What a rule means, said once: reports print it above a list of its findings
    instead of repeating it for each one (the findings' own ``facts`` say the rest)."""

    summary: str  # a plural heading: "Foreign keys without an index"
    why: str


RULE_DOCS: dict[str, RuleDoc] = {
    "no-primary-key": RuleDoc(
        "Tables without a primary key",
        "Without a primary key rows can't be uniquely identified: duplicates creep in, updates/deletes "
        "by row are unreliable, and logical replication and many ORMs won't work on the table."),
    "orphan-table": RuleDoc(
        "Isolated tables",
        "Nothing references these tables and they reference nothing. Empty ones nobody touches are "
        "likely dead weight from an old feature or migration (search the code before dropping them); "
        "empty ones with activity are probably transient (queues, locks); ones with data may be logs "
        "or lookups worth documenting; ones whose columns name other tables are probably missing "
        "foreign keys (see inferred-relation)."),
    "fk-without-index": RuleDoc(
        "Foreign keys without an index",
        "Joins along the foreign key, and every DELETE/UPDATE on the referenced table, must scan the "
        "referencing table to check the constraint. An index on the FK column(s) usually fixes slow "
        "joins and lock contention. On small tables it's cheap to ignore until they grow."),
    "inferred-relation": RuleDoc(
        "Columns that look like undeclared foreign keys",
        "The column name matches another table, but there is no constraint. Orphaned rows can "
        "accumulate silently, and tools (and people) can't see the relationship. Clean invalid "
        "values first, then add the constraint and an index."),
    "fk-type-mismatch": RuleDoc(
        "Foreign keys with a different type than the column they reference",
        "Columns on both sides of a relationship should have the same type. Mismatches force implicit "
        "casts on joins (which can prevent index use) and can overflow, e.g. an INTEGER pointing at a "
        "BIGINT id, or a VARCHAR holding numeric ids."),
    "redundant-index": RuleDoc(
        "Redundant indexes",
        "Another index on the same table has the same columns, or starts with them, so it already "
        "serves the same lookups. The redundant one only costs disk space and slows down writes."),
    "unused-index": RuleDoc(
        "Indexes that were never used",
        "The database recorded no scans of these indexes since statistics were last reset, while their "
        "tables were read. Every write still has to maintain them. Before dropping one, check read "
        "replicas (their usage isn't counted here) and rare jobs such as month-end reports."),
    "unread-table": RuleDoc(
        "Tables nothing reads",
        "The database recorded no reads of these tables since statistics were last reset. Tables that "
        "are only written are expected for audit logs, outboxes and archives; otherwise something keeps "
        "producing data no feature uses. Tables with data and no activity at all may be left over from "
        "an old feature."),
    "unread-materialized-view": RuleDoc(
        "Materialized views nothing reads",
        "The database recorded no reads of these materialized views since statistics were last reset, "
        "but every REFRESH MATERIALIZED VIEW still recomputes them. Check scheduled jobs and reports "
        "(and read replicas, whose reads aren't counted here) before dropping one."),
    "matview-without-unique-index": RuleDoc(
        "Materialized views that can't refresh concurrently",
        "Without a unique index over plain columns covering all rows, REFRESH MATERIALIZED VIEW "
        "CONCURRENTLY is rejected and every refresh takes an ACCESS EXCLUSIVE lock that blocks reads "
        "until it finishes. Partial and expression indexes don't count."),
    "circular-dependency": RuleDoc(
        "Circular references",
        "These tables reference each other in a cycle. Inserting, deleting, truncating and restoring "
        "them requires deferred constraints or nullable FKs. Make sure the cycle is intentional."),
    "isolated-cluster": RuleDoc(
        "Islands of tables disconnected from the main model",
        "These tables only relate to each other. That can be a separate bounded context (fine, maybe "
        "worth its own schema) or a feature that lost its link to the core model."),
    "hub-table": RuleDoc(
        "Hub tables",
        "Many tables depend on these. Changes to them, locks on them and their performance ripple "
        "across the whole database; keep them lean and well indexed."),
    "wide-table": RuleDoc(
        "Wide tables",
        "Very wide tables make every row (and every cache page) heavier. Consider moving rarely used "
        "or optional columns into a 1:1 side table."),
    "empty-table": RuleDoc(
        "Empty tables",
        "These tables have relationships but no rows (or the database hasn't collected statistics "
        "yet). Check whether the features behind them are still alive."),
}

_DESTRUCTIVE = re.compile(r"\bDROP\s+(TABLE|INDEX|MATERIALIZED\s+VIEW)\b", re.IGNORECASE)


def is_destructive(f: Finding) -> bool:
    """True when the suggested fix drops something: never offered as a first step."""
    sql = re.sub(r"^\s*--.*$", "", f.suggestion or "", flags=re.MULTILINE)  # a commented DROP doesn't run
    return bool(_DESTRUCTIVE.search(sql))


def rule_docs(findings: Iterable[Finding]) -> dict[str, dict]:
    """The RULE_DOCS entries of the rules these findings come from, for JSON outputs."""
    return {r: asdict(RULE_DOCS[r]) for r in sorted({f.rule for f in findings}) if r in RULE_DOCS}


_ID_ALPHABET = "0123456789abcdefghjkmnpqrstvwxyz"  # Crockford base32: no i, l, o, u
ID_LENGTH = 5


def _finding_key(f: Finding) -> str:
    """What a finding is about. Built only from structure (rule, table, columns, index
    names), never from statistics or severity, so the id survives traffic changes."""
    return f"{f.rule}|{f.table or ''}|{f.subject or ''}"


def _hash_id(key: str, length: int) -> str:
    n = int.from_bytes(hashlib.sha1(key.encode("utf-8")).digest()[:8], "big")
    chars = []
    for _ in range(length):
        chars.append(_ID_ALPHABET[n & 31])
        n >>= 5
    return "F-" + "".join(chars)


def assign_ids(findings: Iterable[Finding]) -> None:
    """Give each finding its stable id. Two findings with the same key (e.g. the same
    foreign key declared twice) are told apart by their order; on the rare clash of two
    different keys, both ids get longer until they differ."""
    findings = list(findings)
    keys: list[str] = []
    seen: dict[str, int] = {}
    for f in findings:
        k = _finding_key(f)
        seen[k] = seen.get(k, 0) + 1
        keys.append(k if seen[k] == 1 else f"{k}#{seen[k]}")
    length = {k: ID_LENGTH for k in keys}
    while True:
        by_id: dict[str, list[str]] = {}
        for k in keys:
            by_id.setdefault(_hash_id(k, length[k]), []).append(k)
        clashes = [ks for ks in by_id.values() if len(ks) > 1]
        if not clashes:
            break
        for ks in clashes:
            for k in ks:
                length[k] += 1
    for f, k in zip(findings, keys, strict=True):
        f.id = _hash_id(k, length[k])


USAGE_RULES = ("unused-index", "unread-table", "unread-materialized-view")


def not_checked(schema: Schema, thresholds: Thresholds | None = None) -> dict[str, str]:
    """Rules that had nothing to work with on this schema, and why."""
    th = thresholds or Thresholds()
    out: dict[str, str] = {}
    objs = [*schema.tables, *(v for v in schema.views if v.materialized)]
    has_usage = any(o.reads is not None for o in objs)
    if not has_usage:
        why = "no usage statistics (dbsight reads them on PostgreSQL only, and not with --no-stats)"
        out.update(dict.fromkeys(USAGE_RULES, why))
    elif schema.stats_days is not None and schema.stats_days < th.min_stats_days:
        why = (f"usage statistics cover only {schema.stats_days:g} days "
               f"(need {th.min_stats_days}, see min-stats-days)")
        out.update(dict.fromkeys(USAGE_RULES, why))
    if not schema.views_included:
        why = "views were not read (--no-views or an old snapshot)"
        out.setdefault("unread-materialized-view", why)
        if schema.dialect == "postgresql":  # the only dialect whose materialized views dbsight reads
            out.setdefault("matview-without-unique-index", why)
    if all(t.row_count is None for t in schema.tables):
        out["empty-table"] = "no row counts (tables never analyzed, or read with --no-stats)"
    return out


def analyze(schema: Schema, rules: list[Rule] | None = None, ignore: Iterable[str | Ignore] = (),
            thresholds: Thresholds | None = None, baseline: Baseline | None = None,
            exclude: Iterable[str] = ()) -> Report:
    """Build the relationship graph and run every rule.

    ``ignore`` takes rule names (as ``--ignore`` does) or :class:`Ignore` entries; the
    findings they hide end up in ``Report.ignored`` instead of ``Report.findings``.
    Findings in ``baseline`` end up in ``Report.accepted``, unless they got worse.
    Baseline entries and ignore ids that match nothing end up in ``Report.stale``;
    ``exclude`` (the -x globs) tells a fixed finding from one on a table left out."""
    declared = declared_edges(schema)
    # Drop FKs pointing outside the analyzed set (e.g. excluded tables or other schemas).
    known = {t.id for t in schema.tables}
    declared = [e for e in declared if e.target in known]
    edges = declared + inferred_edges(schema, declared) + view_edges(schema)

    ctx = Context(schema, edges, thresholds)
    every = rules is None or len(rules) == len(RULES)
    rules = rules or RULES
    produced = [f for rule in rules for f in rule(ctx)]
    if schema.dialect == "sqlite":
        for f in produced:
            if f.suggestion and re.search(r"ADD PRIMARY KEY|ADD COLUMN[^;\n]*PRIMARY KEY|ADD CONSTRAINT|ALTER COLUMN", f.suggestion):
                f.suggestion = "-- SQLite: apply by recreating the table (sqlite.org/lang_altertable.html)\n" + f.suggestion

    order = {s: i for i, s in enumerate(SEVERITIES)}
    produced.sort(key=lambda f: (order[f.severity], f.rule, f.table or ""))
    assign_ids(produced)  # before ignoring: [[ignore]] may name findings by id
    report_not_checked = not_checked(schema, thresholds)
    stale: list[StaleEntry] = []

    ignores, missing_ids = _resolve_ids([i if isinstance(i, Ignore) else Ignore(i) for i in ignore], produced)
    findings: list[Finding] = []
    ignored: list[IgnoredFinding] = []
    for f in produced:
        hit = next((i for i in ignores if i.matches(f)), None)
        if hit:
            ignored.append(IgnoredFinding(f, hit.source, hit.reason))
        else:
            findings.append(f)
    # An id says nothing about its rule, so it's only stale for sure when every rule ran.
    # Usage rules never produce findings off PostgreSQL: no id can name one there.
    skipped = sorted(r for r in report_not_checked if schema.dialect == "postgresql" or r not in USAGE_RULES)
    unsure = "" if every and not skipped else (
        "some rules weren't checked: " + ", ".join(skipped) if skipped else "not every rule ran")
    for ig, i in missing_ids:
        stale.append(StaleEntry("ignore", i, ig.source, reason=ig.reason, checked=not unsure,
                                **({"why": unsure} if unsure else {})))

    accepted: list[AcceptedFinding] = []
    if baseline is not None:
        findings, accepted, leftover = apply_baseline(baseline, findings)
        # An entry whose finding an ignore hides isn't stale: the finding is still there.
        _, leftover = Baseline(leftover).match([i.finding for i in ignored])
        ran = {rule_name(r) for r in rules}
        for e in leftover:
            why = _unchecked(e, schema, ran, report_not_checked, list(exclude))
            stale.append(StaleEntry("baseline", e.id, baseline.label, e.rule, e.table, e.subject, e.reason,
                                    e.severity, checked=why is None, **({"why": why} if why else {})))
    return Report(
        schema=schema,
        edges=edges,
        findings=findings,
        components=connected_components(ctx.tables, ctx.declared),
        degree=ctx.degree,
        ignored=ignored,
        not_checked=report_not_checked,
        accepted=accepted,
        stale=stale,
        baseline=baseline.label if baseline is not None else None,
    )


def apply_baseline(baseline: Baseline, findings: list[Finding]
                   ) -> tuple[list[Finding], list[AcceptedFinding], list[BaselineEntry]]:
    """Split findings into (still counted, accepted, entries that matched nothing). A
    finding more severe than its entry stays counted, marked with ``baseline_severity``."""
    matched, leftover = baseline.match(findings)
    kept: list[Finding] = []
    accepted: list[AcceptedFinding] = []
    for n, f in enumerate(findings):
        e = matched.get(n)
        if e is None:
            kept.append(f)
        elif SEVERITIES.index(f.severity) < SEVERITIES.index(e.severity):
            f.baseline_severity = e.severity
            note = f"was {e.severity} in the baseline"
            f.facts = f"{f.facts}; {note}" if f.facts else note
            kept.append(f)
        else:
            accepted.append(AcceptedFinding(f, e.reason))
    return kept, accepted, leftover


def _resolve_ids(ignores: list[Ignore], findings: list[Finding]) -> tuple[list[Ignore], list[tuple[Ignore, str]]]:
    """Turn each ignore id into the full id it names. An id may be a prefix: ids grow
    longer when two keys clash, and the longer id starts with the shorter one."""
    have = {f.id for f in findings if f.id}
    out: list[Ignore] = []
    missing: list[tuple[Ignore, str]] = []
    for ig in ignores:
        if ig.ids is None:
            out.append(ig)
            continue
        full = []
        for i in ig.ids:
            if i in have:
                full.append(i)
                continue
            longer = sorted(x for x in have if x.startswith(i))
            if len(longer) == 1:
                full.append(longer[0])
            elif longer:
                raise IgnoreError(f"[[ignore]] id {i} ({ig.source}) now matches {len(longer)} findings: "
                                  f"{', '.join(longer)}. Use the longer id of the one you mean.")
            else:
                missing.append((ig, i))
        out.append(replace(ig, ids=full))
    return out, missing


def _unchecked(e: BaselineEntry, schema: Schema, ran: set[str], not_run: dict[str, str],
               exclude: list[str]) -> str | None:
    """Why this run can't say an entry is stale, or None if it can."""
    if e.rule not in ran:
        return "its rule didn't run here"
    if e.rule in not_run:
        return f"its rule wasn't checked: {not_run[e.rule]}"
    if e.table:
        names = (e.table, e.table.rsplit(".", 1)[-1])
        if any(fnmatch.fnmatchcase(n, p) for n in names for p in exclude):
            return "its table is excluded (-x / exclude)"
        objs = [t.id for t in schema.tables] + [v.id for v in schema.views]
        if e.table not in objs:
            def qual(name: str) -> str:
                return name.rsplit(".", 1)[0] if "." in name else ""
            if qual(e.table) not in {qual(o) for o in objs}:
                return "its table's schema wasn't read"
    return None
