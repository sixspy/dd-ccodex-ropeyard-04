"""ropeyard-04 共享夹具：隔离库、可结批机次、「已结批机次仍补正式读数」事故夹具。"""
from __future__ import annotations

import itertools
import os
import sys
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend import twist_svc  # noqa: E402
from backend.db import bootstrap  # noqa: E402
from backend.rules import RuleError  # noqa: E402

BACKFILL_THREAD = "ry-f04-backfill"
_RUN_SEQ = itertools.count(1)  # 跨用例递增，保证同库内机次号唯一


@pytest.fixture(scope="module")
def f04_conn():
    """每测试模块一座隔离库，避免污染母仓 data/ 与邻用例。"""
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    conn = bootstrap(Path(tmp.name))
    yield conn
    conn.close()
    os.unlink(tmp.name)


@pytest.fixture
def fresh_closable_run(f04_conn):
    """开一台带两笔读数、满足结批门槛的新机次，返回 run_id。"""

    def _make() -> int:
        code = f"RUN-F04-{next(_RUN_SEQ):03d}"
        run = twist_svc.open_run(f04_conn, code, 4, 1, 12.5, [1, 2], "foreman", "ropeyard-04")
        run_id = int(run["id"])
        twist_svc.add_reading(f04_conn, run_id, 12.4, 120.0, "twister")
        twist_svc.add_reading(f04_conn, run_id, 12.6, 121.0, "twister")
        return run_id

    return _make


@pytest.fixture
def closed_run_still_backfills_formal_reading(f04_conn, fresh_closable_run, monkeypatch):
    """夹具「已结批机次仍补正式读数」。

    补记线程在结批只读校验通过之后、正式读数落库之前被屏障拦住；
    结批线程同时压上——修复前它抢先落戳，修复后它阻塞在写序列化闸上。
    返回交织结局：结批瞬间读数序 vs 终态读数序、两路报错、结批戳。
    """

    def _run() -> SimpleNamespace:
        conn = f04_conn
        run_id = fresh_closable_run()
        entered = threading.Event()
        proceed = threading.Event()
        orig_now = twist_svc._now

        def gated_now() -> str:
            if threading.current_thread().name == BACKFILL_THREAD:
                entered.set()
                proceed.wait(10)
            return orig_now()

        monkeypatch.setattr(twist_svc, "_now", gated_now)
        box: dict[str, object] = {}

        def backfill() -> None:
            try:
                box["reading"] = twist_svc.add_reading(conn, run_id, 12.5, 122.0, "twister")
            except RuleError as e:
                box["error"] = str(e)

        def close() -> None:
            try:
                twist_svc.close_run(conn, run_id, "foreman")
                closed = twist_svc.get_run(conn, run_id)
                if closed and int(closed["closed"]):
                    box["readings_at_close"] = len(twist_svc.list_readings(conn, run_id))
            except RuleError as e:
                box["close_error"] = str(e)

        t_read = threading.Thread(target=backfill, name=BACKFILL_THREAD)
        t_close = threading.Thread(target=close, name="ry-f04-close")
        t_read.start()
        assert entered.wait(10), "补记线程未进入落库窗口"
        t_close.start()
        t_close.join(timeout=0.5)  # 修复前：结批抢先落戳；修复后：结批阻塞在写闸上
        proceed.set()
        t_read.join(10)
        t_close.join(10)

        run_after = twist_svc.get_run(conn, run_id)
        if not int(run_after["closed"]):
            # 结批被互斥拦下：补记落在结批之前属合法，补盖戳收尾
            twist_svc.close_run(conn, run_id, "foreman")
            run_after = twist_svc.get_run(conn, run_id)
            box["readings_at_close"] = len(twist_svc.list_readings(conn, run_id))

        return SimpleNamespace(
            run_id=run_id,
            close_error=box.get("close_error"),
            backfill_error=box.get("error"),
            backfill_reading=box.get("reading"),
            readings_at_close=box.get("readings_at_close"),
            readings_final=len(twist_svc.list_readings(conn, run_id)),
            closed_at=run_after["closed_at"],
            status=run_after["status"],
        )

    return _run
