"""ropeyard-04 失败测乙：捻绳机次页不得把已结批机次映成「可补记」假绿。

结批后读数序只读：后端机次详情载荷必须显式下发只读信号（reading_locked），
捻绳机次页的记读数表单必须按该信号关停——禁止只在页面上糊一句提示了事。
"""
from __future__ import annotations

from pathlib import Path

from backend import twist_svc

ROOT = Path(__file__).resolve().parents[1]
TWIST_BOARD_JS = ROOT / "frontend" / "js" / "views" / "twist_board.js"

SEED_CLOSED_RUN = 1  # RUN-2401 已结批
SEED_OPEN_RUN = 2  # RUN-2402 运转中


def test_run_detail_flags_closed_run_reading_locked(f04_conn):
    """已结批机次的详情载荷须显式标记读数只读，未结批须可补记。"""
    closed = twist_svc.run_detail(f04_conn, SEED_CLOSED_RUN)
    assert closed["reading_locked"] is True, "已结批机次须下发 reading_locked=True"

    opened = twist_svc.run_detail(f04_conn, SEED_OPEN_RUN)
    assert opened["reading_locked"] is False, "运转中机次须下发 reading_locked=False"


def test_twist_board_page_gates_backfill_form_on_lock_flag():
    """机次页记读数表单须按后端只读信号关停，不得对结批机次假绿可补。"""
    src = TWIST_BOARD_JS.read_text(encoding="utf-8")
    assert "detail.reading_locked" in src, "机次页须消费后端 reading_locked 信号"
    assert 'v-if="!detail.reading_locked"' in src, "记读数表单须按 reading_locked 关停"
    assert "只读" in src, "结批机次须明示读数只读而非可补记"


def test_board_payload_exposes_closure_state(f04_conn):
    """健康度：机次看板载荷自带结批态，页面列表可分辨结批与运转。"""
    board = twist_svc.board(f04_conn)
    by_id = {int(r["id"]): r for r in board["recent"]}
    assert int(by_id[SEED_CLOSED_RUN]["closed"]) == 1
    assert int(by_id[SEED_OPEN_RUN]["closed"]) == 0
