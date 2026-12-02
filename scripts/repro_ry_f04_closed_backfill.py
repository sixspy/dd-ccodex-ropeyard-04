"""ropeyard-04 事故复现夹具：「已结批机次仍补正式读数」。

场景：机次结批盖戳（close_run）与值班补记捻度读数（add_reading）并发交织。
补记线程在「结批只读校验通过」之后、「正式读数 INSERT」之前被屏障拦住，
主线此时完成结批盖戳；屏障放行后补记线程继续落库。

期望（修堵后）：结批与补记互斥，已结批机次的正式读数表零新增行，且留可见拒写痕。
事故（修复前）：补记读数落在结批戳之后，twist_readings 多出一行 —— 结批戳与读数序错位。

用法：.venv/bin/python scripts/repro_ry_f04_closed_backfill.py
退出码：0=未复现（已堵住），1=事故复现（仍存在结批后补记）。
"""
from __future__ import annotations

import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend import twist_svc  # noqa: E402
from backend.db import bootstrap  # noqa: E402
from backend.rules import RuleError  # noqa: E402

BACKFILL_THREAD = "ry-f04-backfill"


def main() -> int:
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    conn = bootstrap(Path(tmp.name))

    # 备一台可结批机次：两笔读数，满足结批门槛
    run = twist_svc.open_run(conn, "RUN-F04-REPRO", 4, 1, 12.5, [1, 2], "foreman", "ropeyard-04复现")
    run_id = int(run["id"])
    twist_svc.add_reading(conn, run_id, 12.4, 120.0, "twister")
    twist_svc.add_reading(conn, run_id, 12.6, 121.0, "twister")
    conn.commit()
    n_before = len(twist_svc.list_readings(conn, run_id))

    entered = threading.Event()
    proceed = threading.Event()
    orig_now = twist_svc._now

    def gated_now() -> str:
        # 只在补记线程内、校验通过之后拦一道，模拟结批与补记的交织窗口
        if threading.current_thread().name == BACKFILL_THREAD:
            entered.set()
            proceed.wait(10)
        return orig_now()

    twist_svc._now = gated_now  # type: ignore[assignment]
    outcome: dict[str, object] = {}

    def backfill() -> None:
        try:
            outcome["reading"] = twist_svc.add_reading(conn, run_id, 12.5, 122.0, "twister")
        except RuleError as e:
            outcome["error"] = str(e)

    def close() -> None:
        try:
            twist_svc.close_run(conn, run_id, "foreman")
            closed = twist_svc.get_run(conn, run_id)
            if closed and int(closed["closed"]):
                outcome["n_at_close"] = len(twist_svc.list_readings(conn, run_id))
        except RuleError as e:
            outcome["close_error"] = str(e)

    t_read = threading.Thread(target=backfill, name=BACKFILL_THREAD)
    t_close = threading.Thread(target=close, name="ry-f04-close")
    try:
        t_read.start()
        entered.wait(10)  # 补记已通过结批校验，正停在落库前
        t_close.start()
        t_close.join(timeout=0.5)  # 修复前：结批抢先落戳；修复后：结批阻塞在写闸上
        proceed.set()
        t_read.join(10)
        t_close.join(10)
    finally:
        twist_svc._now = orig_now  # type: ignore[assignment]

    close_err = outcome.get("close_error")
    n_at_close = outcome.get("n_at_close")
    run_after = twist_svc.get_run(conn, run_id)
    if close_err and not int(run_after["closed"]):
        # 互斥生效：结批被锁拦下，补记落在结批之前；现在补盖戳
        twist_svc.close_run(conn, run_id, "foreman")
        run_after = twist_svc.get_run(conn, run_id)
        n_at_close = len(twist_svc.list_readings(conn, run_id))  # 以生效结批戳为准
    if n_at_close is None:
        n_at_close = len(twist_svc.list_readings(conn, run_id))
    conn.commit()

    readings = twist_svc.list_readings(conn, run_id)
    n_final = len(readings)
    closed_at = run_after["closed_at"]
    late = [r for r in readings if int(r["seq"]) > n_at_close]

    print(f"机次 {run_after['run_code']} 状态={run_after['status']} 结批戳={closed_at}")
    print(f"结批瞬间读数序={n_at_close} 终态读数序={n_final} 开跑前基数={n_before}")
    if close_err:
        print(f"结批被互斥拦下: {close_err}")
    if "error" in outcome:
        print(f"补记被拒: {outcome['error']}")
    for r in readings:
        mark = "  <== 结批戳之后落库" if int(r["seq"]) > n_at_close else ""
        print(f"  seq={r['seq']} tpi={r['tpi_value']} captured_at={r['captured_at']}{mark}")

    misaligned = n_final > n_at_close
    if misaligned:
        print("事故复现：已结批机次仍补正式读数（结批戳与读数序错位）")
        return 1
    print("未复现：结批后正式读数零新增，读数序与结批戳对齐")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
