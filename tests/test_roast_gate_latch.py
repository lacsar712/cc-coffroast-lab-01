# -*- coding: utf-8 -*-
"""焙入炉门闩红测（甲/乙/丙争用）。

死规矩：生豆未入档（非“正式”）不许开烘焙批。
- 红测甲（batches_svc 写口）：草稿生豆硬开批必须被拒，炉行不增，生豆仍草稿。
- 红测乙（roast_gate 齐套灯）：草稿生豆不得被刷成“可开批”色，开批页只读已入档集合。
- 红测丙（争用/双写）：同一生豆号双端抢开批，至多落一条，禁止双写。
另含 HTTP 拒因钉面、生豆册与烘焙列表影子对账（跨表联查）。

夹具须先挂红：本文件在门闩实现前应当失败，禁止无复现硬改。
"""
from __future__ import annotations

import threading
from pathlib import Path

import pytest

FRONTEND = Path(__file__).resolve().parents[1] / "frontend"


@pytest.fixture()
def lab(tmp_path, monkeypatch):
    monkeypatch.setenv("COFFROAST_DATA", str(tmp_path))
    monkeypatch.setenv("LAB_FRONTEND", str(FRONTEND))
    from seed import seed_data
    seed_data()
    from services import beans_svc, batches_svc, roast_gate
    from db import connect
    return {
        "beans_svc": beans_svc,
        "batches_svc": batches_svc,
        "roast_gate": roast_gate,
        "connect": connect,
    }


def _make_bean(beans_svc, lot, status):
    return beans_svc.create_item(
        {"bean_lot": lot, "origin": "ORIG-" + lot, "kg": 10.0, "status": status},
        "tester",
    )


def _batch_count(connect, lot=None):
    with connect() as conn:
        if lot is None:
            return conn.execute("SELECT COUNT(*) AS c FROM roast_batch").fetchone()["c"]
        row = conn.execute(
            "SELECT COUNT(*) AS c FROM roast_batch WHERE bean_lot=?", (lot,)
        ).fetchone()
        return row["c"]


# ---------------------------------------------------------------------------
# 红测甲：草稿生豆硬开批 → 写口拒，炉行不增，生豆册仍草稿，拒因留痕。
# ---------------------------------------------------------------------------
def test_red_a_draft_bean_cannot_open_batch(lab):
    beans_svc = lab["beans_svc"]
    batches_svc = lab["batches_svc"]
    connect = lab["connect"]

    _make_bean(beans_svc, "BEAN-DRAFT", "草稿")
    before = _batch_count(connect)

    with pytest.raises(ValueError) as ei:
        batches_svc.create_item(
            {"batch_no": "BATC-DRAFT", "bean_lot": "BEAN-DRAFT", "charge_kg": 5.0},
            "roaster-a",
        )
    reason = str(ei.value)
    # 拒因须钉住生豆号与“草稿/未入档/禁开批”语义
    assert "BEAN-DRAFT" in reason
    assert ("草稿" in reason) or ("未入档" in reason)
    assert "禁" in reason or "拒" in reason or "不得" in reason

    # 烘焙正式计数不增（炉行列不上涨）
    assert _batch_count(connect) == before
    assert _batch_count(connect, "BEAN-DRAFT") == 0

    # 生豆入仓详情仍挂草稿，未被开批动作改写
    bean = beans_svc.get_by_lot("BEAN-DRAFT")
    assert bean is not None and bean["status"] == "草稿"

    # 拒因钉在焙房账册（audit_log），列表/详情/账册三面可联读
    with connect() as conn:
        rejects = conn.execute(
            "SELECT * FROM audit_log WHERE action LIKE '%reject%' OR detail LIKE '%拒%' OR detail LIKE '%禁%'"
        ).fetchall()
    assert any("BEAN-DRAFT" in (r["detail"] or "") for r in rejects), "拒因未入审计账册"


def test_red_a_unknown_lot_also_rejected(lab):
    batches_svc = lab["batches_svc"]
    connect = lab["connect"]
    before = _batch_count(connect)
    with pytest.raises(ValueError):
        batches_svc.create_item(
            {"batch_no": "BATC-GHOST", "bean_lot": "BEAN-NOT-EXIST", "charge_kg": 3.0},
            "roaster-a",
        )
    assert _batch_count(connect) == before


