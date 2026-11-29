"""設定檔安全讀寫工具。"""

from __future__ import annotations

from contextlib import closing
import json
import os
import shutil
import sqlite3
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Iterable

GLOBAL_DB_LOCK = threading.Lock()

QUESTIONS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS questions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    question TEXT UNIQUE NOT NULL,
    option_a TEXT,
    option_b TEXT,
    option_c TEXT,
    option_d TEXT,
    answer TEXT
)
"""


def write_json_atomically(path: str | Path, data: Any, *, scrub_backup: bool = False) -> None:
    """安全寫入 JSON，防毒鎖檔時短重試，保留上一版並避免中斷時毀損原檔。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    backup_path = target.with_suffix(target.suffix + ".bak")
    temp_path: Path | None = None

    try:
        fd, raw_temp_path = tempfile.mkstemp(
            prefix=f".{target.name}.", suffix=".tmp", dir=target.parent
        )
        temp_path = Path(raw_temp_path)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=4)
            handle.flush()
            os.fsync(handle.fileno())

        if target.exists() and not scrub_backup:
            try:
                shutil.copy2(target, backup_path)
            except OSError:
                pass

        last_exc: Exception | None = None
        for attempt in range(5):
            try:
                os.replace(temp_path, target)
                temp_path = None
                last_exc = None
                break
            except PermissionError as exc:
                last_exc = exc
                if attempt < 4:
                    time.sleep(0.1)
        if last_exc is not None:
            raise last_exc

        if scrub_backup and backup_path.exists():
            try:
                backup_path.unlink()
            except OSError:
                pass
    finally:
        if temp_path and temp_path.exists():
            try:
                temp_path.unlink()
            except OSError:
                pass


def get_db_connection(db_path: str | Path = "questions.db", timeout: float = 30.0) -> sqlite3.Connection:
    """取得設定好的 SQLite 資料庫連線（啟用 WAL 模式與超時保護）。"""
    conn = sqlite3.connect(str(db_path), timeout=timeout)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=30000;")
        conn.execute("PRAGMA synchronous=NORMAL;")
    except Exception:
        pass
    return conn


def upsert_questions_to_sqlite(
    db_path: str | Path,
    rows: Iterable[tuple[str, str, str, str, str, str]],
) -> int:
    """在共用執行緒鎖與交易保護下寫入題庫，回傳本次新增筆數。"""
    items = [r for r in rows if r and r[0]]
    if not items:
        return 0
    added = 0
    with GLOBAL_DB_LOCK:
        with closing(get_db_connection(db_path, timeout=30.0)) as conn:
            with conn:
                conn.execute(QUESTIONS_TABLE_SQL)
                for q_text, opt_a, opt_b, opt_c, opt_d, answer in items:
                    existing = conn.execute(
                        "SELECT 1 FROM questions WHERE question = ?", (q_text,)
                    ).fetchone()
                    if existing:
                        conn.execute(
                            "UPDATE questions SET option_a = COALESCE(NULLIF(?, ''), option_a), "
                            "option_b = COALESCE(NULLIF(?, ''), option_b), "
                            "option_c = COALESCE(NULLIF(?, ''), option_c), "
                            "option_d = COALESCE(NULLIF(?, ''), option_d), "
                            "answer = ? WHERE question = ?",
                            (opt_a, opt_b, opt_c, opt_d, answer, q_text),
                        )
                    else:
                        conn.execute(
                            "INSERT INTO questions (question, option_a, option_b, option_c, option_d, answer) "
                            "VALUES (?, ?, ?, ?, ?, ?)",
                            (q_text, opt_a, opt_b, opt_c, opt_d, answer),
                        )
                        added += 1
    return added
