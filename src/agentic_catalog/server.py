"""MCP server exposing the catalog to AI agents.

Run it with ``agentic-catalog`` (stdio transport). The principal comes from
the ``CATALOG_PRINCIPAL`` environment variable set by the host that launches
the server, never from the model, so an agent cannot claim more access than
the identity it runs as.
"""

from __future__ import annotations

import os
from dataclasses import asdict
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP

from agentic_catalog.models import Catalog
from agentic_catalog.policy import table_access
from agentic_catalog.query import QueryRejected, run_query
from agentic_catalog.search import search
from agentic_catalog.warehouse import connect

CATALOG_PATH = Path(os.environ.get("CATALOG_PATH", Path(__file__).parents[2] / "catalog" / "catalog.yaml"))


def create_server(catalog: Catalog | None = None, principal: str | None = None) -> FastMCP:
    catalog = catalog or Catalog.from_yaml(CATALOG_PATH)
    principal = principal or os.environ.get("CATALOG_PRINCIPAL", "analyst-agent")
    con = connect()
    mcp = FastMCP("agentic-data-catalog")

    @mcp.tool()
    def search_tables(query: str, limit: int = 5) -> list[dict[str, Any]]:
        """Find tables for a question in plain words. Prefer results from the `mart` layer."""
        return [asdict(h) for h in search(catalog, query, limit)]

    @mcp.tool()
    def describe_table(table: str) -> dict[str, Any]:
        """Columns, meaning, owner, freshness, quality rules and YOUR access per column."""
        t = catalog.table(table)
        access = table_access(catalog, principal, table)
        return {
            "table": t.name,
            "description": t.description,
            "owner": t.owner,
            "layer": t.layer,
            "freshness_minutes": t.freshness_minutes,
            "quality_rules": list(t.quality),
            "columns": [
                {
                    "name": c.name,
                    "type": c.type,
                    "description": c.description,
                    "your_access": access[c.name].value,
                }
                for c in t.columns.values()
            ],
        }

    @mcp.tool()
    def get_lineage(table: str) -> dict[str, list[str]]:
        """Upstream sources and downstream consumers of a table."""
        t = catalog.table(table)
        return {"upstream": list(t.upstream), "downstream": catalog.downstream(t.name)}

    @mcp.tool()
    def run_sql(sql: str) -> dict[str, Any]:
        """Run a read-only SELECT. Masked columns come back hashed; denied columns reject the query."""
        try:
            result = run_query(catalog, con, principal, sql)
        except QueryRejected as e:
            return {"error": str(e)}
        return {
            "columns": result.columns,
            "rows": [[str(v) for v in row] for row in result.rows],
            "masked_columns": result.masked_columns,
        }

    return mcp


def main() -> None:
    create_server().run()


if __name__ == "__main__":
    main()