def test_red_a_archived_bean_can_open_batch(lab):
    # 对照组：已入档（正式）生豆应能正常开批，证明门闩不是一刀切停摆。
    beans_svc = lab["beans_svc"]
    batches_svc = lab["batches_svc"]
    connect = lab["connect"]
    _make_bean(beans_svc, "BEAN-OK", "正式")
    before = _batch_count(connect)
    item = batches_svc.create_item(
        {"batch_no": "BATC-OK", "bean_lot": "BEAN-OK", "charge_kg": 6.0},
        "roaster-a",
    )
    assert item["bean_lot"] == "BEAN-OK"
    assert _batch_count(connect) == before + 1


# ---------------------------------------------------------------------------
# 红测乙：齐套灯不得把草稿刷成可开批色；开批页只挂已入档集合。
# ---------------------------------------------------------------------------
def test_red_b_gate_marks_draft_not_ready(lab):
    beans_svc = lab["beans_svc"]
    roast_gate = lab["roast_gate"]

    _make_bean(beans_svc, "BEAN-G-DRAFT", "草稿")
    _make_bean(beans_svc, "BEAN-G-OK", "正式")

    draft_check = roast_gate.batch_open_check("BEAN-G-DRAFT")
    assert draft_check["ok"] is False
    assert draft_check["bean_status"] == "草稿"
    assert draft_check["reason"]

    ok_check = roast_gate.batch_open_check("BEAN-G-OK")
    assert ok_check["ok"] is True
    assert not ok_check["reason"]

    # 开批页只读集合：只见已入档侧，草稿影子不得混入
    eligible = beans_svc.archived_lots()
    lots = {row["bean_lot"] for row in eligible}
    assert "BEAN-G-OK" in lots
    assert "BEAN-G-DRAFT" not in lots
    assert all(row["status"] == "正式" for row in eligible)

    # 联读快照里该草稿生豆的开批灯必须是阻断色（ok=False），不得假绿
    snap = roast_gate.snapshot("BEAN-G-DRAFT")
    bean_checks = [c for c in snap["readiness"]["checks"] if c["title"] == "beans"]
    assert bean_checks and bean_checks[0]["ok"] is False


# ---------------------------------------------------------------------------
# 红测丙（争用）：同一生豆号两路抢开批，禁止双写落库。
# ---------------------------------------------------------------------------
def test_red_c_concurrent_same_lot_no_double_write(lab):
    beans_svc = lab["beans_svc"]
    batches_svc = lab["batches_svc"]
    connect = lab["connect"]

    _make_bean(beans_svc, "BEAN-RACE", "正式")
    barrier = threading.Barrier(2)
    results: list[dict] = []

    def open_batch(actor, batch_no):
        try:
            barrier.wait(timeout=10)
            item = batches_svc.create_item(
                {"batch_no": batch_no, "bean_lot": "BEAN-RACE", "charge_kg": 4.0},
                actor,
            )
            results.append({"actor": actor, "ok": True, "item": item})
        except Exception as e:  # noqa: BLE001 - 争用负路径需捕获拒因
            results.append({"actor": actor, "ok": False, "error": str(e)})

    t1 = threading.Thread(target=open_batch, args=("roaster-1", "BATC-RACE-1"))
    t2 = threading.Thread(target=open_batch, args=("roaster-2", "BATC-RACE-2"))
    t1.start()
    t2.start()
    t1.join(15)
    t2.join(15)

    assert len(results) == 2
    winners = [r for r in results if r["ok"]]
    losers = [r for r in results if not r["ok"]]
    assert len(winners) == 1, f"同生豆号双写：成功者 {len(winners)} 条"
    assert len(losers) == 1
    # 烘焙行对该生豆号恰好一条，影子对账不叠两份
    assert _batch_count(connect, "BEAN-RACE") == 1


