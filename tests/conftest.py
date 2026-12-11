import pytest

from dbgraph.analysis import analyze
from dbgraph.demo import build_demo_db
from dbgraph.introspect import introspect


@pytest.fixture(scope="session")
def demo_db(tmp_path_factory):
    return build_demo_db(tmp_path_factory.mktemp("db") / "shop.db")


@pytest.fixture(scope="session")
def demo_report(demo_db):
    return analyze(introspect(f"sqlite:///{demo_db}"))


def rules_for(report, rule):
    return [f for f in report.findings if f.rule == rule]
