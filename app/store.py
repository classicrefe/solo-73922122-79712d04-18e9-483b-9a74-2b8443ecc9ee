"""SQLite 持久化：每盘磁带一条记录，操作单按 seq 顺序存 JSON。

每盘最多 MAX_OPS 条操作，由应用层在追加前检查；
(tape_id, seq) 主键保证顺序唯一。所有查询都按操作单整体重算，
因此库里只存操作单，不存派生状态。
"""
from __future__ import annotations

import json
import os
import sqlite3

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tapes (
    id   INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS operations (
    tape_id INTEGER NOT NULL REFERENCES tapes (id),
    seq     INTEGER NOT NULL,
    body    TEXT NOT NULL,
    PRIMARY KEY (tape_id, seq)
);
"""


def _db_path() -> str:
    return os.environ.get("TAPE_DB", "tapes.db")


def _connect() -> sqlite3.Connection:
    path = _db_path()
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    con = sqlite3.connect(path)
    con.execute("PRAGMA foreign_keys = ON")
    return con


def init_db() -> None:
    with _connect() as con:
        con.executescript(_SCHEMA)


def create_tape(name: str) -> int:
    with _connect() as con:
        cur = con.execute("INSERT INTO tapes (name) VALUES (?)", (name,))
        return int(cur.lastrowid)


def tape_exists(tape_id: int) -> bool:
    with _connect() as con:
        row = con.execute(
            "SELECT 1 FROM tapes WHERE id = ?", (tape_id,)
        ).fetchone()
    return row is not None


def get_tape(tape_id: int) -> dict | None:
    with _connect() as con:
        row = con.execute(
            "SELECT id, name FROM tapes WHERE id = ?", (tape_id,)
        ).fetchone()
    if row is None:
        return None
    return {"tape_id": row[0], "name": row[1]}


def list_tapes() -> list[dict]:
    with _connect() as con:
        rows = con.execute(
            "SELECT t.id, t.name, COUNT(o.seq) "
            "FROM tapes t LEFT JOIN operations o ON o.tape_id = t.id "
            "GROUP BY t.id, t.name ORDER BY t.id"
        ).fetchall()
    return [
        {"tape_id": r[0], "name": r[1], "operations_used": r[2]} for r in rows
    ]


def get_ops(tape_id: int) -> list[dict]:
    """按 seq 顺序返回操作单（JSON 解码后的 dict 列表）。"""
    with _connect() as con:
        rows = con.execute(
            "SELECT body FROM operations WHERE tape_id = ? ORDER BY seq",
            (tape_id,),
        ).fetchall()
    return [json.loads(r[0]) for r in rows]


def append_op(tape_id: int, op: dict) -> int:
    """追加一条操作，返回其 1 起始的序号。"""
    with _connect() as con:
        row = con.execute(
            "SELECT COALESCE(MAX(seq), 0) + 1 FROM operations WHERE tape_id = ?",
            (tape_id,),
        ).fetchone()
        seq = int(row[0])
        con.execute(
            "INSERT INTO operations (tape_id, seq, body) VALUES (?, ?, ?)",
            (tape_id, seq, json.dumps(op, ensure_ascii=False)),
        )
    return seq


def replace_op(tape_id: int, seq: int, op: dict) -> None:
    """更正：原位替换第 seq 条操作。"""
    with _connect() as con:
        con.execute(
            "UPDATE operations SET body = ? WHERE tape_id = ? AND seq = ?",
            (json.dumps(op, ensure_ascii=False), tape_id, seq),
        )
