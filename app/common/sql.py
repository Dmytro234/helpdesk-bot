"""Мінімальний завантажувач іменованих запитів із .sql-файлів.

SQL живе у файлах, де його зручно читати й запускати в psql,
а Python бере його за іменем:  load_queries("reports.sql")["summary"].
"""
import re
from functools import lru_cache
from pathlib import Path

QUERIES_DIR = Path(__file__).resolve().parents[2] / "db" / "queries"
_NAME_RE = re.compile(r"^--\s*name:\s*(\w+)\s*$", re.MULTILINE)


@lru_cache
def load_queries(filename: str) -> dict[str, str]:
    text = (QUERIES_DIR / filename).read_text(encoding="utf-8")
    parts = _NAME_RE.split(text)  # [преамбула, name1, sql1, name2, sql2, ...]
    return {name: sql.strip() for name, sql in zip(parts[1::2], parts[2::2])}
