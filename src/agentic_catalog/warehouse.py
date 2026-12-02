"""Builds a synthetic DuckDB warehouse that matches the catalog.

Every value is generated from a fixed seed: no real people, companies or ids.
"""

from __future__ import annotations

import random
from datetime import date, datetime, timedelta

import duckdb

STATES = ["SP", "RJ", "MG", "PR", "RS", "BA", "SC", "PE"]
FIRST = ["Ana", "Bruno", "Carla", "Diego", "Elisa", "Felipe", "Gabi", "Hugo", "Iris", "João"]
LAST = ["Souza", "Lima", "Costa", "Rocha", "Alves", "Pereira", "Gomes", "Ribeiro"]
STATUSES = ["created", "paid", "shipped", "cancelled"]


def _cpf(rng: random.Random) -> str:
    d = [rng.randint(0, 9) for _ in range(9)]
    for pos in (9, 10):
        d.append(sum(d[i] * (pos + 1 - i) for i in range(pos)) * 10 % 11 % 10)
    s = "".join(map(str, d))
    return f"{s[:3]}.{s[3:6]}.{s[6:9]}-{s[9:]}"


def build(con: duckdb.DuckDBPyConnection, customers: int = 200, orders: int = 1_000, seed: int = 7) -> None:
    rng = random.Random(seed)
    for schema in ("raw", "crm", "finance", "analytics"):
        con.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")

    cust_rows = []
    for i in range(customers):
        first, last = rng.choice(FIRST), rng.choice(LAST)
        cust_rows.append(
            (
                f"c{i:05d}",
                f"{first} {last}",
                _cpf(rng),
                f"{first.lower()}.{last.lower()}{i}@example.com",
                rng.choice(STATES),
                date(2024, 1, 1) + timedelta(days=rng.randint(0, 700)),
            )
        )
    con.execute(
        "CREATE OR REPLACE TABLE crm.customers (customer_id VARCHAR, full_name VARCHAR, cpf VARCHAR,"
        " email VARCHAR, state VARCHAR, signup_date DATE)"
    )
    con.executemany("INSERT INTO crm.customers VALUES (?, ?, ?, ?, ?, ?)", cust_rows)

    con.execute(
        "CREATE OR REPLACE TABLE finance.credit_limits (customer_id VARCHAR, credit_limit DECIMAL(12,2),"
        " approved_at TIMESTAMP)"
    )
    con.executemany(
        "INSERT INTO finance.credit_limits VALUES (?, ?, ?)",
        [(c[0], rng.choice([500, 1000, 2500, 5000, 10000]), datetime(2026, 1, 1)) for c in cust_rows],
    )

    events = []
    for o in range(orders):
        customer = rng.choice(cust_rows)[0]
        total = round(rng.uniform(30, 2500), 2)
        ts = datetime(2026, 10, 1) + timedelta(minutes=rng.randint(0, 60 * 24 * 60))
        path = ["created", "paid", "shipped"] if rng.random() > 0.12 else ["created", "cancelled"]
        for step, status in enumerate(path):
            events.append(
                (f"e{o:06d}-{step}", f"o{o:06d}", customer, status, total, ts + timedelta(hours=step))
            )
        if rng.random() < 0.03:  # at-least-once delivery: duplicates happen
            events.append(events[-1])
    con.execute(
        "CREATE OR REPLACE TABLE raw.orders_events (event_id VARCHAR, order_id VARCHAR, customer_id VARCHAR,"
        " status VARCHAR, total_brl DECIMAL(12,2), event_ts TIMESTAMP)"
    )
    con.executemany("INSERT INTO raw.orders_events VALUES (?, ?, ?, ?, ?, ?)", events)

    con.execute(
        """
        CREATE OR REPLACE TABLE analytics.fct_orders AS
        SELECT order_id, customer_id, status, total_brl, CAST(created_ts AS DATE) AS order_date
        FROM (
          SELECT order_id, customer_id, status, total_brl,
                 MIN(event_ts) OVER (PARTITION BY order_id) AS created_ts,
                 ROW_NUMBER() OVER (PARTITION BY order_id ORDER BY event_ts DESC, event_id DESC) AS rn
          FROM (SELECT DISTINCT * FROM raw.orders_events)
        ) WHERE rn = 1
        """
    )
    con.execute(
        """
        CREATE OR REPLACE TABLE analytics.dim_customer AS
        SELECT c.customer_id, c.email, c.state, c.signup_date, l.credit_limit
        FROM crm.customers c LEFT JOIN finance.credit_limits l USING (customer_id)
        """
    )


def connect(path: str = ":memory:") -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(path)
    build(con)
    return con
