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
    # unknown, and for indexes that back a constraint (they can't be dropped anyway).
    scans: int | None = None
    # Size on disk in bytes. None when unknown (no statistics or no permission to read them).
    size_bytes: int | None = None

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
    comment: str | None = None
    # Size on disk in bytes: everything (data, indexes, TOAST) and the indexes alone.
    total_bytes: int | None = None
    index_bytes: int | None = None

    @property
    def id(self) -> str:
        return f"{self.schema}.{self.name}" if self.schema else self.name

    def column(self, name: str) -> Column | None:
        for col in self.columns:
            if col.name == name:
                return col
        return None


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

    def table(self, table_id: str) -> Table | None:
        for t in self.tables:
            if t.id == table_id:
                return t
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
                    comment=t.get("comment"),
                    total_bytes=t.get("total_bytes"),
                    index_bytes=t.get("index_bytes"),
                )
            )
        return cls(
            tables=tables,
            dialect=data.get("dialect", "unknown"),
            database=data.get("database"),
            stats_days=data.get("stats_days"),
            notes=list(data.get("notes", [])),
        )
