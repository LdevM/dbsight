<div align="center">

# dbgraph

**See your whole database as a graph, and find what to optimize.**

Relationships, orphan tables, missing indexes, undeclared foreign keys and more,<br>
in one interactive page generated from a single command.

[![CI](https://github.com/LdevM/dbgraph/actions/workflows/ci.yml/badge.svg)](https://github.com/LdevM/dbgraph/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![Databases](https://img.shields.io/badge/tested%20on-PostgreSQL%20%C2%B7%20MySQL%20%C2%B7%20SQLite-success)

[Português](README.pt-BR.md) · [Quick start](#quick-start) · [What it checks](#what-dbgraph-checks) · [Contributing](CONTRIBUTING.md)

<img src="docs/images/overview.png" alt="dbgraph showing an e-commerce database as a graph, with orphan tables highlighted in red and a list of issues in the sidebar" width="100%">

</div>

## Why

Databases grow by accretion. After a few years nobody knows which tables are
still used, which relations were never declared, or why that `JOIN` got slow.
ER diagram tools draw boxes; **dbgraph also tells you what's wrong with them**:

- **Tables that are left hanging**: no foreign key in or out, often dead code from an old feature.
- **Relations that exist only by name**: `wishlists.user_id` with no constraint behind it.
- **Foreign keys without an index**: the classic cause of slow joins and locking on deletes.
- **Islands and cycles**: groups of tables disconnected from the rest, circular references.
- **Structural smells**: tables without a primary key, redundant indexes, type mismatches across a relationship.

Every finding comes with an explanation and, when possible, the SQL to fix it.

## Features

- 🕸️ **Interactive graph**: zoom, search, filter, several layouts. Click a table to see its columns, indexes, relations and issues.
- 🔍 **11 analysis rules** focused on performance and integrity ([full list](#what-dbgraph-checks)).
- 🧠 **Inferred relations**: finds `<thing>_id` columns that point at a `<things>` table without a foreign key, and draws them as dashed lines.
- 📄 **Single self-contained HTML file**: works offline, no server, easy to attach to a ticket or PR.
- 🤖 **CI-ready**: `dbgraph report --fail-on high` fails the build when someone adds a table without a primary key.
- 🔁 **Exports**: Mermaid (renders on GitHub), Graphviz DOT, JSON, Markdown.
- 🔒 **Read-only**: reads catalog metadata only. Your data is never read (except the optional row count on SQLite) and never leaves your machine.
- 🗄️ **Any database SQLAlchemy supports**: tested in CI on PostgreSQL, MySQL and SQLite; SQL Server, Oracle, MariaDB and others should work through their SQLAlchemy dialects (reports welcome!).

## Quick start

```bash
pipx install "git+https://github.com/LdevM/dbgraph.git"   # or: pip install ...

dbgraph demo        # opens the graph of a sample e-commerce database
```

Then point it at your own database:

```bash
dbgraph html postgresql://user:password@localhost:5432/mydb --open
```

> You need the driver for your database: `pip install "dbgraph[postgres]"`, `"dbgraph[mysql]"`
> or install the driver yourself (`psycopg`, `pymysql`, `pyodbc`, `oracledb`...). SQLite works out of the box.

## Usage

### Connecting

dbgraph accepts any [SQLAlchemy URL](https://docs.sqlalchemy.org/en/20/core/engines.html#database-urls),
a path to a SQLite file, or a JSON snapshot created by dbgraph itself.

| Database | Example |
|---|---|
| PostgreSQL | `postgresql+psycopg://user:pass@host:5432/dbname` |
| MySQL / MariaDB | `mysql+pymysql://user:pass@host:3306/dbname` |
| SQLite | `./app.db` or `sqlite:///path/to/app.db` |
| SQL Server | `mssql+pyodbc://user:pass@host/dbname?driver=ODBC+Driver+18+for+SQL+Server` |
| Oracle | `oracle+oracledb://user:pass@host:1521/?service_name=XEPDB1` |
| Snapshot | `schema.json` (from `dbgraph export ... -f schema`) |

To keep passwords out of your shell history, leave the URL out and set `DATABASE_URL` instead:

```bash
export DATABASE_URL=postgresql://readonly@db.internal/shop
dbgraph html --open
```

### Commands

| Command | What it does |
|---|---|
| `dbgraph html [URL]` | Generates the interactive graph (`dbgraph.html` by default). `--open` opens it in the browser. |
| `dbgraph report [URL]` | Prints the findings. `-v` explains each one and shows the SQL fix. `-f markdown\|json` for other formats. `--fail-on SEVERITY` exits with code 1 if there is a finding at that severity or worse. |
| `dbgraph export [URL]` | `-f mermaid` (ER diagram), `dot` (Graphviz), `json` (full report) or `schema` (snapshot to analyze later without a connection). |
| `dbgraph demo` | Builds a sample database with planted problems and opens its graph. |

Options shared by `html`, `report` and `export`:

| Option | Description |
|---|---|
| `-s, --schema NAME` | Schema(s) to read. Repeatable. Default: the connection's default schema (e.g. `public`). |
| `-x, --exclude GLOB` | Skip tables by name, e.g. `-x 'django_*' -x 'tmp_*'`. Repeatable. |
| `--ignore RULE` | Don't report a rule, e.g. `--ignore hub-table`. Repeatable. |
| `--no-stats` | Don't collect row counts. |

### Examples

```bash
# Several PostgreSQL schemas, without framework tables
dbgraph html postgresql://localhost/erp -s public -s billing -x 'django_*' -x 'auth_*'

# Detailed report with the SQL fixes, saved as Markdown for a PR or wiki
dbgraph report mysql+pymysql://root@localhost/shop -f markdown -o db-report.md

# Snapshot production once, analyze it anywhere (no connection needed afterwards)
dbgraph export "$PROD_READONLY_URL" -f schema -o prod-schema.json
dbgraph html prod-schema.json --open

# ER diagram for your docs (GitHub renders Mermaid natively)
dbgraph export app.db -f mermaid --no-columns > docs/schema.mmd

# Graphviz
dbgraph export app.db -f dot | dot -Tsvg -o schema.svg
```

## The interactive graph

Click any table to open its details: issues with ready-to-copy SQL, columns
(`PK`, `FK`, and `FK?` for inferred), what it references and what references it, and its indexes.

<img src="docs/images/table-details.png" alt="Details panel for the orders table, listing a missing index, a type mismatch and a redundant index, each with a suggested SQL fix" width="100%">

Dashed amber lines are **inferred relations**: columns that look like foreign
keys but have no constraint. Here, `wishlists` looks orphaned, but its columns
point at `users` and `products`:

<img src="docs/images/inferred-relations.png" alt="The wishlists table connected to users and products by dashed lines, with suggestions to add the missing foreign keys" width="100%">

What you can do in it:

- **Search** with <kbd>/</kbd>, close panels with <kbd>Esc</kbd>.
- **Layouts**: force-directed (default, groups clusters), hierarchy, by number of connections, grid.
- **Filters**: show/hide inferred relations and orphan tables, or only tables with issues.
- **Click an issue** in the sidebar to highlight every table it involves.
- **Deep links**: `dbgraph.html#table=orders` opens with `orders` selected. Handy in tickets.
- **Export PNG** of the whole graph.

## The terminal report

<img src="docs/images/terminal-report.png" alt="Terminal output of dbgraph report, listing findings by severity" width="720">

## What dbgraph checks

| Rule | Severity | What it means | Suggested fix |
|---|---|---|---|
| `no-primary-key` | 🔴 high | Table without a primary key. Duplicates, unreliable updates, breaks logical replication and ORMs. | `ADD PRIMARY KEY` |
| `orphan-table` | 🔴 high → 🟡 low | No foreign key in or out. **High** if also empty (probably dead), **medium** if it has data or is empty but busy (on PostgreSQL dbgraph reads `pg_stat_user_tables`, so a queue table isn't called dead), **low** if its columns suggest relations (see `inferred-relation`). | `DROP TABLE` (empty and unused ones), after checking |
| `fk-without-index` | 🟠 medium (🟡 low under 1,000 rows) | FK columns not covered by an index: slow joins, full scans on every `DELETE` of the parent. Partial indexes only count when they just exclude `NULL`s. | `CREATE INDEX` |
| `inferred-relation` | 🟠 medium | `user_id` points at `users` by name, but there's no constraint. Orphaned rows accumulate silently. | `ADD CONSTRAINT ... FOREIGN KEY` |
| `fk-type-mismatch` | 🟠 medium | Both sides of a relation have different types (`INTEGER` → `BIGINT`, `VARCHAR` → `BIGINT`). Implicit casts, index not used, overflows. | `ALTER COLUMN ... TYPE` |
| `redundant-index` | 🟡 low | Index duplicated or a left prefix of another. Costs disk and slows writes for nothing. Partial, expression, `INCLUDE` and non-btree (GIN, GiST...) indexes are compared carefully, so they don't produce false alarms. | `DROP INDEX` |
| `circular-dependency` | 🟡 low | Tables reference each other in a cycle; inserts, deletes and restores need care. | — |
| `wide-table` | 🟡 low | More than 40 columns. Heavier rows and cache pages. | Split into a 1:1 table |
| `isolated-cluster` | 🔵 info | Group of tables connected to each other but not to the main model. | — |
| `hub-table` | 🔵 info | Table with 8+ relations. Its performance and locks affect everything. | — |
| `empty-table` | 🔵 info | Connected table with no rows. | — |

Suggested SQL is written for your dialect (quotes, `DROP INDEX ... ON` for
MySQL, etc.). **Always review it before running it**, especially on large
tables: on PostgreSQL prefer `CREATE INDEX CONCURRENTLY` in production.

## Using it in CI

Catch problems in pull requests, before they reach production. Example for
GitHub Actions running your migrations against a throwaway database:

```yaml
- name: Check database schema
  run: |
    pip install "git+https://github.com/LdevM/dbgraph.git" psycopg[binary]
    dbgraph report "$DATABASE_URL" --fail-on high -v
    dbgraph html "$DATABASE_URL" -o dbgraph.html
- uses: actions/upload-artifact@v4
  with:
    name: dbgraph
    path: dbgraph.html
```

`--fail-on` accepts `high`, `medium`, `low` or `info`. Use `--ignore` for rules that
don't apply to your project.

## Privacy and safety

- dbgraph **only reads metadata** from the database catalog (tables, columns, keys,
  indexes). It doesn't read your rows. Row counts come from catalog statistics on
  PostgreSQL and MySQL (plus read/write counters from `pg_stat_user_tables` on PostgreSQL);
  on SQLite it runs `COUNT(*)`. Use `--no-stats` to skip them.
- It never writes to your database. Still, the best practice is a **read-only user**.
- The HTML file contains your **schema** (names, types, comments) but no data.
  Treat it like any internal document.
- Everything runs locally. Nothing is sent anywhere, and the HTML has no external requests.

## Limitations

- Views, triggers, functions and partitions aren't analyzed (yet).
- Inferred relations are a heuristic based on naming (`<name>_id` / `<name>Id` → `<name>`, `<name>s`, `<name>es`, `<name>ies`).
  They can miss or (rarely) misfire; that's why they're shown separately.
- Very large schemas (1000+ tables) work, but the force layout gets slow: use
  `-s` / `-x` to focus on a part, or the grid layout.

## Roadmap

Ideas where help is very welcome, see [CONTRIBUTING.md](CONTRIBUTING.md):

- [ ] Use real usage statistics (`pg_stat_user_tables`, `pg_stat_user_indexes`) to find **unused indexes and tables never read**
- [ ] Table size on disk and node size by size
- [ ] Diff between two snapshots ("what changed in this migration?")
- [ ] Views and materialized views as graph nodes
- [ ] Config file (`dbgraph.toml`) for thresholds and ignored rules
- [ ] Publish to PyPI and a Docker image

## AI usage

dbgraph is developed with the help of AI ([Claude](https://claude.com), by Anthropic), and commits
written with it carry a `Co-Authored-By: Claude` line. Every change is reviewed by a human maintainer
and covered by the test suite and CI, including runs against real PostgreSQL and MySQL servers.
The rules were checked against a real production database: that's how false positives on partial
and expression indexes were found and fixed.

AI-assisted contributions are welcome too, as long as you've reviewed, run and understood what you
send (see [CONTRIBUTING.md](CONTRIBUTING.md#ai-assisted-contributions)).

## Contributing

Contributions of every size are welcome: new rules, support and fixes for other
databases, UI improvements, translations, docs. Start with [CONTRIBUTING.md](CONTRIBUTING.md);
adding a rule takes one function and one test.

## License

[MIT](LICENSE). The generated HTML embeds [Cytoscape.js](https://js.cytoscape.org/) and
[fCoSE](https://github.com/iVis-at-Bilkent/cytoscape.js-fcose), also MIT
([notices](src/dbgraph/static/vendor/THIRD_PARTY_LICENSES.md)).
