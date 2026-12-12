# dbsight

CLI that reads a database schema (via SQLAlchemy) and produces a self-contained interactive
HTML graph plus optimization findings with SQL fixes. Published on PyPI as `dbsight`;
repo https://github.com/LdevM/dbsight. Formerly named **dbgraph** (taken on PyPI); the local
folder is still `dbgraph/`.

## Commands

```bash
.venv/bin/pip install -e ".[dev]"     # setup (venv already exists in .venv)
.venv/bin/pytest -q                   # tests (SQLite only; live PG/MySQL tests skip locally)
.venv/bin/ruff check src tests        # lint (config in pyproject.toml, target py310)
.venv/bin/dbsight demo                # build the sample DB and open its graph
```

CI (`.github/workflows/ci.yml`) runs lint, Python 3.10–3.14 and real PostgreSQL 17 / MySQL 8.4
(`tests/test_live_databases.py`, enabled by `DBSIGHT_TEST_POSTGRES_URL` / `DBSIGHT_TEST_MYSQL_URL`).

## Architecture

Flow: `introspect.py` (live DB → `Schema`) → `analysis.analyze()` (→ `Report`) → `render.py`.
Rules and renderers never touch the database, so test them with hand-made `Schema` objects
(`tbl()` helper in `tests/test_analysis.py`).

- `model.py`: plain dataclasses. New fields need defaults so old JSON snapshots still load.
- `baseline.py`: the baseline file (accepted findings, matched by rule|table|subject); `analyze()` assigns ids
  before applying `[[ignore]]` (ids) and the baseline, and computes stale entries.
- `analysis.py`: a rule is `rule_x(ctx) -> Iterable[Finding]`, registered in `RULES`. Quote
  identifiers with `ctx.q()` (dialect-aware).
- `static/template.html`: the whole UI (vanilla JS + vendored Cytoscape/fcose, no build step).
  Don't edit `static/vendor/`.
- `demo.sql` / `demo.py`: sample DB with planted problems. Tests assert its exact findings.

## Conventions

- **Low false positives beat recall.** Rules were validated against a real production PostgreSQL
  schema. Index logic must respect partial (`where`), expression (`"(expr)"` columns), `INCLUDE` and
  non-btree indexes. Never call a table dead without checking activity (`Table.activity`).
- Keep `README.md` (EN) and `README.pt-BR.md` in sync: rules table, CLI options, examples.
  README links and images use absolute GitHub URLs so they render on PyPI.
- When the UI or demo output changes, regenerate `docs/images/*.png` with headless Chrome
  (see CONTRIBUTING.md, "Working on the interactive page").
- Commits end with `Co-Authored-By: Claude ...` (the README discloses AI assistance).
- Never commit outputs from a real database (HTML reports, schema snapshots, table names
  from user schemas in tests).

## Releasing

1. Bump `__version__` in `src/dbsight/__init__.py`.
2. Move the CHANGELOG `[Unreleased]` items under `## [X.Y.Z] - YYYY-MM-DD`.
3. After CI is green: `gh release create vX.Y.Z --title "dbsight X.Y.Z" --notes "<that CHANGELOG section>"`.

`pages.yml` rebuilds the live demo (https://ldevm.github.io/dbsight/) on every release (or run it by hand).
`release.yml` publishes to PyPI via Trusted Publishing (owner LdevM, repo dbsight, workflow
`release.yml`, environment `pypi`) and fails if the tag doesn't match `__version__`.
