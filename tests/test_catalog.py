from pathlib import Path

import duckdb
import pytest

from agentic_catalog import Access, Catalog, QueryRejected, column_access, run_query, search
from agentic_catalog.warehouse import connect

CATALOG = Path(__file__).parents[1] / "catalog" / "catalog.yaml"


@pytest.fixture(scope="module")
def catalog() -> Catalog:
    return Catalog.from_yaml(CATALOG)


@pytest.fixture(scope="module")
def con() -> duckdb.DuckDBPyConnection:
    return connect()


# --- search ------------------------------------------------------------------


def test_revenue_question_finds_the_governed_mart_first(catalog: Catalog) -> None:
    hits = search(catalog, "revenue by order date cancellation rate")
    assert hits[0].table == "analytics.fct_orders"


def test_contact_question_finds_customer_tables(catalog: Catalog) -> None:
    tables = [h.table for h in search(catalog, "customer e-mail address", limit=3)]
    assert {"crm.customers", "analytics.dim_customer"} <= set(tables)


def test_search_with_no_match_returns_nothing(catalog: Catalog) -> None:
    assert search(catalog, "kubernetes pod restarts") == []


# --- lineage -----------------------------------------------------------------


def test_lineage_both_directions(catalog: Catalog) -> None:
    assert catalog.table("analytics.dim_customer").upstream == ("crm.customers", "finance.credit_limits")
    assert catalog.downstream("raw.orders_events") == ["analytics.fct_orders"]


def test_unknown_upstream_is_rejected(tmp_path: Path) -> None:
    bad = tmp_path / "c.yaml"
    bad.write_text(
        "tables:\n  a.t:\n    domain: d\n    owner: o\n    layer: mart\n    description: x\n"
        "    upstream: [a.missing]\n    columns:\n"
        "      id: {type: INT, description: x, sensitivity: internal}\n"
    )
    with pytest.raises(ValueError, match=r"unknown upstream a\.missing"):
        Catalog.from_yaml(bad)


# --- policy ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("principal", "column", "expected"),
    [
        ("analyst-agent", "email", Access.MASKED),
        ("analyst-agent", "credit_limit", Access.DENIED),
        ("support-agent", "email", Access.CLEAR),
        ("support-agent", "credit_limit", Access.DENIED),
        ("finance-agent", "credit_limit", Access.CLEAR),
        ("finance-agent", "email", Access.MASKED),
    ],
)
def test_column_access_matrix(catalog: Catalog, principal: str, column: str, expected: Access) -> None:
    assert column_access(catalog, principal, "analytics.dim_customer", column).access is expected


def test_unknown_principal_is_rejected(catalog: Catalog) -> None:
    with pytest.raises(PermissionError):
        column_access(catalog, "root", "crm.customers", "cpf")


# --- query gateway -----------------------------------------------------------


def test_allowed_aggregate_runs(catalog: Catalog, con: duckdb.DuckDBPyConnection) -> None:
    r = run_query(
        catalog,
        con,
        "analyst-agent",
        "SELECT status, COUNT(*) AS orders, SUM(total_brl) AS gmv FROM analytics.fct_orders GROUP BY status",
    )
    assert set(r.columns) == {"status", "orders", "gmv"}
    assert {row[0] for row in r.rows} <= {"created", "paid", "shipped", "cancelled"}
    assert r.masked_columns == []


def test_fct_orders_is_deduplicated(con: duckdb.DuckDBPyConnection) -> None:
    dupes = con.execute("SELECT COUNT(*) - COUNT(DISTINCT order_id) FROM analytics.fct_orders").fetchone()
    assert dupes == (0,)


def test_masked_column_is_hashed_not_returned(catalog: Catalog, con: duckdb.DuckDBPyConnection) -> None:
    r = run_query(
        catalog, con, "analyst-agent", "SELECT customer_id, email FROM analytics.dim_customer LIMIT 5"
    )
    assert r.masked_columns == ["analytics.dim_customer.email"]
    assert all("@" not in str(row[1]) and len(str(row[1])) == 64 for row in r.rows)


def test_select_star_cannot_bypass_masking(catalog: Catalog, con: duckdb.DuckDBPyConnection) -> None:
    r = run_query(catalog, con, "analyst-agent", "SELECT * FROM crm.customers LIMIT 3")
    assert {"crm.customers.cpf", "crm.customers.email", "crm.customers.full_name"} == set(r.masked_columns)
    cpf_idx = r.columns.index("cpf")
    assert all("." not in str(row[cpf_idx]) for row in r.rows)


def test_alias_cannot_bypass_masking(catalog: Catalog, con: duckdb.DuckDBPyConnection) -> None:
    r = run_query(catalog, con, "analyst-agent", "SELECT c.email AS contact FROM crm.customers c LIMIT 3")
    assert r.columns == ["contact"]
    assert all("@" not in str(row[0]) for row in r.rows)


def test_denied_column_rejects_query(catalog: Catalog, con: duckdb.DuckDBPyConnection) -> None:
    with pytest.raises(QueryRejected, match="credit_limit"):
        run_query(catalog, con, "analyst-agent", "SELECT AVG(credit_limit) FROM finance.credit_limits")


def test_filtering_on_masked_column_is_refused(catalog: Catalog, con: duckdb.DuckDBPyConnection) -> None:
    with pytest.raises(QueryRejected, match="cannot be filtered"):
        run_query(
            catalog,
            con,
            "analyst-agent",
            "SELECT customer_id FROM crm.customers WHERE email = 'ana.souza1@example.com'",
        )


def test_same_query_clear_for_support(catalog: Catalog, con: duckdb.DuckDBPyConnection) -> None:
    r = run_query(catalog, con, "support-agent", "SELECT email FROM crm.customers LIMIT 3")
    assert r.masked_columns == []
    assert all("@" in str(row[0]) for row in r.rows)


@pytest.mark.parametrize(
    "sql",
    [
        "DROP TABLE crm.customers",
        "DELETE FROM crm.customers",
        "SELECT 1; SELECT 2",
        "INSERT INTO crm.customers SELECT * FROM crm.customers",
    ],
)
def test_writes_and_multi_statements_are_rejected(
    catalog: Catalog, con: duckdb.DuckDBPyConnection, sql: str
) -> None:
    with pytest.raises(QueryRejected):
        run_query(catalog, con, "support-agent", sql)


def test_tables_outside_the_catalog_are_rejected(catalog: Catalog, con: duckdb.DuckDBPyConnection) -> None:
    with pytest.raises(QueryRejected, match="not in the catalog"):
        run_query(catalog, con, "support-agent", "SELECT * FROM information_schema.tables")


def test_row_limit_is_enforced(catalog: Catalog, con: duckdb.DuckDBPyConnection) -> None:
    r = run_query(catalog, con, "analyst-agent", "SELECT order_id FROM analytics.fct_orders")
    assert len(r.rows) == 200
    assert "LIMIT 200" in r.sql_executed
