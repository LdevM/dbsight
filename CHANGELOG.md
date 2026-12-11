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
