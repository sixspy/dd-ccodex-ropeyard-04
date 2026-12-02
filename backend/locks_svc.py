"""争用锁：机次结批、卷盘裁切、配组锁定互斥。"""
from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timezone

from backend.db import row_dict, rows_dict
from backend.rules import RuleError

# 共享连接写序列化：全进程写临界区（含结批、补记、提交）必须串行，
# 否则跨线程同连接会撞出游标错位、撞键、空事务提交等非业务异常。
DB_WRITE = threading.RLock()


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def acquire(conn: sqlite3.Connection, lock_key: str, holder: str, reason: str) -> dict:
    """互斥获取：锁在即拒，不问持锁人——结批与补记等争用双方必须互斥。

    同持锁人并发重入同样视为争用（否则同账号并发请求会整体穿过闸门），
    与并发 INSERT 撞键一并归并为业务拒写而非 500。
    """
    existing = conn.execute("SELECT * FROM yard_locks WHERE lock_key=?", (lock_key,)).fetchone()
    if existing:
        row = row_dict(existing)
        raise RuleError(f"锁被占用: {lock_key} / {row['holder']}")
    try:
        conn.execute(
            "INSERT INTO yard_locks(lock_key,holder,reason,created_at) VALUES(?,?,?,?)",
            (lock_key, holder, reason, _now()),
        )
    except sqlite3.Error as e:
        # 跨线程同连接争用时约束违例可能以 DatabaseError 形态上浮，统一归并为业务拒写
        if "unique" in str(e).lower() or "constraint" in str(e).lower():
            raise RuleError(f"锁被占用: {lock_key}") from e
        raise
    return row_dict(conn.execute("SELECT * FROM yard_locks WHERE lock_key=?", (lock_key,)).fetchone())  # type: ignore[return-value]


def release(conn: sqlite3.Connection, lock_key: str, holder: str) -> None:
    row = conn.execute("SELECT * FROM yard_locks WHERE lock_key=?", (lock_key,)).fetchone()
    if not row:
        return
    if row["holder"] != holder:
        raise RuleError("无权释放他人锁")
    conn.execute("DELETE FROM yard_locks WHERE lock_key=?", (lock_key,))


def list_locks(conn: sqlite3.Connection) -> list[dict]:
    return rows_dict(conn.execute("SELECT * FROM yard_locks ORDER BY id").fetchall())


def run_lock_key(run_id: int) -> str:
    return f"twist-run:{run_id}"


def reel_lock_key(reel_id: int) -> str:
    return f"reel-cut:{reel_id}"


def lot_lock_key(lot_id: int) -> str:
    return f"yarn-lot:{lot_id}"
