"""ropeyard-04 并发双请求脚本：结批×补记争用现场（race_ry_f04_read）。

对运行中的缆绳捻制台并发打两路请求——一路「结批盖戳」、一路「补记捻度读数」，
随后对账：审计痕 close_run 落戳时的读数序 N，与机次终态读数序 M。
M > N 即「已结批机次仍补正式读数」（结批戳与读数序错位）。

用法：
    ROPEYARD_BASE=http://127.0.0.1:12840 .venv/bin/python scripts/race_ry_f04_read.py [轮数]
退出码：0 = 互斥生效、读数序与结批戳对齐；1 = 发现结批后补记错位。
"""
from __future__ import annotations

import os
import re
import sys
import threading

import httpx

BASE = os.environ.get("ROPEYARD_BASE", "http://127.0.0.1:12840")
ROUNDS = int(sys.argv[1]) if len(sys.argv) > 1 else 8
BURST_READINGS = 5


def login(client: httpx.Client) -> dict[str, str]:
    r = client.post("/api/login", json={"username": "foreman", "password": "rope-demo"})
    r.raise_for_status()
    return {"X-Token": r.json()["token"]}


def one_round(client: httpx.Client, headers: dict[str, str], idx: int) -> dict:
    code = f"RUN-RACE-{os.getpid()}-{idx}"
    run = client.post(
        "/api/twist/runs",
        headers=headers,
        json={
            "run_code": code,
            "machine_id": 4,
            "lot_id": 1,
            "target_tpi": 12.5,
            "spool_ids": [1, 2],
            "note": "race_ry_f04_read",
        },
    ).json()["item"]
    run_id = run["id"]
    for tpi in (12.4, 12.6):
        r = client.post(
            f"/api/twist/runs/{run_id}/readings",
            headers=headers,
            json={"tpi_value": tpi, "tension_n": 120.0},
        )
        assert r.status_code == 200, r.text

    results: list[tuple[str, int, str]] = []
    lock = threading.Lock()
    gate = threading.Barrier(BURST_READINGS + 1)

    def fire(label: str, fn) -> None:
        gate.wait(10)  # 同闸放行，逼出结批×补记交织窗口
        resp = fn()
        with lock:
            results.append((label, resp.status_code, resp.text))

    threads = [
        threading.Thread(
            target=fire,
            args=("close", lambda: client.post(f"/api/twist/runs/{run_id}/close", headers=headers)),
        )
    ]
    for k in range(BURST_READINGS):
        threads.append(
            threading.Thread(
                target=fire,
                args=(
                    f"read{k}",
                    lambda: client.post(
                        f"/api/twist/runs/{run_id}/readings",
                        headers=headers,
                        json={"tpi_value": 12.5, "tension_n": 121.0},
                    ),
                ),
            )
        )
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    # 结批若被互斥拦下（锁被占用），补记已落定，按现场规程补盖戳
    detail = client.get(f"/api/twist/runs/{run_id}", headers=headers).json()["data"]
    if not int(detail["run"]["closed"]):
        client.post(f"/api/twist/runs/{run_id}/close", headers=headers)
        detail = client.get(f"/api/twist/runs/{run_id}", headers=headers).json()["data"]

    audits = client.get("/api/audit", headers=headers, params={"entity": code}).json()["items"]
    close_marks = [a for a in audits if a["action"] == "close_run"]
    n_at_close = None
    if close_marks:
        m = re.search(r"readings=(\d+)", close_marks[-1]["detail"])
        n_at_close = int(m.group(1)) if m else None
    rejected = client.get(
        "/api/audit", headers=headers, params={"entity": f"run:{run_id}", "action": "reading_rejected"}
    ).json()["items"]
    final_n = len(detail["readings"])
    return {
        "code": code,
        "closed": bool(int(detail["run"]["closed"])),
        "n_at_close": n_at_close,
        "final_n": final_n,
        "rejected_traces": len(rejected),
        "responses": sorted(results),
        "misaligned": n_at_close is not None and final_n > n_at_close,
    }


def main() -> int:
    bad = 0
    with httpx.Client(base_url=BASE, timeout=15.0) as client:
        headers = login(client)
        for i in range(ROUNDS):
            out = one_round(client, headers, i)
            flag = "错位!" if out["misaligned"] else "对齐"
            print(
                f"[{out['code']}] 结批={out['closed']} 落戳读数序={out['n_at_close']} "
                f"终态读数序={out['final_n']} 拒写痕={out['rejected_traces']} -> {flag}"
            )
            for label, status, _ in out["responses"]:
                print(f"    {label}: HTTP {status}")
            if out["misaligned"]:
                bad += 1
    if bad:
        print(f"争用结果：{bad}/{ROUNDS} 轮结批后仍补进正式读数（事故）")
        return 1
    print(f"争用结果：{ROUNDS} 轮全部对齐，结批后正式读数零新增")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
