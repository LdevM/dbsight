"""Database-agnostic schema model.

Everything dbsight does (analysis, rendering, exporting) works on these plain
dataclasses, so it never needs a live connection after introspection. A schema
can be saved to JSON and loaded back, which makes snapshots, CI checks and
tests trivial.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class Column:
    name: str
    type: str
    nullable: bool = True
    primary_key: bool = False
    default: str | None = None
    comment: str | None = None


@dataclass
class ForeignKey:
    name: str | None
    columns: list[str]
    ref_table: str  # fully qualified id ("schema.table" or "table")
    ref_columns: list[str]
    on_delete: str | None = None
    on_update: str | None = None


@dataclass
class Index:
    name: str | None
    columns: list[str]  # expression parts are kept as "(expr)"
    unique: bool = False
    where: str | None = None  # predicate of a partial index
    method: str | None = None  # access method when not the default (gin, gist, hash, brin...)
    include: list[str] = field(default_factory=list)  # covering (INCLUDE) columns
    # Index scans since the statistics were last reset (PostgreSQL only). None when
    # unknown, for constraint indexes and for indexes attached to a partitioned index.
    scans: int | None = None
    # Size on disk in bytes. None when unknown (no statistics or no permission to read them).
    size_bytes: int | None = None
    # ISO timestamp of the last scan (PostgreSQL 16+). None on older servers,
    # when unknown, or when the index was never scanned.
    last_scan: str | None = None

    @property
    def is_plain_btree(self) -> bool:
        return self.method in (None, "btree")


@dataclass
class Table:
    name: str
    schema: str | None = None
    columns: list[Column] = field(default_factory=list)
    primary_key: list[str] = field(default_factory=list)
    foreign_keys: list[ForeignKey] = field(default_factory=list)
    indexes: list[Index] = field(default_factory=list)
    row_count: int | None = None
    # Reads + writes since the database's statistics were last reset (PostgreSQL only).
    activity: int | None = None
    # The reads part of ``activity``: sequential + index scans (PostgreSQL only).
    reads: int | None = None
    # ISO timestamp of the last read, seq or index scan (PostgreSQL 16+). None on
    # older servers, when unknown, or when the table was never read.
    last_read: str | None = None
    comment: str | None = None
    # Size on disk in bytes: everything (data, indexes, TOAST) and the indexes alone.
    total_bytes: int | None = None
    index_bytes: int | None = None
    partitioned: bool = False  # PostgreSQL: DROP INDEX CONCURRENTLY is not supported

    @property
    def id(self) -> str:
        return f"{self.schema}.{self.name}" if self.schema else self.name

    def column(self, name: str) -> Column | None:
        for col in self.columns:
            if col.name == name:
                return col
        return None


@dataclass
class View:
    """A view or a materialized view. Kept apart from :class:`Table` so that table
    rules (primary keys, foreign key indexes...) never apply to views."""

    name: str
    schema: str | None = None
    materialized: bool = False
    columns: list[Column] = field(default_factory=list)
    definition: str | None = None  # the SELECT, as the database returns it
    # Ids of the tables and views it reads directly (same format as Table.id). Ids that
    # aren't in the schema (other schemas, excluded tables) are external dependencies.
    depends_on: list[str] = field(default_factory=list)
    comment: str | None = None
    # Materialized views only: they hold data, so they have indexes, rows and a size.
    indexes: list[Index] = field(default_factory=list)
    row_count: int | None = None
    reads: int | None = None  # sequential + index scans since the statistics were reset
    total_bytes: int | None = None
    index_bytes: int | None = None

    @property
    def id(self) -> str:
        return f"{self.schema}.{self.name}" if self.schema else self.name

    @property
    def kind(self) -> str:
        return "materialized view" if self.materialized else "view"


@dataclass
class Schema:
    tables: list[Table] = field(default_factory=list)
    dialect: str = "unknown"
    database: str | None = None
    # Days between the last statistics reset and introspection (PostgreSQL only).
    # None when unknown or when the statistics were never reset.
    stats_days: float | None = None
    # Things introspection couldn't collect and why (e.g. a missing permission), for the user.
    notes: list[str] = field(default_factory=list)
    views: list[View] = field(default_factory=list)
    # Whether views were read at all: False for snapshots made before dbsight read views
    # and with --no-views, so a diff doesn't report every view as added.
    views_included: bool = False

    def table(self, table_id: str) -> Table | None:
        for t in self.tables:
            if t.id == table_id:
                return t
        return None

    def view(self, view_id: str) -> View | None:
        for v in self.views:
            if v.id == view_id:
                return v
        return None

    def to_dict(self) -> dict[str, Any]:
        return {"format": "dbsight-schema", "version": 1, **asdict(self)}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Schema:
        tables = []
        for t in data.get("tables", []):
            tables.append(
                Table(
                    name=t["name"],
                    schema=t.get("schema"),
                    columns=[Column(**c) for c in t.get("columns", [])],
                    primary_key=list(t.get("primary_key", [])),
                    foreign_keys=[ForeignKey(**fk) for fk in t.get("foreign_keys", [])],
                    indexes=[Index(**ix) for ix in t.get("indexes", [])],
                    row_count=t.get("row_count"),
                    activity=t.get("activity"),
                    reads=t.get("reads"),
                    last_read=t.get("last_read"),
                    comment=t.get("comment"),
                    total_bytes=t.get("total_bytes"),
                    index_bytes=t.get("index_bytes"),
                    partitioned=t.get("partitioned", False),
                )
            )
        return cls(
            tables=tables,
            dialect=data.get("dialect", "unknown"),
            database=data.get("database"),
            stats_days=data.get("stats_days"),
            notes=list(data.get("notes", [])),
            views=[
                View(
                    **{k: v for k, v in d.items() if k not in ("columns", "indexes")},
                    columns=[Column(**c) for c in d.get("columns", [])],
                    indexes=[Index(**ix) for ix in d.get("indexes", [])],
                )
                for d in data.get("views", [])
            ],
            views_included=bool(data.get("views_included", False)),
        )
