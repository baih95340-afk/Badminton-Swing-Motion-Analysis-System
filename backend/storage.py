"""SQLite 历史记录。只用标准库，Python 3.8 可直接运行。

app.py 的调用约定：
    save_record(video_name=..., features=..., verdict=..., source=...) -> int
    latest() -> dict | None
    list_records(limit) -> list[dict]

数据库默认放在项目根 data/records.db；运行后生成，不进仓库。
"""

import json
import os
import sqlite3
from datetime import datetime

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_DB_PATH = os.path.join(_PROJECT_ROOT, "data", "records.db")


def _connect():
    directory = os.path.dirname(_DB_PATH)
    if directory and not os.path.isdir(directory):
        os.makedirs(directory)
    conn = sqlite3.connect(_DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            video_name TEXT NOT NULL,
            source TEXT NOT NULL,
            features TEXT NOT NULL,
            verdict TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    return conn


def _row_to_dict(row):
    if row is None:
        return None
    return {
        "id": row["id"],
        "video_name": row["video_name"],
        "source": row["source"],
        "features": json.loads(row["features"]),
        "verdict": json.loads(row["verdict"]),
        "created_at": row["created_at"],
    }


def save_record(video_name, features, verdict, source):
    """插入一条分析记录，返回自增 id。"""
    conn = _connect()
    try:
        cur = conn.execute(
            "INSERT INTO records (video_name, source, features, verdict, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                str(video_name),
                str(source),
                json.dumps(features, ensure_ascii=False),
                json.dumps(verdict, ensure_ascii=False),
                datetime.now().isoformat(timespec="seconds"),
            ),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def latest():
    """最近一次分析结果；没有任何记录时返回 None。"""
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT * FROM records ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return _row_to_dict(row)
    finally:
        conn.close()


def list_records(limit):
    """按时间倒序返回最多 limit 条记录。"""
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM records ORDER BY id DESC LIMIT ?", (int(limit),)
        ).fetchall()
        return [_row_to_dict(row) for row in rows]
    finally:
        conn.close()


if __name__ == "__main__":
    # 自测：临时库插入并读回，不碰真实 data/records.db
    import tempfile

    original = _DB_PATH
    fd, temp_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    os.unlink(temp_path)
    _DB_PATH = temp_path
    try:
        record_id = save_record(
            video_name="自测.mp4",
            features={"swing_arc": 120.0, "stability": 0.95},
            verdict={"total": 100.0, "level": "优秀", "tips": [], "hits": ["all_good"]},
            source="synthetic",
        )
        assert record_id == 1, record_id
        row = latest()
        assert row is not None and row["id"] == 1, row
        assert row["features"]["swing_arc"] == 120.0, row
        assert row["verdict"]["level"] == "优秀", row
        history = list_records(5)
        assert len(history) == 1 and history[0]["source"] == "synthetic", history
        print("storage self-test passed, id =", record_id)
    finally:
        _DB_PATH = original
        if os.path.exists(temp_path):
            os.unlink(temp_path)
