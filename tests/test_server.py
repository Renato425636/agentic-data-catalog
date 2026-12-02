import asyncio
import json
from typing import Any

from agentic_catalog.server import create_server


def call(server: Any, tool: str, **args: Any) -> Any:
    result = asyncio.run(server.call_tool(tool, args))
    content = result[0] if isinstance(result, tuple) else result
    return json.loads(content[0].text) if len(content) == 1 else [json.loads(c.text) for c in content]


def test_tools_are_registered() -> None:
    server = create_server(principal="analyst-agent")
    names = {t.name for t in asyncio.run(server.list_tools())}
    assert names == {"search_tables", "describe_table", "get_lineage", "run_sql"}


def test_describe_shows_the_callers_access() -> None:
    server = create_server(principal="analyst-agent")
    desc = call(server, "describe_table", table="analytics.dim_customer")
    access = {c["name"]: c["your_access"] for c in desc["columns"]}
    assert access["email"] == "masked"
    assert access["credit_limit"] == "denied"


def test_run_sql_returns_error_instead_of_raising() -> None:
    server = create_server(principal="analyst-agent")
    out = call(server, "run_sql", sql="SELECT credit_limit FROM finance.credit_limits")
    assert "credit_limit" in out["error"]


def test_lineage_tool() -> None:
    server = create_server(principal="analyst-agent")
    assert call(server, "get_lineage", table="raw.orders_events") == {
        "upstream": [],
        "downstream": ["analytics.fct_orders"],
    }
