# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- `unused-index` rule (PostgreSQL): indexes never scanned since the statistics were last reset
  (`pg_stat_user_indexes`), with a `DROP INDEX CONCURRENTLY` fix. Constraint indexes, the only index of a
  foreign key and redundant indexes are skipped.
- `unread-table` rule (PostgreSQL): tables with rows or writes but no reads since the statistics were last reset.
- Both rules stay quiet while the statistics are less than 7 days old.
- Snapshots record index scans (`Index.scans`), table reads (`Table.reads`) and the statistics age
  (`Schema.stats_days`); the table details in the HTML show reads, rows written and scans per index.
- Sizes on disk for tables and indexes (`Table.total_bytes`, `Table.index_bytes`, `Index.size_bytes`):
  `pg_total_relation_size` / `pg_indexes_size` / `pg_relation_size` on PostgreSQL (partitioned tables add up
  their partitions), `information_schema.TABLES` and `mysql.innodb_index_stats` on MySQL, `dbstat` on SQLite.
  Shown in the table details, the table list (new "size" sort) and the findings of `unused-index`,
  `redundant-index` ("dropping it frees ~X") and `unread-table`.
- HTML: "Size" selector to size the graph nodes by connections (default), disk size or rows (log scale).
- When something can't be collected (no `SELECT` on `mysql.innodb_index_stats`, SQLite without `dbstat`),
  dbsight prints a `note:` explaining why (`Schema.notes`, also shown at the bottom of the HTML sidebar).
- `dbsight diff OLD [NEW]`: compares two schemas (snapshot, URL or SQLite file, in any combination) and
  lists tables, columns (type, nullable, default), primary keys, foreign keys and indexes added, removed
  or changed, plus the findings the change introduced or resolved. Text, Markdown (for PR comments) and
  JSON output; `--fail-on SEVERITY` counts only new findings. Foreign keys and indexes are matched by
  definition, so renames show up as renames. Statistics-based rules are left out unless `--with-stats`.
- Views and materialized views (`Schema.views`, `View`) as graph nodes: purple hexagons (double border
  for materialized views) with dotted arrows to the tables and views they read directly. Dependencies come
  from `pg_depend` on PostgreSQL and `information_schema.VIEW_TABLE_USAGE` on MySQL 8.0.13+; on SQLite each
  view is compiled in an in-memory copy of the schema to see what it reads. The details show the SQL
  definition, what the view reads and which views read it (tables list their views too); materialized
  views also show indexes, rows, size on disk and reads. New "Views" filter in the HTML.
- `--no-views` option to leave views out. `--exclude` globs apply to views too.
- Views in snapshots (`views`, `views_included`; older snapshots still load), in the Mermaid and DOT exports
  and in `dbsight diff` (view added, removed, definition or kind changed; `-v` shows the definition diff).
- `unread-materialized-view` rule (PostgreSQL, info): materialized views never read since the statistics
  were last reset, with the same 7-day minimum. Skipped when another view reads them.

### Changed

- A table that a view reads is no longer reported by `orphan-table` nor counted as an orphan.

## [0.1.0] - 2026-12-10

First release on PyPI.

### Added

- `dbsight html`: self-contained interactive graph of the database (search, filters, layouts, table details,
  PNG export, deep links). On PostgreSQL, table details show reads/writes since the last statistics reset.
- `dbsight report`: findings as text, Markdown or JSON, with `--fail-on` for CI.
- `dbsight export`: Mermaid, Graphviz DOT, JSON report and schema snapshots.
- `dbsight demo`: sample e-commerce database with planted problems.
- 11 analysis rules: no-primary-key, orphan-table, fk-without-index, inferred-relation, fk-type-mismatch,
  redundant-index, circular-dependency, isolated-cluster, hub-table, wide-table, empty-table.
  - Partial (`WHERE`), expression, `INCLUDE` and non-btree indexes are handled without false "redundant index"
    findings; a partial index only covers a foreign key when it just excludes `NULL`s.
  - Empty tables that are actively used (PostgreSQL activity counters) are not reported as dead.
  - `fk-without-index` is `low` on tables with fewer than 1,000 rows.
- Introspection through SQLAlchemy's batched reflection; CI tests on SQLite, PostgreSQL and MySQL.

### Notes

- The project was briefly published on GitHub as **dbgraph**. It was renamed because that name is taken on
  PyPI by an unrelated project; schema snapshots exported under the old name still load.
