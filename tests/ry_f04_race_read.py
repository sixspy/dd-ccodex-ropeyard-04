"""ropeyard-04 争用失败测：结批与补记互斥下的读数序对齐。

结批盖戳与正式读数写入必须互斥（同一把机次锁、同一数据库事务拦截）：
交织窗口内第二路正式补记若仍成功落库，本测维持失败。
"""
from __future__ import annotations

import threading

import pytest

from backend import audit_svc, twist_svc
from backend.rules import RuleError


def test_close_and_backfill_are_mutually_exclusive(closed_run_still_backfills_formal_reading):
    """结批×补记交织：要么补记先于结批落库，要么被拒；不得结批后再进正式读数。"""
    outcome = closed_run_still_backfills_formal_reading()
    assert outcome.status == "已结批"
    assert outcome.readings_at_close is not None
    assert outcome.readings_final == outcome.readings_at_close, (
        "结批读数未互斥：结批戳生效后正式读数表仍新增行 "
        f"({outcome.readings_at_close} -> {outcome.readings_final})"
    )


def test_second_backfill_after_close_fails_with_trace(
    f04_conn, closed_run_still_backfills_formal_reading
):
    """互斥落闸后第二路正式补记：必须拒写、零新增行、留可见拒写痕；成功则维持失败。"""
    outcome = closed_run_still_backfills_formal_reading()
    conn = f04_conn
    run_id = outcome.run_id
    assert int(twist_svc.get_run(conn, run_id)["closed"]) == 1

    before = len(twist_svc.list_readings(conn, run_id))
    with pytest.raises(RuleError):
        twist_svc.add_reading(conn, run_id, 12.5, 123.0, "twister")
    after = len(twist_svc.list_readings(conn, run_id))
    assert after == before, "第二路正式补记仍成功落库，维持失败"

    traces = audit_svc.search(conn, entity=f"run:{run_id}", action="reading_rejected")
    assert traces, "第二路补记被拒须留可见拒写痕"


def test_same_actor_concurrent_readings_serialize(f04_conn, fresh_closable_run):
    """同账号并发补记同一机次：写临界区串行，全部安全落库，读数序连续无撞号。"""
    run_id = fresh_closable_run()
    conn = f04_conn
    before = len(twist_svc.list_readings(conn, run_id))
    gate = threading.Barrier(4)
    wins: list[dict] = []
    unexpected: list[BaseException] = []

    def attempt() -> None:
        gate.wait(10)
        try:
            wins.append(twist_svc.add_reading(conn, run_id, 12.5, 121.0, "twister"))
        except BaseException as e:  # 撞键、游标错位等一律算失败
            unexpected.append(e)

    threads = [threading.Thread(target=attempt) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)

    assert not unexpected, f"争用不得外溢非业务异常: {unexpected}"
    assert len(wins) == 4, f"串行后并发补记应全部安全落库，实际 {len(wins)}"
    readings = twist_svc.list_readings(conn, run_id)
    assert len(readings) == before + 4
    assert [int(r["seq"]) for r in readings] == list(range(1, before + 5)), "读数序须连续无撞号"
