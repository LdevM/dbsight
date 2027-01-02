<div align="center">

# dbsight

**See your whole database as a graph, and find what to optimize.**

Relationships, orphan tables, missing indexes, undeclared foreign keys and more,<br>
in one interactive page generated from a single command.

[![CI](https://github.com/LdevM/dbsight/actions/workflows/ci.yml/badge.svg)](https://github.com/LdevM/dbsight/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](https://github.com/LdevM/dbsight/blob/main/LICENSE)
[![PyPI](https://img.shields.io/pypi/v/dbsight)](https://pypi.org/project/dbsight/)
![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![Databases](https://img.shields.io/badge/tested%20on-PostgreSQL%20%C2%B7%20MySQL%20%C2%B7%20SQLite-success)

**[▶ Live demo](https://ldevm.github.io/dbsight/)** · [Português](https://github.com/LdevM/dbsight/blob/main/README.pt-BR.md) · [Quick start](#quick-start) · [What it checks](#what-dbsight-checks) · [Contributing](https://github.com/LdevM/dbsight/blob/main/CONTRIBUTING.md)

<a href="https://ldevm.github.io/dbsight/"><img src="https://raw.githubusercontent.com/LdevM/dbsight/main/docs/images/overview.png" alt="dbsight showing an e-commerce database as a graph, with orphan tables highlighted in red and a list of issues in the sidebar" width="100%"></a>

</div>

## Why

Databases grow by accretion. After a few years nobody knows which tables are
still used, which relations were never declared, or why that `JOIN` got slow.
ER diagram tools draw boxes; **dbsight also tells you what's wrong with them**:

- **Tables that are left hanging**: no foreign key in or out, often dead code from an old feature.
- **Relations that exist only by name**: `wishlists.user_id` with no constraint behind it.
- **Foreign keys without an index**: the classic cause of slow joins and locking on deletes.
- **Islands and cycles**: groups of tables disconnected from the rest, circular references.
- **Structural smells**: tables without a primary key, redundant indexes, type mismatches across a relationship.

Every finding comes with an explanation and, when possible, the SQL to fix it.

## Features

- 🕸️ **Interactive graph**: zoom, search, filter, several layouts. Click a table to see its columns, indexes, relations and issues.
- 📏 **Sizes on disk**: table and index sizes in the details, nodes sized by disk size if you want, and findings that say how much space a fix frees.
- 🔍 **15 analysis rules** focused on performance and integrity ([full list](#what-dbsight-checks)).
- 🪟 **Views and materialized views** as their own nodes, linked to the tables and views they read (from the database's catalog, never guessed), with their SQL definition in the details.
- 🧠 **Inferred relations**: finds `<thing>_id` columns that point at a `<things>` table without a foreign key, and draws them as dashed lines.
- 📄 **Single self-contained HTML file**: works offline, no server, easy to attach to a ticket or PR.
- 📚 **Reports that scale**: on a big schema a rule that fires 40 times is one block (the explanation once, the list, one SQL script), with a "start here" list of the first fixes, `--group-by rule|table`, `--explain RULE` and `--min-severity`. See [The terminal report](#the-terminal-report).
- 🧾 **Context for AI assistants**: `dbsight context` prints compact Markdown to paste into Claude, Cursor or ChatGPT: every table on one line, the findings with stable ids and SQL fixes, and the caveats that keep the assistant from guessing. See [Context for AI assistants](#context-for-ai-assistants).
- 🤖 **CI-ready**: `dbsight report --fail-on high` fails the build when someone adds a table without a primary key. On an existing database, a [baseline](#accepting-existing-findings-baseline) accepts today's findings as known debt, so CI only fails on new ones.
- ⚙️ **Project config**: thresholds, ignored rules (everywhere, per table or one finding by id) and default options in `dbsight.toml` or `pyproject.toml`; reports always list what was ignored. See [Configuration](#configuration-dbsighttoml).
- 🔀 **Schema diff**: `dbsight diff` shows what a migration added, removed or changed, and which findings it introduced or resolved, as text, a Markdown PR comment or JSON.
- 🔁 **Exports**: Mermaid (renders on GitHub), Graphviz DOT, JSON, Markdown.
- 🔒 **Read-only, enforced**: reads catalog metadata only, in read-only transactions. Your data is never read (except the optional row count on SQLite) and never leaves your machine.
- 🗄️ **Any database SQLAlchemy supports**: tested in CI on PostgreSQL, MySQL and SQLite; SQL Server, Oracle, MariaDB and others should work through their SQLAlchemy dialects (reports welcome!).

## Docker

No local Python needed:

```bash
docker build -t dbsight https://github.com/LdevM/dbsight.git
docker run --rm -v "$PWD:/out" dbsight html "$DATABASE_URL" -o /out/dbsight.html
```

The image is built from `python:3.13-slim` with the `all` extra, so PostgreSQL and MySQL work out of the box. SQL Server is left out on purpose: `pyodbc` needs the Microsoft ODBC libraries, which would add about 200 MB.

On Linux with Docker, add `--user "$(id -u):$(id -g)"` to `docker run`, or the report will be owned by root. Inside the container, `localhost` is the container itself: for a database on your machine, use `--network host` on Linux or the host `host.docker.internal` on Docker Desktop.

## Quick start

Just looking? Open the **[live demo](https://ldevm.github.io/dbsight/)**: the page `dbsight demo` generates, in your browser, nothing to install.

```bash
pipx install dbsight          # or: pip install dbsight

dbsight demo        # opens the graph of a sample e-commerce database
```

Then point it at your own database:

```bash
dbsight html postgresql://user:password@localhost:5432/mydb --open
```

> You need the driver for your database: `pip install "dbsight[postgres]"`, `"dbsight[mysql]"`
> or install the driver yourself (`psycopg`, `pymysql`, `pyodbc`, `oracledb`...). SQLite works out of the box.

## Usage

### Connecting

dbsight accepts any [SQLAlchemy URL](https://docs.sqlalchemy.org/en/20/core/engines.html#database-urls),
a path to a SQLite file, or a JSON snapshot created by dbsight itself.

| Database | Example |
|---|---|
| PostgreSQL | `postgresql+psycopg://user:pass@host:5432/dbname` |
| MySQL / MariaDB | `mysql+pymysql://user:pass@host:3306/dbname` |
| SQLite | `./app.db` or `sqlite:///path/to/app.db` |
| SQL Server | `mssql+pyodbc://user:pass@host/dbname?driver=ODBC+Driver+18+for+SQL+Server` |
| Oracle | `oracle+oracledb://user:pass@host:1521/?service_name=XEPDB1` |
| Snapshot | `schema.json` (from `dbsight export ... -f schema`) |

To keep passwords out of your shell history, leave the URL out and set `DATABASE_URL` instead:

```bash
export DATABASE_URL=postgresql://readonly@db.internal/shop
dbsight html --open
```

### Commands

| Command | What it does |
|---|---|
| `dbsight html [URL]` | Generates the interactive graph (`dbsight.html` by default). `--open` opens it in the browser. |
| `dbsight report [URL]` | Prints the findings. `-v` explains each one and shows the SQL fix. `-f markdown\|json` for other formats. `--fail-on SEVERITY` exits with code 1 if there is a finding at that severity or worse (findings accepted in the baseline don't count). `--fail-on-stale` also exits with 1 when a baseline entry or an `[[ignore]]` id no longer matches any finding. Layout options below. |
| `dbsight export [URL]` | `-f mermaid` (ER diagram), `dot` (Graphviz), `json` (full report) or `schema` (snapshot to analyze later without a connection). |
| `dbsight diff OLD [NEW]` | Compares two schemas (snapshot, URL or SQLite file, in any combination; `NEW` defaults to `$DATABASE_URL`): tables, columns, primary keys, foreign keys, indexes and views added, removed or changed, plus the findings the change introduced or resolved. `-f markdown\|json`, `-v`, `--explain`, `--min-severity`, `--no-fold` and `--fail-on SEVERITY` (only *new* findings count). See [Reviewing migrations](#reviewing-migrations-schema-diff). |
| `dbsight context [URL]` | Compact Markdown for AI assistants: schema, findings with stable ids and SQL, and caveats. `-o FILE`, `--focus GLOB`, `--depth N`, `--full`, `--max-tokens N`. See [Context for AI assistants](#context-for-ai-assistants). |
| `dbsight baseline [URL]` | Writes every current finding to `dbsight-baseline.json` (or `-o FILE`, or `baseline` in the config) to commit: reports then list them as accepted known debt and `--fail-on` only counts new ones. Running it again adds new findings and keeps the reasons written in the file; `--prune` removes entries that no longer match. See [Accepting existing findings](#accepting-existing-findings-baseline). |
| `dbsight init` | Writes a starter `dbsight.toml` with every option commented out (`--force` overwrites). See [Configuration](#configuration-dbsighttoml). |
| `dbsight demo` | Builds a sample database with planted problems and opens its graph. |

Options shared by `html`, `report`, `export` and `context` (`diff` takes all but `--no-stats` too):

| Option | Description |
|---|---|
| `-s, --schema NAME` | Schema(s) to read. Repeatable. Default: the connection's default schema (e.g. `public`). |
| `-x, --exclude GLOB` | Skip tables and views by name in live databases and JSON snapshots, e.g. `-x 'django_*' -x 'tmp_*'`. Repeatable. |
| `--ignore RULE` | Don't report a rule, e.g. `--ignore hub-table`. Repeatable. |
| `--no-stats` | Don't collect row counts, usage counters or sizes on disk. |
| `--baseline FILE` | Findings accepted as known debt (written by `dbsight baseline`): listed as accepted, not counted. `--no-baseline` ignores the one named in the config. |
| `--no-views` | Leave views and materialized views out (they are read by default). |
| `--config PATH` | Read options from this file instead of the nearest `dbsight.toml` / `pyproject.toml`. |
| `--no-config` | Ignore any config file. |

Layout of `report` (text and Markdown; JSON always holds every finding). `diff` takes
`--explain`, `--min-severity` and `--fold/--no-fold` too:

| Option | Description |
|---|---|
| `--group-by severity\|rule\|table` | List findings by severity (default), by rule, or by table (rules are then explained once at the end). |
| `--top N` | Size of the "start here" list (default 5, `0` hides it). Shown when the report has more findings than that. |
| `--explain RULE` | Explanation and SQL fix for these rules only, like `-v` for part of the report. Repeatable or comma separated; `all` = `-v`. |
| `--min-severity SEVERITY` | Hide less severe findings. They are still counted (`Hidden: 12 low · 3 info`), and `--fail-on` still sees them. |
| `--no-fold` | List every finding on its own (the old layout) instead of one block per rule that fires 2+ times. |

### Examples

```bash
# Several PostgreSQL schemas, without framework tables
dbsight html postgresql://localhost/erp -s public -s billing -x 'django_*' -x 'auth_*'

# Detailed report with the SQL fixes, saved as Markdown for a PR or wiki
dbsight report mysql+pymysql://root@localhost/shop -f markdown -o db-report.md

# Big schema: only high and medium, by table, with the SQL for missing indexes
dbsight report "$DATABASE_URL" --min-severity medium --group-by table --explain fk-without-index

# Snapshot production once, analyze it anywhere (no connection needed afterwards)
dbsight export "$PROD_READONLY_URL" -f schema -o prod-schema.json
dbsight html prod-schema.json --open

# ER diagram for your docs (GitHub renders Mermaid natively)
dbsight export app.db -f mermaid --no-columns > docs/schema.mmd

# Graphviz
dbsight export app.db -f dot | dot -Tsvg -o schema.svg

# Tables only, without views and materialized views
dbsight html "$DATABASE_URL" --no-views

# Ask an AI assistant about the orders part of a big database
dbsight context "$DATABASE_URL" --focus 'order*' --depth 1 | pbcopy   # xclip -sel clip on Linux

# What did this migration change? (snapshot before, database after)
dbsight export "$DATABASE_URL" -f schema -o before.json
alembic upgrade head   # or your migration tool
dbsight diff before.json "$DATABASE_URL" -v
```

## Configuration (dbsight.toml)

Keep thresholds, ignored findings and default options with your project instead of
repeating flags. `dbsight init` writes a starter file with every option commented out.
dbsight looks for `dbsight.toml`, or a `[tool.dbsight]` section in `pyproject.toml`, from
the current directory up (`dbsight.toml` wins when a folder has both); `--config PATH` names
a file and `--no-config` skips it.

```toml
# dbsight.toml (in pyproject.toml, put the same keys under [tool.dbsight])
schemas = ["public", "billing"]   # like -s
exclude = ["django_*", "tmp_*"]   # like -x
views = true                      # false = --no-views
stats = true                      # false = --no-stats
fail-on = "high"                  # report and diff
baseline = "dbsight-baseline.json"   # like --baseline; relative to this file
fail-on-stale = false             # like --fail-on-stale

[report]                          # layout of text and Markdown reports
group-by = "severity"             # or "rule", "table"
top = 5                           # "start here" list; 0 hides it
explain = ["fk-without-index"]    # like --explain; ["all"] = always -v
min-severity = "low"              # hide info findings (still counted)
fold = true                       # false = --no-fold

[diff]
with-stats = false

[context]                         # dbsight context
depth = 1                         # relation hops around --focus tables
full = false                      # true = --full
max-tokens = 0                    # like --max-tokens; 0 = no limit

[thresholds]
wide-table-columns = 40           # wide-table: more columns than this
hub-min-degree = 8                # hub-table: at least this many relationships
min-stats-days = 7                # unused-index, unread-table: days of counters needed
small-table-rows = 1000           # fk-without-index is low below this many rows
tiny-table-rows = 50              # unused-index skips tables below this many rows
isolated-cluster-min-tables = 2   # isolated-cluster: islands at least this big

[[ignore]]                        # without "tables": the rule is ignored everywhere
rule = "inferred-relation"

[[ignore]]
rule = "no-primary-key"
tables = ["audit_log", "staging.*"]   # globs on the name or schema.name
reason = "append-only log, no primary key by design"

[[ignore]]
rule = "*"                        # every rule, on these tables only
tables = ["legacy_*"]

[[ignore]]                        # exactly one finding, by the id reports print
id = "F-mpqt2"                    # or ids = ["F-mpqt2", "F-7k2mq"]
reason = "kept on purpose: the monthly export reads it"   # required with id
```

- **The command line always wins**: `-s`, `--fail-on`, `--explain` and the other `[report]` and `[context]`
  options replace the file's value; `-x` and `--ignore` add to it. `dbsight demo` never reads a config file.
- **Mistakes are errors, not silence**: an unknown key, a rule that doesn't exist or a value of
  the wrong type stops dbsight with the file, the key and a hint
  (`dbsight.toml: [thresholds] wide-table-colums: unknown key (did you mean wide-table-columns?)`).
- **Ignored isn't forgotten**: every report says what was hidden and why. The terminal prints
  `Ignored: 3 findings hidden by dbsight.toml (2 inferred-relation, 1 no-primary-key)` (`-v` lists
  them with the reason), Markdown adds a folded "Ignored" section, JSON an `ignored` array, the HTML
  a greyed "Ignored by configuration" list under the issues, and `dbsight diff` counts the new
  findings an ignore hid. Findings hidden with `--ignore` are listed the same way.
- **By rule, or by id**: `rule` + `tables` also hides future findings of that rule on those tables; `id`
  hides one finding and nothing else (a new problem on the same table still shows up). Ids stay the same
  between runs, snapshots and live reads; reports, `dbsight context` and the HTML details print them, and the
  HTML has a **Copy [[ignore]]** button on every finding. An id that matches nothing any more (the finding was
  fixed, or its table or columns changed) is reported as stale.
- `dbsight diff` uses the same config for both sides, so a threshold never turns an old finding into a new one.

## The interactive graph

Click any table to open its details: issues with ready-to-copy SQL, columns
(`PK`, `FK`, and `FK?` for inferred), what it references and what references it, and its indexes, with sizes on disk when the
database reports them. Each issue shows its stable id and a **Copy [[ignore]]** button that copies a
`dbsight.toml` entry hiding exactly that finding. Findings accepted in the [baseline](#accepting-existing-findings-baseline)
or ignored by the config are listed apart, greyed, in the sidebar and in the table's details.

<img src="https://raw.githubusercontent.com/LdevM/dbsight/main/docs/images/table-details.png" alt="Details panel for the orders table, listing a missing index, a type mismatch and a redundant index, each with a suggested SQL fix" width="100%">

Dashed amber lines are **inferred relations**: columns that look like foreign
keys but have no constraint. Here, `wishlists` looks orphaned, but its columns
point at `users` and `products`:

<img src="https://raw.githubusercontent.com/LdevM/dbsight/main/docs/images/inferred-relations.png" alt="The wishlists table connected to users and products by dashed lines, with suggestions to add the missing foreign keys" width="100%">

Purple hexagons are **views** (a double border marks a **materialized view**), and dotted purple
arrows point at what each one reads: tables and other views. The details show the view's SQL
definition, what it reads and which views read it; a table's details list the views that read it
too. Materialized views also show their indexes, rows, size on disk and reads (PostgreSQL).

<img src="https://raw.githubusercontent.com/LdevM/dbsight/main/docs/images/views.png" alt="The top_customers view selected: it reads the order_totals view, which reads orders, order_items and users; the details panel shows its SQL definition" width="100%">

Dependencies come from the database's own catalog: `pg_depend` on PostgreSQL and
`information_schema.VIEW_TABLE_USAGE` on MySQL 8.0.13+. SQLite has no such catalog, so dbsight
compiles each view in an in-memory copy of the schema and asks SQLite which tables it reads. Only
direct dependencies are drawn: a view on a view points at that view, not at its tables.

What you can do in it:

- **Search** with <kbd>/</kbd>, close panels with <kbd>Esc</kbd>.
- **Layouts**: force-directed (default, groups clusters), hierarchy, by number of connections, grid.
- **Node size**: by connections (default), size on disk or row count (both on a log scale, so one huge table doesn't flatten the rest).
- **Filters**: show/hide inferred relations, orphan tables and views, or only tables with issues.
- **Click an issue** in the sidebar to highlight every table it involves.
- **Issues grouped** by severity (default), rule or table, in collapsible groups. Like the terminal report, a
  rule that fires 2+ times in a severity is one group (hover it for the explanation), and ◎ highlights every
  table of a group.
- **Deep links**: `dbsight.html#table=orders` opens with `orders` selected. Handy in tickets.
- **Export PNG** of the whole graph.

## The terminal report

<img src="https://raw.githubusercontent.com/LdevM/dbsight/main/docs/images/terminal-report.png" alt="Terminal output of dbsight report: a start-here list of five fixes, then the findings by severity, with repeated ones folded into one line per rule" width="720">

Built for big schemas, where one rule can fire dozens of times:

- **Repeated findings are folded**: when a rule fires 2+ times at a severity, it's one block. Without
  `-v` that's one line plus the list of tables (`MEDIUM Foreign keys without an index (3)` followed by
  `order_items(product_id), order_items(order_id), …`). With `-v` the explanation comes once, then
  **one SQL script** to copy, each fix ending with what is specific to it
  (`CREATE INDEX … ("order_id");  -- F-mpqt2: references orders, ~14,000 rows`); findings without a fix are
  listed the same way. Markdown does the same. `--no-fold` brings back one entry per finding.
- **Start here**: the first fixes to make, as a suggestion: worst severity first, then findings with a SQL
  fix, then the biggest tables (size on disk, rows, reads). Fixes that drop something (`DROP TABLE`,
  `DROP INDEX`) never appear there, and no more than 2 come from the same rule.
- **Stable ids**: every finding has an id like `F-mpqt2`, the same on every run while the problem is the same
  (it's built from the rule, the table and the columns or index, never from statistics). Lines that show one
  finding carry it, `-v` lists show it for every finding, and JSON has it as `id`. Use it to refer to a finding
  in a ticket, a PR or a chat with an AI assistant.
- **Less to read when you want**: `--min-severity medium` hides the rest but still counts it,
  `--explain fk-without-index` explains only that rule, and `--group-by table` gives each table's findings
  together (handy to hand a list to whoever owns them).

```
  HIGH   Tables without a primary key (2)  no-primary-key
         audit_log, import_tmp
  MEDIUM Foreign keys without an index (3)  fk-without-index
         order_items(product_id), order_items(order_id), orders(shipping_address_id)
```

## Context for AI assistants

When you ask Claude, Cursor or ChatGPT about your database, the full JSON is far too big
(~160k tokens for 120 tables) and the report has no schema, so the assistant guesses columns
and keys, or calls a table unused when the statistics are two days old. `dbsight context`
prints what it needs instead, as compact Markdown:

```bash
dbsight context "$DATABASE_URL" > db-context.md            # whole database
dbsight context prod-schema.json --focus orders --depth 2  # orders and everything 2 relations away
```

- **Caveats first**: how long the usage counters cover (or that it's unknown), whether row counts are
  estimates, the rules that couldn't run and why (`Not checked: unused-index … statistics cover only 2 days`),
  the rules that ran and found nothing (so the assistant doesn't suggest them again), what `-x`, `[[ignore]]` or
  `--focus` left out, the findings ignored on purpose or accepted in the baseline (with their ids and reasons, so
  the assistant doesn't raise them again unless asked), and what dbsight can't see (queries, code, row values,
  triggers, permissions).
- **One line per table**: columns with their type, `!` for NOT NULL, the primary key, foreign keys (`→users.id`),
  inferred relations (`~→users.id`), then the other indexes (partial, expression, `INCLUDE` and gin/gist shown as
  such), rows, size and reads. Views say what they read. The main schema's prefix (`public.`) is left out.
- **Findings by rule**, each explained once, with its stable id and the SQL fixes as one script (the id and what
  is specific to each fix as a trailing comment). Info findings come without explanation or SQL.
- `--focus GLOB` (repeatable) keeps those tables or views, their neighbours `--depth N` relations away in both
  directions (default 1) and the views that read them; the rest is listed by name, and their findings counted.
- `--full` adds column defaults and comments, `ON DELETE`, index names and scans, and view SQL.
- `--max-tokens N` shortens the output to about N tokens (characters ÷ 4): SQL first, then info findings,
  explanations and comments, column types, and last the columns of the least used tables, one table at a time.
  Tables are never dropped, and the caveats say what was shortened.

On a production PostgreSQL database with 120 tables and 182 findings, the whole context is about 17k tokens
(11k for the schema), against ~160k for the JSON report.

```
- orders (5.2k rows, 548kB): id bigint PK, user_id integer! →users.id, shipping_address_id integer →addresses.id, status varchar(20)!, total numeric(12,2)!, created_at timestamp!
  idx: (user_id); (user_id, status)
- payments (5k rows, 424kB): id integer PK, order_id varchar(20)! →orders.id, method varchar(30)!, amount numeric(12,2)!, paid_at timestamp
  idx: (order_id)
```

An example prompt:

```text
Below is the schema of our PostgreSQL database and dbsight's findings, generated by `dbsight context`.
Read the Caveats first and don't assume anything they say is unknown. Refer to findings by their id.

1. Which tables hold a customer's payment history, and how do they join?
2. Write a query for the 10 customers with the most orders last month that uses existing indexes.
3. Which three findings would you fix first, and why?

<paste db-context.md here>
```

The output never contains the connection URL, host, user or password, nor any row value: only names,
types, keys, indexes, statistics and findings, like the HTML. It's still your schema, so share it the way your
company allows (some assistants keep conversations for training unless you opt out).

## What dbsight checks

| Rule | Severity | What it means | Suggested fix |
|---|---|---|---|
| `no-primary-key` | 🔴 high | Table without a primary key. Duplicates, unreliable updates, breaks logical replication and ORMs. | `ADD PRIMARY KEY` (a unique NOT NULL column set or a NOT NULL `id` when one fits, otherwise a new surrogate `id`) |
| `orphan-table` | 🔴 high → 🟡 low | No foreign key in or out, and no view reads it. **High** if also empty (probably dead), **medium** if it has data or is empty but busy (on PostgreSQL dbsight reads `pg_stat_user_tables`, so a queue table isn't called dead), **low** if its columns suggest relations (see `inferred-relation`). | `DROP TABLE` (empty and unused ones), after checking |
| `fk-without-index` | 🟠 medium (🟡 low under 1,000 rows) | FK columns not covered by an index: slow joins, full scans on every `DELETE` of the parent. Partial indexes only count when they just exclude `NULL`s; one that skips other rows (soft deletes) is named, and replaced by the fix if it was never used. | `CREATE INDEX` |
| `inferred-relation` | 🟠 medium | `user_id` points at `users` by name, but there's no constraint. Orphaned rows accumulate silently. | `ADD CONSTRAINT ... FOREIGN KEY` |
| `fk-type-mismatch` | 🟠 medium | Both sides of a relation have different types (`INTEGER` → `BIGINT`, `VARCHAR` → `BIGINT`). Implicit casts, index not used, overflows. | `ALTER COLUMN ... TYPE` |
| `redundant-index` | 🟡 low | Index duplicated or a left prefix of another. Costs disk and slows writes for nothing. Partial, expression, `INCLUDE` and non-btree (GIN, GiST...) indexes are compared carefully, so they don't produce false alarms. Says how much space dropping it frees. | `DROP INDEX` |
| `unused-index` | 🟡 low | PostgreSQL: index never scanned since the statistics were last reset, on a table that is read. Indexes behind a constraint, the only index of a foreign key and redundant ones are skipped, tables under 50 rows too (`tiny-table-rows`) unless the index takes 1 MB or more, and nothing is reported while the counters are under 7 days old. Read replicas keep their own counters: check them first. Says how much space dropping it frees. | `DROP INDEX CONCURRENTLY` |
| `circular-dependency` | 🟡 low | Tables reference each other in a cycle; inserts, deletes and restores need care. | — |
| `unread-table` | 🟡 low / 🔵 info | PostgreSQL: table never read since the statistics were last reset. **Low** if it holds rows nobody reads or writes, **info** if it's only written (expected for audit logs and outboxes). Same 7-day minimum. Mentions the table's size. | — |
| `unread-materialized-view` | 🔵 info | PostgreSQL: materialized view never read since the statistics were last reset, while every refresh still recomputes it. Skipped when another view reads it. Same 7-day minimum. Mentions its size. | `DROP MATERIALIZED VIEW`, after checking |
| `matview-without-unique-index` | 🟡 low | PostgreSQL: materialized view without a unique index over plain columns covering all rows. `REFRESH MATERIALIZED VIEW CONCURRENTLY` is impossible, so every refresh takes an `ACCESS EXCLUSIVE` lock and blocks reads. Partial and expression indexes don't count. Views that nobody reads are left to `unread-materialized-view`. | `CREATE UNIQUE INDEX` |
| `wide-table` | 🟡 low | More than 40 columns. Heavier rows and cache pages. | Split into a 1:1 table |
| `isolated-cluster` | 🔵 info | Group of tables connected to each other but not to the main model. | — |
| `hub-table` | 🔵 info | Table with 8+ relations. Its performance and locks affect everything. | — |
| `empty-table` | 🔵 info | Connected table with no rows. | — |

On PostgreSQL, `unread-table` counts reads across all partitions. `unused-index` adds up scans
of attached indexes and reports only the parent index. The fix is a plain `DROP INDEX`, which locks the
table while it runs: PostgreSQL doesn't support `DROP INDEX CONCURRENTLY` on partitioned indexes.

Views are never checked by table rules (primary keys, foreign key indexes, unused indexes...): they
have no keys of their own, and a materialized view's unique index may exist only to allow
`REFRESH MATERIALIZED VIEW CONCURRENTLY`.

Suggested SQL is written for your dialect (quotes, `DROP INDEX ... ON` for
MySQL, etc.). **Always review it before running it**, especially on large
tables: on PostgreSQL prefer `CREATE INDEX CONCURRENTLY` in production.

## Using it in CI

Catch problems in pull requests, before they reach production. Example for
GitHub Actions running your migrations against a throwaway database:

```yaml
- name: Check database schema
  run: |
    pip install "dbsight[postgres]"
    dbsight report "$DATABASE_URL" --fail-on high -v
    dbsight html "$DATABASE_URL" -o dbsight.html
- uses: actions/upload-artifact@v4
  with:
    name: dbsight
    path: dbsight.html
```

`--fail-on` accepts `high`, `medium`, `low` or `info`. For rules or tables that don't
apply to your project, commit a [`dbsight.toml`](#configuration-dbsighttoml) with `[[ignore]]`
entries (and a `reason`), or use `--ignore RULE`.

### Accepting existing findings (baseline)

On a database that has been around for a while, most findings are old and known: `--fail-on` would
fail every build on problems nobody touched. Accept today's state once, commit the file, and CI only
cares about what is new:

```bash
dbsight baseline "$DATABASE_URL"        # writes dbsight-baseline.json: commit it
echo 'baseline = "dbsight-baseline.json"' >> dbsight.toml
```

```yaml
- name: Check database schema
  run: |
    pip install "dbsight[postgres]"
    dbsight report "$DATABASE_URL" --fail-on high --fail-on-stale -v   # reads baseline from dbsight.toml
```

- **Accepted, not hidden**: findings in the baseline are listed apart, like ignored ones
  (`Accepted: 150 findings as known debt in dbsight-baseline.json (40 fk-without-index, …)`, a folded
  section in Markdown, `accepted` in JSON, an "Accepted" group in the HTML, a line in `dbsight context` so the
  assistant doesn't bring them up again). `--fail-on` never counts them.
- **Worse counts as new**: a finding accepted at `low` that becomes `medium` (a table that grew past
  `small-table-rows`) is reported again, marked `was low in the baseline`. Some severities follow row counts
  (an empty isolated table is `high`), so write the baseline from the same kind of database CI checks: from
  the CI database for CI, from production for reports on production.
- **The debt shrinks**: when a fix removes an accepted finding, its entry becomes **stale** and every report
  says so. `--fail-on-stale` (or `fail-on-stale = true`) fails CI until someone runs
  `dbsight baseline --prune` and commits the smaller file. Entries a run can't check (usage rules without
  statistics, tables excluded with `-x`, schemas not read) are never called stale.
- **Readable in review**: one entry per finding with its id, rule, severity, table and subject, sorted, with
  no row counts or dates, so the file only changes when findings do (and comes out the same from a snapshot
  and from the live database). Add a `"reason"` to any entry by hand; `dbsight baseline` keeps it.
- **Ignore by id or baseline?** `[[ignore]]` with an `id` says "this is fine as it is, by design" and needs a
  reason. The baseline says "this is debt we know about and mean to fix".
- `dbsight diff --baseline FILE` lists new findings the baseline already accepts as accepted, not new.

### Reviewing migrations (schema diff)

`dbsight report --fail-on` judges the whole schema, so an old database with known
problems fails every build. `dbsight diff` judges only **what the pull request changed**:
keep a snapshot of the schema in the repository, run the migrations on a throwaway
database, and compare.

```yaml
- name: Schema diff
  env:
    GH_TOKEN: ${{ github.token }}  # the job needs "permissions: pull-requests: write"
  run: |
    pip install "dbsight[postgres]"
    dbsight diff schema.json "$DATABASE_URL" -f markdown -o dbsight-diff.md --fail-on high \
      || status=$?
    gh pr comment ${{ github.event.pull_request.number }} --body-file dbsight-diff.md
    exit ${status:-0}
```

Refresh the snapshot together with each migration (`dbsight export "$DATABASE_URL" -f schema -o schema.json`).
A comment looks like this:

```
## dbsight: schema diff

`schema.json` → `postgresql:app`

| Tables added | Tables removed | Tables changed | New findings | Resolved findings |
|---:|---:|---:|---:|---:|
| 1 | 0 | 1 | 1 | 0 |

### Schema changes

- ➕ table `invoices` added (3 columns, 1 foreign key)
- ✏️ table `users`
  - ➕ column `phone` VARCHAR(20)

### New findings (1): 🟠 1 medium
(each one collapsed, with its explanation and SQL fix; a rule that fires
 2+ times is one block with a single SQL script)
```

How the comparison works:

- **Tables and columns** are matched by name: a renamed column shows up as removed + added (guessing
  renames would be wrong too often). Types are compared ignoring case and spaces.
- **Foreign keys and indexes** are matched by what they do (columns, referenced table, uniqueness,
  `WHERE`, method, `INCLUDE`), so a renamed constraint shows up as a rename, not as a drop plus a create.
- **Findings** are matched by rule, severity, table and title, ignoring numbers outside identifiers
  (a hub going from 8 to 9 relationships is not a new finding). `--fail-on` counts only new findings.
- **Statistics are left out** by default: row counts, usage counters and sizes follow traffic, not
  migrations, and a freshly migrated CI database is always empty. So `unused-index`, `unread-table` and
  `empty-table` are not compared, and severities that depend on row counts use their default.
  `--with-stats` (or `with-stats = true` under `[diff]` in `dbsight.toml`) keeps them.
- **Views** are matched by name: added, removed, or changed when their definition (ignoring whitespace)
  or kind (view ↔ materialized view) changed; `-v` shows the definition diff. When one side has no view
  information (a snapshot from an older dbsight, or `--no-views`), views are left out of both sides
  and a note says so.
- `--exclude` filters snapshots too, so both sides are filtered the same way. The diff names each side
  by file name or `dialect:database`, never by URL, so it's safe to post.

## Privacy and safety

- dbsight **only reads metadata** from the database catalog (tables, columns, keys,
  indexes). It doesn't read your rows. Row counts come from catalog statistics on
  PostgreSQL and MySQL (plus usage counters from `pg_stat_user_tables` and `pg_stat_user_indexes` on PostgreSQL);
  on SQLite it runs `COUNT(*)`. Sizes on disk come from `pg_total_relation_size`,
  `pg_indexes_size` and `pg_relation_size` on PostgreSQL, `information_schema.TABLES` and
  `mysql.innodb_index_stats` on MySQL (without `SELECT` on that table, index sizes are left out
  and dbsight prints a note saying so), and the `dbstat` table on SQLite (page sizes, not row contents).
  Use `--no-stats` to skip all of these.
- View definitions come from the catalog (`pg_get_viewdef`, `information_schema.VIEWS`,
  `sqlite_master`). To find what a SQLite view reads, dbsight compiles it in a separate in-memory
  database with the same tables and no rows; the view is never run against your data.
- It **never writes to your database, and enforces it**: on PostgreSQL every transaction starts with
  `SET TRANSACTION READ ONLY` (connection poolers such as Supavisor and PgBouncer drop session settings like
  `default_transaction_read_only`, this one they keep), on MySQL and MariaDB the session is
  `READ ONLY`, and SQLite runs with `PRAGMA query_only`. If the connection can't be confirmed read-only,
  dbsight stops instead of going on. A SQLite URL that points to a missing file is an error, not a new
  empty database. SQL Server, Oracle and other databases rely on your permissions: there, and as good
  practice everywhere, use a **read-only user**.
- The HTML file and `dbsight context` contain your **schema** (names, types, comments, statistics) but no
  data, and never the connection URL or credentials. Treat them like any internal document.
- Everything runs locally. Nothing is sent anywhere, and the HTML has no external requests.

## Limitations

- Triggers, functions and partition bounds aren't analyzed (yet). View dependencies aren't read on MariaDB,
  MySQL before 8.0.13, SQL Server or Oracle: there, views show up without links (and dbsight prints a note).
- Inferred relations are a heuristic based on naming (`<name>_id` / `<name>Id` → `<name>`, `<name>s`, `<name>es`, `<name>ies`).
  They can miss or (rarely) misfire; that's why they're shown separately.
- Very large schemas (1000+ tables) work, but the force layout gets slow: use
  `-s` / `-x` to focus on a part, or the grid layout.

## Roadmap

Ideas where help is very welcome, see [CONTRIBUTING.md](https://github.com/LdevM/dbsight/blob/main/CONTRIBUTING.md):

- [x] Use real usage statistics (`pg_stat_user_tables`, `pg_stat_user_indexes`) to find **unused indexes and tables never read**
- [x] Table size on disk and node size by size
- [x] Diff between two snapshots ("what changed in this migration?")
- [x] Views and materialized views as graph nodes
- [x] Config file (`dbsight.toml`) for thresholds and ignored rules
- [x] **Reports that scale to big schemas**: `report --group-by rule|table`, repeated findings folded into
  one block (one explanation, then the list of fixes), a "start here" list of fixes, `--explain RULE` and
  `--min-severity`
- [x] **Context for AI assistants** (`dbsight context`): a compact Markdown summary to paste into Claude,
  Cursor, ChatGPT and the like: one line per table (columns, keys, rows, size), deduplicated findings with
  stable ids (`F-mpqt2`) and their SQL fixes, plus the caveats that prevent wrong conclusions (statistics age,
  notes, what dbsight already ruled out). `--focus TABLE --depth N` sends only part of a big database
- [x] **Ignore findings by id + baseline file**: `[[ignore]] id = "F-mpqt2"` with a reason, and
  `dbsight baseline` to accept the current findings as known debt, so `--fail-on` only counts new ones; stale
  entries are reported (`--fail-on-stale`, `dbsight baseline --prune`)
- [ ] **Sharper rules** (from comparing dbsight with a raw-SQL audit of a production database): quieter
  `fk-without-index` (parent size and activity, audit columns like `*_by`) and a milder `orphan-table`
  for isolated tables in active use
- [x] **Read-only enforced**: every transaction `READ ONLY` on PostgreSQL (connection poolers drop
  `default_transaction_read_only`), a `READ ONLY` session on MySQL/MariaDB, `PRAGMA query_only` on SQLite; dbsight
  stops if it can't confirm it
- [ ] **Docker image** published on every release (the `Dockerfile` is ready)
- [ ] **Supabase**: connect with the project's connection string (direct or pooler), handle its built-in
  schemas (`auth`, `storage`, `realtime`...), show Row Level Security policies in table details and infer
  `user_id` / `*_by` links to `auth.users` or `profiles`
- [ ] **Functions, procedures and triggers**: list them, link them to the tables they touch and show
  call counts and time (`pg_stat_user_functions`)
- [ ] **Supabase Edge Functions**: inventory and invocation/error stats through the Supabase Management API
- [ ] **Security checks**: tables exposed without Row Level Security, `SECURITY DEFINER` functions without a
  fixed `search_path`, broad grants to `PUBLIC`/`anon`, columns that look like plaintext secrets
- [ ] **Table health**: dead rows and bloat (tables, indexes, TOAST), tables never vacuumed or analyzed,
  updates that can't be HOT because an indexed column changes, sequential-scan-heavy tables
- [ ] **Query workload** (`pg_stat_statements`): slowest queries and time spent per table, linked to the
  graph, and index suggestions for filters and sorts that aren't foreign keys
- [ ] **Supabase RLS and Realtime performance**: policies that call `auth.uid()` or a function once per row,
  policy functions that scan other tables, tables published to Realtime with `REPLICA IDENTITY FULL`
- [ ] **Simulate a migration** (`dbsight simulate migration.sql`): apply it to a throwaway, schema-only copy of the
  database, never the real one, and show what changes in the graph plus the findings it adds or fixes, before you run it
- [ ] **MCP server**: let AI agents query the schema, findings and view dependencies directly

## AI usage

dbsight is developed with the help of AI ([Claude](https://claude.com), by Anthropic), and commits
written with it carry a `Co-Authored-By: Claude` line. Every change is reviewed by a human maintainer
and covered by the test suite and CI, including runs against real PostgreSQL and MySQL servers.
The rules were checked against a real production database: that's how false positives on partial
and expression indexes were found and fixed.

AI-assisted contributions are welcome too, as long as you've reviewed, run and understood what you
send (see [CONTRIBUTING.md](https://github.com/LdevM/dbsight/blob/main/CONTRIBUTING.md#ai-assisted-contributions)).

## Contributing

Contributions of every size are welcome: new rules, support and fixes for other
databases, UI improvements, translations, docs. Start with [CONTRIBUTING.md](https://github.com/LdevM/dbsight/blob/main/CONTRIBUTING.md);
adding a rule takes one function and one test.

### Contributors

Thanks to everyone who has contributed to dbsight:

- [@flaviomartil](https://github.com/flaviomartil): when tables and indexes were last used, on PostgreSQL 16+ ([#16](https://github.com/LdevM/dbsight/pull/16)); the `matview-without-unique-index` rule ([#15](https://github.com/LdevM/dbsight/pull/15)); runnable `no-primary-key` fixes ([#35](https://github.com/LdevM/dbsight/pull/35))
- [@Beehtrix](https://github.com/Beehtrix): no `matview-without-unique-index` on views nobody reads ([#40](https://github.com/LdevM/dbsight/pull/40)); no `unused-index` on tiny tables ([#41](https://github.com/LdevM/dbsight/pull/41)); the `Dockerfile` ([#42](https://github.com/LdevM/dbsight/pull/42), [#43](https://github.com/LdevM/dbsight/pull/43))
- [@jbowra](https://github.com/jbowra): `-x` also applies to JSON snapshots ([#48](https://github.com/LdevM/dbsight/pull/48))
- [@qwq1231608](https://github.com/qwq1231608): usage of partitioned PostgreSQL tables and indexes ([#49](https://github.com/LdevM/dbsight/pull/49))

## License

[MIT](https://github.com/LdevM/dbsight/blob/main/LICENSE). The generated HTML embeds [Cytoscape.js](https://js.cytoscape.org/) and
[fCoSE](https://github.com/iVis-at-Bilkent/cytoscape.js-fcose), also MIT
([notices](https://github.com/LdevM/dbsight/blob/main/src/dbsight/static/vendor/THIRD_PARTY_LICENSES.md)).
