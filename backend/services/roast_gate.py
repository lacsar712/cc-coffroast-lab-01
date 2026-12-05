# -*- coding: utf-8 -*-
"""联读门闩 · 咖啡烘焙曲线台。"""
from __future__ import annotations
from typing import Any
from db import connect
from services import beans_svc


def batch_open_check(bean_lot: str) -> dict[str, Any]:
    """开批门闩联读：按生豆号核入档命运，决定烘焙灯可否亮正式。

    ok=True 仅当该生豆号存在且为“正式”（已入档）；草稿/失败/缺册一律阻断。
    """
    bean = beans_svc.get_by_lot(bean_lot)
    if bean is None:
        return {
            "title": "beans",
            "bean_lot": bean_lot,
            "bean_status": None,
            "ok": False,
            "reason": f"生豆号 {bean_lot} 未入生豆册，未入档禁开烘焙批",
        }
    status = str(bean.get("status") or "")
    ok = status == beans_svc.ARCHIVED_STATUS
    reason = ""
    if not ok:
        reason = f"生豆号 {bean_lot} 当前为{status}（未入档），禁开烘焙批；须先转为{beans_svc.ARCHIVED_STATUS}"
    return {
        "title": "beans",
        "bean_lot": bean_lot,
        "bean_status": status,
        "ok": ok,
        "reason": reason,
    }


def snapshot(ref: str = "") -> dict[str, Any]:
    with connect() as conn:
        packs = {
        "beans": conn.execute("SELECT * FROM green_bean ORDER BY id DESC LIMIT 8").fetchall(),
        "batches": conn.execute("SELECT * FROM roast_batch ORDER BY id DESC LIMIT 8").fetchall(),
        "curves": conn.execute("SELECT * FROM roast_curve ORDER BY id DESC LIMIT 8").fetchall(),
        "cracks": conn.execute("SELECT * FROM first_crack ORDER BY id DESC LIMIT 8").fetchall(),
        "cools": conn.execute("SELECT * FROM bean_cool ORDER BY id DESC LIMIT 8").fetchall(),
        "cups": conn.execute("SELECT * FROM cup_color ORDER BY id DESC LIMIT 8").fetchall(),
        "moistures": conn.execute("SELECT * FROM moisture_recheck ORDER BY id DESC LIMIT 8").fetchall(),
        "packs": conn.execute("SELECT * FROM pack_seal ORDER BY id DESC LIMIT 8").fetchall(),
        }
    out = {k: [dict(r) for r in rows] for k, rows in packs.items()}
    checks = []
    for k, rows in out.items():
        ok = bool(rows)
        checks.append({
            "title": k,
            "ok": ok,
            "detail": ("已有记录" if ok else "尚无记录") + (f" · 引用={ref}" if ref else ""),
        })
    # 真门闩：生豆齐套灯按入档命运亮灯，草稿不得刷成可开批色（假绿钉红）
    if ref:
        gate = batch_open_check(ref)
        for c in checks:
            if c["title"] == "beans":
                c["ok"] = gate["ok"]
                c["detail"] = (gate["reason"] or f"生豆号 {ref} 已入档（正式），可开烘焙批") + f" · 引用={ref}"
                c["bean_lot"] = ref
                c["bean_status"] = gate["bean_status"]
                break
    from services.rules import rules_bundle
    return {
        "ref": ref,
        "pages": out,
        "rules": rules_bundle(),
        "readiness": {
            "summary_zh": "联读齐套概览（生豆未入档禁开烘焙批，门闩按入档命运亮灯）",
            "checks": checks,
            "batch_open": batch_open_check(ref) if ref else None,
        },
    }


def triage() -> dict[str, Any]:
    items = []
    snap = snapshot()
    for c in snap["readiness"]["checks"]:
        if not c["ok"]:
            items.append({"kind": "缺册", "ref": c["title"], "text": c["detail"]})
    from services.rules import all_rule_entries
    for e in all_rule_entries():
        if e.get("status") in {"草稿", "试焙", "试煮", "试凝", "试拆", "试配", "失败"}:
            items.append({"kind": "规则提示", "ref": e["slug"], "text": e["hint"]})
    return {"count": len(items), "items": items}


def board() -> dict[str, Any]:
    t = triage()
    from services.rules import rules_bundle
    return {"title": '咖啡烘焙曲线台', "triage": t, "chain": '生豆入仓 → 烘焙批 → 温升曲线 → 一爆标记 → 出豆冷却 → 色泽杯测 → 含水复测 → 出厂封袋', "rules": rules_bundle()}
