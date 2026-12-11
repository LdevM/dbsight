import pytest

from dbsight.analysis import analyze
from dbsight.demo import build_demo_db
from dbsight.introspect import introspect


@pytest.fixture(scope="session")
def demo_db(tmp_path_factory):
    return build_demo_db(tmp_path_factory.mktemp("db") / "shop.db")


@pytest.fixture(scope="session")
def demo_report(demo_db):
    return analyze(introspect(f"sqlite:///{demo_db}"))


def rules_for(report, rule):
    return [f for f in report.findings if f.rule == rule]
