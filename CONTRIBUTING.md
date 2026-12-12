# Contributing to dbsight

Thanks for helping! Contributions in **English or Portuguese** are welcome:
issues, pull requests and discussions in either language are fine.

## Ways to help

- 🐛 **Report a bug**: open an issue with your database and version and a minimal schema that reproduces it.
- 🧪 **Try it on your database** and tell us about false positives or things it missed. That feedback is gold.
- 🔍 **Add an analysis rule** (see below). Check the [roadmap](README.md#roadmap) for ideas.
- 🗄️ **Improve support for a database** (SQL Server, Oracle, MariaDB, CockroachDB...): stats, SQL suggestions, CI tests.
- 🎨 **Improve the interactive page**: UX, accessibility, performance on big schemas.
- 📝 **Docs and translations.**

Issues labeled `good first issue` are a good place to start. For bigger changes,
open an issue first so we can agree on the approach before you invest time.

## Development setup

Requirements: Python 3.10+ and git. No database server is needed for most work:
the test suite uses SQLite.

```bash
git clone https://github.com/LdevM/dbsight.git
cd dbsight
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev]"

pytest                  # run the tests
ruff check src tests    # lint
dbsight demo            # see your changes in the browser
```

## Project layout

```
src/dbsight/
├── model.py         # plain dataclasses: Schema, Table, Column, ForeignKey, Index
├── introspect.py    # live database -> Schema (via SQLAlchemy's inspector)
├── analysis.py      # graph building + all the rules -> Report
├── render.py        # Report -> HTML, Markdown, Mermaid, DOT, JSON, terminal text (and diffs)
├── diff.py          # two Schemas -> SchemaDiff (changes + new/resolved findings)
├── cli.py           # the `dbsight` command
├── demo.py/.sql     # sample database used by `dbsight demo` and the tests
└── static/
    ├── template.html   # the interactive page (vanilla JS + Cytoscape.js)
    └── vendor/         # bundled third-party JS (don't edit by hand)
tests/
├── test_analysis.py         # rules, against the demo DB and small hand-made schemas
├── test_cli.py              # commands and output formats
├── test_diff.py             # schema diff, hand-made schemas and a migrated demo DB
└── test_live_databases.py   # PostgreSQL / MySQL, run in CI
```

The flow is always **introspect → `Schema` → `analyze()` → `Report` → render**.
Rules and renderers never talk to the database, which is why they're easy to test.

## Adding a rule

A rule is a function that receives a `Context` and yields `Finding`s. Example:
flag columns named `password` that are stored as plain `VARCHAR`.

1. **Write the function** in `src/dbsight/analysis.py`:

   ```python
   def rule_plaintext_password(ctx: Context) -> Iterable[Finding]:
       for t in ctx.schema.tables:
           for c in t.columns:
               if c.name.lower() == "password" and "CHAR" in c.type.upper():
                   yield Finding(
                       rule="plaintext-password",
                       severity="high",           # high | medium | low | info
                       table=t.id,
                       title=f"`{t.id}.{c.name}` may store plain-text passwords",
                       detail="Explain why it matters and what to check, in one or two sentences.",
                       suggestion=None,           # SQL fix when there is one; use ctx.q() to quote names
                       tables=[t.id],             # every table involved (used to highlight the graph)
                       subject=f"{t.id}.{c.name}",  # short label in folded lists (default: the table)
                       facts=c.type,              # only what's specific to this finding, e.g. "~9,000 rows"
                   )
   ```

   `Context` gives you `ctx.schema`, `ctx.tables` (id → Table), `ctx.declared` and
   `ctx.inferred` edges, `ctx.out_edges` / `ctx.in_edges`, `ctx.degree`, `ctx.dialect`
   and `ctx.q()` to quote identifiers for the current dialect. A limit your rule needs
   (a column count, a number of days...) belongs in `ctx.thresholds`: add a field to
   `Thresholds` in `analysis.py` and users can change it in `[thresholds]` of `dbsight.toml`
   (also add it to the `dbsight init` template in `config.py` and to both READMEs).

2. **Register it** by adding it to the `RULES` list at the bottom of the file, and give it a
   `RuleDoc` in `RULE_DOCS` right below: a plural heading (`"Plain-text password columns"`) and the
   generic *why*, without table names. When the rule fires several times, reports print that text
   once and then each finding's `subject` and `facts` (a test checks every rule has one).

3. **Test it** in `tests/test_analysis.py`, with a small hand-made `Schema` (see the
   `tbl()` helper) covering one case that should fire and one that shouldn't.

4. **Document it** in the "What dbsight checks" table of both READMEs.

Guidelines for good rules:

- **Low false positives beat high recall.** A noisy rule gets ignored, and then the useful ones get ignored with it.
- Pick the severity by impact: *high* = integrity risk or almost certainly wrong; *medium* = likely performance or integrity problem; *low* = worth a look; *info* = context, not a problem.
- The `detail` should say **why it matters**, not just restate the title.
- Suggested SQL must be valid for the dialect, or omitted. Never suggest something destructive without a comment asking to verify first.

## Working on the interactive page

`src/dbsight/static/template.html` is a single file with the CSS, markup and JS.
The Python side injects the vendored libraries and a JSON payload (see
`render.html_payload()`). There's no build step: edit, then run `dbsight demo` and
reload. Keep it dependency-free and working offline.

To refresh the README screenshots, generate the demo page and use headless Chrome:

```bash
dbsight html /tmp/dbsight-demo.db -o /tmp/demo.html   # after running `dbsight demo` once
google-chrome --headless=new --hide-scrollbars --window-size=1600,1000 \
  --virtual-time-budget=8000 --screenshot=docs/images/overview.png file:///tmp/demo.html
# `#table=orders` at the end of the URL opens the page with a table selected
```

## Testing against PostgreSQL and MySQL

CI runs `tests/test_live_databases.py` against real servers. Locally, with Docker:

```bash
docker run -d --name dbsight-pg -p 5432:5432 -e POSTGRES_PASSWORD=dbsight postgres:17
docker run -d --name dbsight-my -p 3306:3306 -e MYSQL_ROOT_PASSWORD=dbsight -e MYSQL_DATABASE=dbsight mysql:8.4
pip install -e ".[dev,postgres,mysql]" cryptography

export DBSIGHT_TEST_POSTGRES_URL=postgresql+psycopg://postgres:dbsight@localhost:5432/postgres
export DBSIGHT_TEST_MYSQL_URL=mysql+pymysql://root:dbsight@127.0.0.1:3306/dbsight
pytest tests/test_live_databases.py -v
```

⚠️ These tests drop and recreate their tables: never point them at a real database.

## AI-assisted contributions

Using AI tools (Claude, Copilot, ChatGPT...) is fine; the project itself is built with Claude. What
we ask is the same as for any contribution, with a little extra care:

- **You are the author.** Review every line, run the tests, and be ready to explain and maintain the change.
- **Check the claims.** For a new rule, try it on a real schema and look for false positives:
  generated code tends to sound confident even when it's wrong.
- **Say so in the PR** when a significant part was generated, and keep the PR focused. Large
  unreviewed dumps of generated code will be closed.

## Pull requests

- One topic per PR; small PRs get reviewed faster.
- `pytest` and `ruff check src tests` must pass (CI runs both, on Python 3.10 to 3.14).
- Add or update tests for behavior changes.
- For UI changes, attach a screenshot or a short GIF.
- Write commit messages in the imperative ("Add unused-index rule"), in English or Portuguese.

## What to expect from a review

- **A first reply within 24 hours** on new pull requests and issues (a review, a question, or at least
  "thanks, looking at it"). If we miss that, a friendly ping on the PR is welcome.
- **CI on your first PR** waits for a maintainer to approve the run (a GitHub rule for first-time
  contributors); we do that with the first reply.
- **Clear comments**: each one says whether it blocks the merge (`issue (blocking):`) or is just an idea
  (`suggestion (non-blocking):`, `nit:`). Anything not marked blocking can be left for later.
- **Help to finish**: if `main` moved under your PR or only a small fix is missing, we can push it to your
  branch ourselves (keep "Allow edits by maintainers" on); your authorship stays.
- **Severity changes and new rules** are agreed in the issue before the code, so nobody spends time on an
  approach that won't be merged.
- **Credit**: merged contributions are thanked by name in the CHANGELOG and the release notes, and listed under "Contributors" in the README.

By contributing you agree that your work is licensed under the project's [MIT license](LICENSE),
and to follow our [Code of Conduct](CODE_OF_CONDUCT.md).