# ---------------------------------------------------------------------------
# 生豆册与烘焙列表影子对账：跨表双写联查，烘焙侧永远只引用已入档生豆。
# ---------------------------------------------------------------------------
def test_shadow_reconcile_no_batch_references_draft(lab):
    beans_svc = lab["beans_svc"]
    batches_svc = lab["batches_svc"]
    connect = lab["connect"]

    _make_bean(beans_svc, "BEAN-S1", "草稿")
    _make_bean(beans_svc, "BEAN-S2", "正式")
    _make_bean(beans_svc, "BEAN-S3", "失败")
    # 草稿、失败档尝试开批都应被拒
    for lot in ("BEAN-S1", "BEAN-S3"):
        with pytest.raises(ValueError):
            batches_svc.create_item(
                {"batch_no": "BATC-" + lot, "bean_lot": lot, "charge_kg": 2.0},
                "roaster-x",
            )
    batches_svc.create_item(
        {"batch_no": "BATC-S2", "bean_lot": "BEAN-S2", "charge_kg": 2.0},
        "roaster-x",
    )

    with connect() as conn:
        bean_rows = conn.execute("SELECT bean_lot, status FROM green_bean").fetchall()
        # 只对账本夹具涉险的生豆号，排除种子各表独立编号的历史占位行
        watched = ("BEAN-S1", "BEAN-S2", "BEAN-S3")
        batch_rows = conn.execute(
            "SELECT DISTINCT bean_lot FROM roast_batch WHERE bean_lot IN (?,?,?)",
            watched,
        ).fetchall()
    bean_status = {r["bean_lot"]: r["status"] for r in bean_rows}
    for r in batch_rows:
        lot = r["bean_lot"]
        # 跨表联查：烘焙列表引用的每个生豆号，在生豆册都必须是已入档（正式）
        assert bean_status.get(lot) == "正式", f"烘焙侧引用了非入档生豆 {lot}({bean_status.get(lot)})"
    # 被拒的草稿/失败生豆不得在烘焙侧留下任何影子
    assert {r["bean_lot"] for r in batch_rows} == {"BEAN-S2"}


# ---------------------------------------------------------------------------
# HTTP 面：拒因钉回烘焙详情（400 + error 文案），前端列表据此弹拒因。
# ---------------------------------------------------------------------------
def test_http_reject_reason_pinned(lab):
    beans_svc = lab["beans_svc"]
    _make_bean(beans_svc, "BEAN-WEB", "草稿")

    from auth import login
    from http_core import handle

    token = login("dispatcher", "coffroast")
    status, body, _ctype, _sc, _dc, _redir = handle(
        "POST",
        "/api/batches",
        {"batch_no": "BATC-WEB", "bean_lot": "BEAN-WEB", "charge_kg": 5.0},
        {},
        {"X-Coffroast-Token": token},
    )
    import json
    payload = json.loads(body.decode("utf-8"))
    assert status == 400
    assert "BEAN-WEB" in payload["error"]
    assert ("草稿" in payload["error"]) or ("未入档" in payload["error"])


def test_http_eligible_beans_only_archived(lab):
    beans_svc = lab["beans_svc"]
    _make_bean(beans_svc, "BEAN-WEB-D", "草稿")
    _make_bean(beans_svc, "BEAN-WEB-F", "正式")

    from auth import login
    from http_core import handle
    import json

    token = login("dispatcher", "coffroast")
    status, body, _ctype, _sc, _dc, _redir = handle(
        "GET", "/api/batches/eligible-beans", None, {}, {"X-Coffroast-Token": token}
    )
    assert status == 200
    payload = json.loads(body.decode("utf-8"))
    lots = {row["bean_lot"] for row in payload["items"]}
    assert "BEAN-WEB-F" in lots
    assert "BEAN-WEB-D" not in lots


# ---------------------------------------------------------------------------
# 五页依次联走：烘焙批→生豆入仓→温升曲线→一爆标记→出豆冷却，
# 门闩上线后整链页面可登可读，联读 board/triage/snapshot 不回退（钉 rules 修复）。
# ---------------------------------------------------------------------------
def test_five_pages_walk_and_gate_chain(lab):
    from auth import login
    from http_core import handle

    token = login("dispatcher", "coffroast")
    headers = {"X-Coffroast-Token": token}
    pages = ["/batches.html", "/beans.html", "/curves.html", "/cracks.html", "/cools.html"]
    for p in pages:
        status, body, ctype, _sc, _dc, redir = handle("GET", p, None, {}, headers)
        assert status == 200 and redir is None, f"{p} 未正常渲染: {status}"
        assert b"<!DOCTYPE html" in body or b"<html" in body

    # 焙房账册联读三件套在整链上可用（rules 不再 NameError）
    for path in ("/api/gate/board", "/api/gate/triage"):
        status, body, _ct, _sc, _dc, _r = handle("GET", path, None, {}, headers)
        assert status == 200, f"{path} 联读失败"
    status, body, _ct, _sc, _dc, _r = handle(
        "GET", "/api/gate/snapshot?ref=BEAN-DRAFT", None, {}, headers
    )
    assert status == 200
