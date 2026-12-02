"""ropeyard-04 失败测甲：已结批机次禁止再插入 formal 捻度读数。

口径锁死甲写法：结批只读校验与正式读数写入必须同一数据库事务拦截；
失败时 twist_readings 保持零新增行；补记攻击须留可见拒写痕（操作审计页可查）。
"""
from __future__ import annotations

import pytest

from backend import audit_svc, twist_svc
from backend.rules import RuleError

SEED_CLOSED_RUN = 1  # RUN-2401，种子中已结批盖戳


def test_closed_run_rejects_formal_backfill_with_visible_trace(f04_conn):
    """已结批机次补记正式读数：整笔拒写、正式读数零新增行、拒写痕可见。"""
    conn = f04_conn
    run = twist_svc.get_run(conn, SEED_CLOSED_RUN)
    assert int(run["closed"]) == 1, "种子机次应已结批"
    before = len(twist_svc.list_readings(conn, SEED_CLOSED_RUN))

    with pytest.raises(RuleError, match="已结批"):
        twist_svc.add_reading(conn, SEED_CLOSED_RUN, 12.5, 120.0, "twister")

    after = len(twist_svc.list_readings(conn, SEED_CLOSED_RUN))
    assert after == before, "正式读数表必须保持零新增行"

    traces = audit_svc.search(conn, entity=f"run:{SEED_CLOSED_RUN}", action="reading_rejected")
    assert traces, "补记攻击须在审计留可见拒写痕（reading_rejected）"
    assert any("已结批" in t["detail"] for t in traces), "拒写痕须载明结批拒写原因"


def test_incident_fixture_leaves_no_post_close_formal_row(
    closed_run_still_backfills_formal_reading,
):
    """夹具「已结批机次仍补正式读数」：结批戳与读数序不得错位。"""
    outcome = closed_run_still_backfills_formal_reading()
    assert outcome.status == "已结批"
    assert outcome.readings_at_close is not None
    assert outcome.readings_final == outcome.readings_at_close, (
        f"结批瞬间读数序={outcome.readings_at_close}，"
        f"终态读数序={outcome.readings_final}：已结批机次被补进正式读数"
    )


def test_open_run_backfill_still_accepted(f04_conn, fresh_closable_run):
    """健康度：未结批机次正常补记不受影响，防过度封堵。"""
    run_id = fresh_closable_run()
    before = len(twist_svc.list_readings(f04_conn, run_id))
    item = twist_svc.add_reading(f04_conn, run_id, 12.5, 119.0, "twister")
    assert int(item["seq"]) == before + 1
    assert len(twist_svc.list_readings(f04_conn, run_id)) == before + 1
