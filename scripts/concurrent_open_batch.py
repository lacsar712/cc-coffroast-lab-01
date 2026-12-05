# -*- coding: utf-8 -*-
"""并发双请求脚本：两路 HTTP 同时抢开同一生豆号烘焙批。

验收（甲案门闩）：
- 同一生豆号双端抢开批：恰一路 200 成功，另一路 400 拒因，库内仅一条，禁止双写。
- 草稿生豆硬开批：HTTP 400 拒回刷，烘焙计数不增，生豆册仍草稿。
- 生豆册与烘焙列表跨表影子对账：烘焙侧引用的生豆号在生豆册均为“正式”。

用法：
  PYTHONPATH=backend python scripts/concurrent_open_batch.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import urllib.request
import urllib.error
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

PORT = int(os.environ.get("SMOKE_PORT", "13901"))
BASE = f"http://127.0.0.1:{PORT}"


def _req(method: str, path: str, token: str | None = None, body: dict | None = None):
    url = BASE + path
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Coffroast-Token"] = token
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def _wait_ready(timeout: float = 25.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(BASE + "/login", timeout=3) as resp:
                if resp.status == 200:
                    return
        except Exception:
            time.sleep(0.3)
    raise RuntimeError("服务未在超时内就绪")


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="coffroast_race_")
    os.environ["COFFROAST_DATA"] = tmp
    os.environ["LAB_FRONTEND"] = str(Path(__file__).resolve().parents[1] / "frontend")
    os.environ["COFFROAST_PORT"] = str(PORT)

    from waitress import serve
    from main import create_app

    app = create_app()
    t = threading.Thread(
        target=serve,
        kwargs={"app": app, "host": "127.0.0.1", "port": PORT, "threads": 8, "_quiet": True},
        daemon=True,
    )
    t.start()
    _wait_ready()

    # 登录拿写权限令牌
    st, login = _req("POST", "/api/login", body={"username": "dispatcher", "password": "coffroast"})
    assert st == 200 and login.get("token"), login
    token = login["token"]

    # 备一枚已入档（正式）生豆、一枚草稿生豆
    st, ok_bean = _req("POST", "/api/beans", token,
                       {"bean_lot": "BEAN-RACE", "origin": "ORIG-RACE", "kg": 20.0, "status": "正式"})
    assert st == 200, ok_bean
    st, draft_bean = _req("POST", "/api/beans", token,
                          {"bean_lot": "BEAN-DRAFT", "origin": "ORIG-D", "kg": 8.0, "status": "草稿"})
    assert st == 200, draft_bean

    # ---- 两路并发抢开同一生豆号 ----
    barrier = threading.Barrier(2)
    outcomes: list[dict] = []

    def fire(actor: str, batch_no: str) -> None:
        barrier.wait(timeout=15)
        code, payload = _req(
            "POST", "/api/batches", token,
            {"batch_no": batch_no, "bean_lot": "BEAN-RACE", "charge_kg": 5.0},
        )
        outcomes.append({"actor": actor, "code": code, "payload": payload})

    th1 = threading.Thread(target=fire, args=("roaster-1", "BATC-RACE-1"))
    th2 = threading.Thread(target=fire, args=("roaster-2", "BATC-RACE-2"))
    th1.start(); th2.start()
    th1.join(20); th2.join(20)

    codes = sorted(o["code"] for o in outcomes)
    print("[争用] 两路 HTTP 状态码:", codes)
    for o in outcomes:
        print(f"  {o['actor']}: {o['code']} {o['payload'].get('error') or o['payload'].get('item', {}).get('batch_no')}")
    assert codes == [200, 400], f"期望一成一拒，实得 {codes}"

    # 库内对该生豆号恰好一条
    st, listing = _req("GET", "/api/batches", token)
    race_rows = [r for r in listing["items"] if r["bean_lot"] == "BEAN-RACE"]
    print("[对账] BEAN-RACE 烘焙行数:", len(race_rows))
    assert len(race_rows) == 1, "同生豆号双写落库！"

    # ---- 草稿硬开批：拒回刷，计数不增，生豆仍草稿 ----
    before = len(listing["items"])
    st, rej = _req("POST", "/api/batches", token,
                   {"batch_no": "BATC-DRAFT", "bean_lot": "BEAN-DRAFT", "charge_kg": 4.0})
    print("[草稿拒开]", st, rej.get("error"))
    assert st == 400 and "BEAN-DRAFT" in rej["error"]
    st, beans = _req("GET", "/api/beans", token)
    draft = next(b for b in beans["items"] if b["bean_lot"] == "BEAN-DRAFT")
    assert draft["status"] == "草稿", "生豆被开批动作改写，未保持草稿"
    st, listing2 = _req("GET", "/api/batches", token)
    assert len(listing2["items"]) == before, "烘焙计数因草稿开批而增加"

    # ---- 票夹只见已入档侧 ----
    st, elig = _req("GET", "/api/batches/eligible-beans", token)
    elig_lots = {b["bean_lot"] for b in elig["items"]}
    print("[票夹] 可开批生豆:", sorted(elig_lots))
    assert "BEAN-RACE" in elig_lots and "BEAN-DRAFT" not in elig_lots

    # ---- 跨表影子对账：烘焙侧引用生豆均为正式 ----
    bean_status = {b["bean_lot"]: b["status"] for b in beans["items"]}
    for r in listing2["items"]:
        lot = r["bean_lot"]
        if lot in bean_status:  # 种子占位行可能无对应生豆，仅对本脚本涉险号强校验
            assert bean_status[lot] == "正式", f"烘焙侧引用非入档生豆 {lot}"

    print("\n✅ 并发双请求验收通过：一成一拒、无双写、草稿拒开、票夹只挂已入档、跨表对账一致")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
