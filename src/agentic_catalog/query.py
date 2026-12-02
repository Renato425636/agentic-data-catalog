"""Policy-enforcing query gateway.

Agents send SQL; the gateway parses it, refuses anything that is not a single
read-only SELECT, resolves every referenced column, checks it against the
caller's grants, rewrites masked columns to a hash, and caps the row count.
The agent cannot bypass masking by aliasing a column or using ``SELECT *``,
because the check runs on the parsed tree, not on the text.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import duckdb
import sqlglot
from sqlglot import exp

from agentic_catalog.models import Catalog
from agentic_catalog.policy import Access, column_access

MAX_ROWS = 200


class QueryRejected(Exception):
    """The query is not allowed for this principal. The message says why."""


@dataclass
class QueryResult:
    columns: list[str]
    rows: list[tuple[Any, ...]]
    masked_columns: list[str] = field(default_factory=list)
    sql_executed: str = ""


def _table_name(t: exp.Table) -> str:
    return f"{t.db}.{t.name}".lower() if t.db else t.name.lower()


def _expand_stars(tree: exp.Select, catalog: Catalog, aliases: dict[str, str]) -> None:
    """Replace ``*`` and ``t.*`` with explicit columns so every column is checked."""
    new: list[exp.Expression] = []
    for proj in tree.expressions:
        star_table: str | None = None
        if isinstance(proj, exp.Star):
            star_table = "*"
        elif isinstance(proj, exp.Column) and isinstance(proj.this, exp.Star):
            star_table = proj.table.lower()
        if star_table is None:
            new.append(proj)
            continue
        for alias, table in aliases.items():
            if star_table not in ("*", alias):
                continue
            for col in catalog.table(table).columns:
                new.append(exp.column(col, table=alias))
    tree.set("expressions", new)


def run_query(catalog: Catalog, con: duckdb.DuckDBPyConnection, principal: str, sql: str) -> QueryResult:
    try:
        statements = sqlglot.parse(sql, read="duckdb")
    except sqlglot.errors.ParseError as e:
        raise QueryRejected(f"could not parse SQL: {e}") from None
    if len(statements) != 1 or not isinstance(statements[0], exp.Select):
        raise QueryRejected("only a single SELECT statement is allowed")
    tree = statements[0]
    if tree.find(exp.Insert, exp.Update, exp.Delete, exp.Drop, exp.Create, exp.Alter, exp.Command):
        raise QueryRejected("only read-only queries are allowed")

    aliases: dict[str, str] = {}
    for t in tree.find_all(exp.Table):
        name = _table_name(t)
        if name not in catalog.tables:
            raise QueryRejected(f"table {name} is not in the catalog")
        aliases[(t.alias or t.name).lower()] = name

    _expand_stars(tree, catalog, aliases)

    masked: list[str] = []
    for col in list(tree.find_all(exp.Column)):
        name = col.name.lower()
        if col.table:
            candidates = [aliases.get(col.table.lower())]
        else:
            candidates = [t for t in aliases.values() if name in catalog.table(t).columns]
        tables = [t for t in candidates if t and name in catalog.table(t).columns]
        if not tables:
            continue  # alias of an expression, not a catalog column
        decision = column_access(catalog, principal, tables[0], name)
        if decision.access is Access.DENIED:
            raise QueryRejected(
                f"{principal} may not read {tables[0]}.{name} ({decision.sensitivity.name.lower()})"
            )
        if decision.access is Access.MASKED:
            # Only the outermost select list is rewritten; masked columns used in
            # WHERE/JOIN would leak through comparisons, so they are refused.
            if not isinstance(col.parent, exp.Select | exp.Alias):
                raise QueryRejected(
                    f"{tables[0]}.{name} is masked for {principal} and cannot be filtered or joined on"
                )
            out_name = col.parent.alias if isinstance(col.parent, exp.Alias) else col.name
            hashed = exp.Anonymous(this="sha256", expressions=[exp.cast(col.copy(), "VARCHAR")])
            target = col.parent if isinstance(col.parent, exp.Alias) else col
            target.replace(exp.alias_(hashed, out_name))
            masked.append(f"{tables[0]}.{name}")

    limit = tree.args.get("limit")
    if limit is None or int(limit.expression.name) > MAX_ROWS:
        tree = tree.limit(MAX_ROWS)

    final_sql = tree.sql(dialect="duckdb")
    rel = con.execute(final_sql)
    columns = [d[0] for d in rel.description or []]
    return QueryResult(
        columns=columns, rows=rel.fetchall(), masked_columns=sorted(set(masked)), sql_executed=final_sql
    )
