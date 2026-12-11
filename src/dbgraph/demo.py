"""Build the bundled demo database (SQLite) used by ``dbgraph demo``, the
README screenshots and the test-suite."""

from __future__ import annotations

import re
import sqlite3
from importlib import resources
from pathlib import Path

ROW_COUNTS = {
    "users": 1200, "addresses": 1500, "categories": 40, "suppliers": 25, "products": 800,
    "product_categories": 1100, "product_images": 2000, "price_history": 3000, "warehouses": 4,
    "inventory": 900, "orders": 5200, "order_items": 14000, "payments": 5000, "shipments": 4800,
    "reviews": 2300, "carts": 600, "cart_items": 1400, "coupons": 30, "order_coupons": 700,
    "wishlists": 450, "departments": 6, "employees": 45, "audit_log": 9000,
    "legacy_newsletter_2019": 0, "import_tmp": 0, "feature_flags": 12,
}


def demo_sql() -> str:
    return resources.files("dbgraph").joinpath("demo.sql").read_text(encoding="utf-8")


def _value(col_type: str, col: str, i: int):
    t = col_type.upper()
    if "INT" in t:
        return i
    if t.startswith(("NUMERIC", "DECIMAL", "REAL", "FLOAT")):
        return round(5 + (i * 7.31) % 500, 2)
    if "BOOL" in t:
        return i % 2
    if "TIME" in t or "DATE" in t:
        return f"2024-{1 + i % 12:02d}-{1 + i % 28:02d} 12:00:00"
    if t.startswith("CHAR"):
        return "BR"
    return f"{col}_{i}"


def build_demo_db(path: str | Path) -> Path:
    path = Path(path)
    if path.exists():
        path.unlink()
    conn = sqlite3.connect(path)
    try:
        conn.executescript(demo_sql())
        for table, n in ROW_COUNTS.items():
            if not n:
                continue
            cols = [(r[1], r[2]) for r in conn.execute(f'PRAGMA table_info("{table}")')]
            names = ", ".join(f'"{c}"' for c, _ in cols)
            marks = ", ".join("?" for _ in cols)
            rows = ([_value(ty, c, i) for c, ty in cols] for i in range(1, n + 1))
            conn.executemany(f'INSERT INTO "{table}" ({names}) VALUES ({marks})', rows)
        conn.commit()
    finally:
        conn.close()
    return path


def demo_tables() -> list[str]:
    return re.findall(r"CREATE TABLE (\w+)", demo_sql())
