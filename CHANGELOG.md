# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.5.0] - 2027-01-01

### Added

- `Dockerfile` with the PostgreSQL and MySQL drivers, to run dbsight without a local Python (#12).
  Thanks @Beehtrix (#42, #43).

### Changed

- `matview-without-unique-index` skips materialized views that nobody reads: `unread-materialized-view` already
  suggests dropping them, so an index to refresh them would contradict it (#39). Thanks @Beehtrix (#40).
- `unused-index` skips tables under 50 rows, where the planner reads the whole table instead of using an index. The
  limit is the new `tiny-table-rows` threshold. Tables without a row count and indexes of 1 MB or more (bloat) are
  still reported (#26).
  Thanks @Beehtrix (#41).
- `fk-without-index` names the partial index that starts with the foreign key's columns and says why it can't serve
  the constraint check. When that index was never used, the fix creates the full index and suggests dropping the
  partial one (commented out), instead of a separate `unused-index` finding that seemed to say the opposite (#25).

### Fixed

- `-x` / `exclude` also applies to JSON snapshots in `html`, `report` and `export`, which still listed the excluded
  tables and views and reported findings on them. Thanks @jbowra (#48).
- PostgreSQL partitioned tables: reads, writes and index scans are added up across the partitions, so a busy parent is no
  longer reported as `unread-table`. `unused-index` reports the parent's index once, not the partitions' copies, which
  can't be dropped on their own, and suggests a plain `DROP INDEX`: PostgreSQL has no `CONCURRENTLY` for partitioned
  indexes. Thanks @qwq1231608 (#49, closes #11).

## [0.4.0] - 2026-12-13

### Added

- Read-only enforced: on PostgreSQL every transaction starts with `SET TRANSACTION READ ONLY` (survives connection
  poolers such as Supavisor and PgBouncer, which drop `default_transaction_read_only`), MySQL/MariaDB sessions are
  `READ ONLY` (the per-transaction form doesn't stop DDL there), SQLite runs with `PRAGMA query_only`. dbsight checks
  it once per run and stops if the connection isn't read-only. Other databases rely on the user's permissions (#30).
- `matview-without-unique-index` rule: materialized views without a plain, non-partial unique index can't
  use `REFRESH MATERIALIZED VIEW CONCURRENTLY`, so every refresh blocks readers with an `ACCESS EXCLUSIVE` lock.
  Thanks @flaviomartil (#15).
- PostgreSQL 16+: collect `last_idx_scan` / `last_seq_scan`. Table details show the date a table was last read
  and when an index was last scanned (relative age in the tooltip).
  Older servers and old snapshots keep working (`Index.last_scan` / `Table.last_read` are optional).
  Thanks @flaviomartil (#16).

### Changed

- `no-primary-key` suggestions are runnable SQL instead of an `ADD PRIMARY KEY (<column>)` placeholder: a unique
  NOT NULL column set when there is one (`ADD PRIMARY KEY (cols)`), else a NOT NULL `id` column (a nullable `id` is
  made NOT NULL first), else a new surrogate `id` column (`GENERATED ALWAYS AS IDENTITY` on PostgreSQL,
  `AUTO_INCREMENT` on MySQL), with comments to check a natural key for duplicates first and, on PostgreSQL, that
  adding an identity column rewrites the table under an `ACCESS EXCLUSIVE` lock. Thanks @flaviomartil (#35).

### Fixed

- A `sqlite:///` URL pointing to a missing file is an error ("SQLite database file not found") instead of silently
  creating an empty database and reporting 0 tables.

## [0.3.0] - 2026-12-12

### Added

- Live demo on GitHub Pages (https://ldevm.github.io/dbsight/), rebuilt on every release by `.github/workflows/pages.yml`.
- Reports that scale to big schemas. In text and Markdown, a rule that fires 2+ times at a severity is folded
  into one block: without `-v` one line plus the list of tables; with `-v` the explanation once, then one SQL script to
  copy where each fix ends with what is specific to it as a comment (findings without a fix are listed with
  it instead; a comment all fixes share is said once).
  `--no-fold` brings back one entry per finding.
- A "start here" list at the top of `report`: the 5 fixes to make first, as a suggestion (worst severity,
  then findings with a SQL fix, then the biggest tables by size, rows and reads). Info findings and fixes that
  drop something are left out, at most 2 per rule. `--top N` changes the size, `--top 0` hides it.
- `report --group-by severity|rule|table`. By table, the rules are explained once at the end; findings about
  several tables (`circular-dependency`, `isolated-cluster`) get their own group.
- `--explain RULE` (repeatable, comma separated, `all` = `-v`) explains and shows the SQL fix of some rules only.
- `--min-severity SEVERITY` hides less severe findings from text and Markdown; a `Hidden:` line still counts
  them, and `--fail-on` still sees them.
- `[report]` section in `dbsight.toml` (`group-by`, `top`, `explain`, `min-severity`, `fold`), validated like
  the rest of the file; the command line wins.
- `dbsight diff` folds new and resolved findings the same way (Markdown keeps one collapsed block per rule, so
  PR comments stay short) and takes `--explain`, `--min-severity` and `--fold/--no-fold`.
- The HTML issues sidebar groups findings by severity (default), rule or table, in collapsible groups that
  remember whether they are open. A rule that fires 2+ times in a severity is one group with its explanation as
  the tooltip; ◎ highlights every table of a group.
- Findings have a short `subject` (e.g. `orders(user_id)`) and `facts` (what only this finding says, e.g.
  `~9,000 rows`), and each rule a generic text (`RULE_DOCS`). JSON reports and diffs add a `rules` map with
  the text of the rules that fired; otherwise JSON is unchanged and ignores the layout options.
- `dbsight context [URL]`: compact Markdown about the database for AI assistants (Claude, Cursor, ChatGPT…),
  to stdout or `-o FILE`, from a live database or a snapshot, honoring the config, `-s`, `-x` and `--ignore`.
  Caveats first (statistics age or unknown, estimated row counts, rules not checked and why, rules checked with
  nothing found, introspection notes, what was excluded, ignored or left out, what dbsight can't see), then one
  line per table (columns, types, NOT NULL, keys, foreign and inferred relations, indexes, rows, size, reads),
  views with what they read, and the findings by rule with their ids and SQL fixes as one annotated script.
  `--focus GLOB` + `--depth N` send only part of the database (neighbours in both directions, views reading
  them, the rest named and its findings counted); `--full` adds defaults, column comments, `ON DELETE`, index
  names and scans, and view SQL; `--max-tokens N` drops detail step by step (SQL, info findings, explanations,
  types, then columns of the least used tables) and never drops a table. Never includes the connection URL,
  credentials or row values. On a 120-table production database: ~17k tokens, against ~160k for the JSON.
- `[context]` section in `dbsight.toml` (`depth`, `full`, `max-tokens`), validated like the rest of the file.
- Stable finding ids (`F-mpqt2`): a hash of the rule, the table and the subject, so they stay the same between
  runs, snapshots and live reads, and when statistics or unrelated tables change. Shown in `report` and `diff`
  (text and Markdown) wherever a finding has its own line, at the end of each fix in `-v` scripts, and as `id` in
  JSON findings and ignored findings.
- JSON reports have `not_checked`: the rules that couldn't run on this schema and why (no usage statistics,
  statistics younger than `min-stats-days`, views not read, no row counts).
- `[[ignore]]` entries can name findings by id: `id = "F-mpqt2"` or `ids = [...]`, with a required `reason`
  (and no `rule`/`tables`). Only that finding is hidden, a new problem on the same table still shows up. An id may
  be the short form of an id that grew longer after a clash; an id that now matches two findings is an error.
- `dbsight baseline [URL]`: writes every current finding to `dbsight-baseline.json` (`-o FILE`, or `baseline` in
  the config) to commit. One entry per finding (id, rule, severity, table, subject, optional hand-written
  `reason`), sorted, without statistics or dates: the same file from two runs and from a snapshot or the live
  database. Running it again adds new findings and keeps reasons; `--prune` removes stale entries.
- `--baseline FILE` / `--no-baseline` for `report`, `diff`, `context`, `html` and `export`, and `baseline = "..."`
  in `dbsight.toml` (relative to the file). Findings in the baseline are matched by rule, table and subject (not
  by id alone) and listed as accepted known debt: `Accepted: N findings …` in text, a folded section in Markdown,
  `accepted` in JSON, an "Accepted" group in the HTML, a line with ids and reasons in `dbsight context`.
  `--fail-on` doesn't count them; a finding that got more severe than its entry counts again, marked
  `was low in the baseline`. `dbsight diff` lists new findings the baseline accepts as accepted, not new.
- Stale entries: baseline entries and `[[ignore]]` ids that no longer match any finding are reported (text,
  Markdown, JSON `stale`, HTML, a warning on stderr for `html`, `context` and `export`). Entries a run can't
  check (rule not run or without statistics, table excluded with `-x`, schema not read) are never called stale.
  `report --fail-on-stale` / `fail-on-stale = true` exits with 1 when there are stale entries.
- HTML: finding ids in the details, a **Copy [[ignore]]** button on each finding, and accepted and ignored
  findings listed greyed in the table's details.

## [0.2.0] - 2026-12-11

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
- Project config: `dbsight.toml`, or `[tool.dbsight]` in `pyproject.toml`, found from the current directory
  up (`--config PATH` names one, `--no-config` skips it). It sets defaults for `-s`, `-x`, `--no-views`,
  `--no-stats`, `--fail-on` and `diff --with-stats`, the rule thresholds (`wide-table-columns`,
  `hub-min-degree`, `min-stats-days`, `small-table-rows`, `isolated-cluster-min-tables`) and `[[ignore]]`
  entries that hide a rule everywhere or on tables matching globs, with an optional `reason`. The command
  line always wins (`-s`/`--fail-on` replace, `-x`/`--ignore` add). Unknown keys, unknown rules and wrong
  types are errors that name the file and key and suggest the closest valid name.
- Ignored findings are never silent: text (`-v` lists them with the reason), Markdown, JSON (`ignored`),
  the HTML ("Ignored by configuration", greyed out) and `dbsight diff` (new findings an ignore hid) say
  what was hidden, by the config file or by `--ignore`, and which config file was used.
- `dbsight init` writes a starter `dbsight.toml` with every option commented out.
- New dependency on Python 3.10 only: `tomli` (3.11+ uses the standard library's `tomllib`).

### Changed

- A table that a view reads is no longer reported by `orphan-table` nor counted as an orphan.
- Findings hidden with `--ignore` are listed as ignored instead of vanishing.
- Python API: the module constants `WIDE_TABLE_COLUMNS`, `HUB_MIN_DEGREE`, `SMALL_TABLE_ROWS` and
  `MIN_STATS_DAYS` became fields of `analysis.Thresholds` (`analyze(schema, thresholds=...)`); `analyze` and
  `diff` take `Ignore` entries besides rule names, and the hidden findings land in `Report.ignored`.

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
