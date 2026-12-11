# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Fixed

- Partial (`WHERE`), expression, `INCLUDE` and non-btree indexes no longer cause false "redundant index"
  findings, and partial indexes no longer count as covering a foreign key (unless they only exclude `NULL`s).
- An empty table that is actively used (PostgreSQL activity counters) is no longer reported as dead.
- PostgreSQL row counts fall back to `n_live_tup` only when it's positive (it reads 0 after a stats reset).

### Changed

- Reflection uses SQLAlchemy's batched `get_multi_*` methods: ~20x faster on remote databases.
- `fk-without-index` is `low` on tables with fewer than 1,000 rows.
- Table details show reads/writes since the last statistics reset (PostgreSQL).

## [0.1.0] - 2026-12-10

### Added

- `dbgraph html`: self-contained interactive graph of the database (search, filters, layouts, table details, PNG export, deep links).
- `dbgraph report`: findings as text, Markdown or JSON, with `--fail-on` for CI.
- `dbgraph export`: Mermaid, Graphviz DOT, JSON report and schema snapshots.
- `dbgraph demo`: sample e-commerce database with planted problems.
- 11 analysis rules: no-primary-key, orphan-table, fk-without-index, inferred-relation, fk-type-mismatch,
  redundant-index, circular-dependency, isolated-cluster, hub-table, wide-table, empty-table.
- Introspection through SQLAlchemy; CI tests on SQLite, PostgreSQL and MySQL.
