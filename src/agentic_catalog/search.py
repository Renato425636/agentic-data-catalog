"""Ranked table search over names, descriptions and column metadata.

A small BM25 implementation keeps the catalog dependency-free and
deterministic, which matters for testing agent behaviour. Curated marts get a
boost so that, given the same match, an agent is steered to the governed
table instead of the raw log.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass

from agentic_catalog.models import Catalog, Table

_TOKEN = re.compile(r"[a-z0-9]+")
_LAYER_BOOST = {"mart": 1.3, "curated": 1.1, "raw": 0.8}
_STOPWORDS = frozenset(
    [
        "a",
        "an",
        "and",
        "the",
        "of",
        "for",
        "in",
        "on",
        "to",
        "by",
        "per",
        "one",
        "row",
        "is",
        "are",
        "with",
        "use",
        "do",
        "not",
        "this",
    ]
)


def tokenize(text: str) -> list[str]:
    return [t for t in _TOKEN.findall(text.lower()) if t not in _STOPWORDS]


def _document(table: Table) -> list[str]:
    parts = [table.name.replace(".", " ").replace("_", " "), table.domain, table.layer, table.description]
    for col in table.columns.values():
        parts += [col.name.replace("_", " "), col.description]
    return tokenize(" ".join(parts))


@dataclass(frozen=True)
class SearchHit:
    table: str
    score: float
    layer: str
    description: str


def search(catalog: Catalog, query: str, limit: int = 5, k1: float = 1.5, b: float = 0.75) -> list[SearchHit]:
    docs = {name: _document(t) for name, t in catalog.tables.items()}
    n = len(docs)
    avg_len = sum(len(d) for d in docs.values()) / max(n, 1)
    df: Counter[str] = Counter()
    for d in docs.values():
        df.update(set(d))

    terms = tokenize(query)
    hits: list[SearchHit] = []
    for name, doc in docs.items():
        tf = Counter(doc)
        score = 0.0
        for term in terms:
            if term not in tf:
                continue
            idf = math.log(1 + (n - df[term] + 0.5) / (df[term] + 0.5))
            freq = tf[term]
            score += idf * freq * (k1 + 1) / (freq + k1 * (1 - b + b * len(doc) / avg_len))
        if score > 0:
            table = catalog.tables[name]
            score *= _LAYER_BOOST.get(table.layer, 1.0)
            hits.append(SearchHit(name, round(score, 4), table.layer, table.description))
    return sorted(hits, key=lambda h: (-h.score, h.table))[:limit]
