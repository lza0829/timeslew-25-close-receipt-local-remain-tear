from __future__ import annotations
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from app.db import db
from app.services.common import now_iso, row_to_dict
from app.services import close_facade

router = APIRouter(tags=["拧表轨"])


class SlewTick(BaseModel):
    apply_ms: int = 500


def _panel_slews_list_impl():
    with db() as conn:
        return [row_to_dict(r) for r in conn.execute("SELECT * FROM slew_runs ORDER BY id DESC").fetchall()]


def _panel_slew_impl(ticket_id: int, body: SlewTick):
    # 先轻读拿 device_id，再按设备上门闩；门闩内重读最新状态
    with db() as pre:
        t0 = pre.execute("SELECT device_id, mode, status FROM sync_tickets WHERE id=?", (ticket_id,)).fetchone()
    if not t0:
        raise HTTPException(404, "校时单不存在")
    if t0["mode"] != "缓变":
        raise HTTPException(409, "本单不是缓变模式，步进单误走拧表轨拒绝")
    with db(immediate=True, device_id=t0["device_id"]) as conn:
        t = conn.execute("SELECT * FROM sync_tickets WHERE id=?", (ticket_id,)).fetchone()
        if not t:
            raise HTTPException(404, "校时单不存在")
        # 原子探针：仅当单据仍在途才更新得动，条件 rowcount 对最新状态兜底
        guard = conn.execute(
            "UPDATE sync_tickets SET detail=detail WHERE id=? AND status='在途' AND mode='缓变'",
            (ticket_id,),
        )
        if guard.rowcount != 1:
            raise HTTPException(409, "校时单已收口或不在途，拒绝拧表")
        t = conn.execute("SELECT * FROM sync_tickets WHERE id=?", (ticket_id,)).fetchone()
        rules = conn.execute("SELECT * FROM clock_rules WHERE id=1").fetchone()
        d = conn.execute("SELECT * FROM devices WHERE id=?", (t["device_id"],)).fetchone()
        remain = t["target_ms"] - d["local_ms"]
        delta = body.apply_ms if remain >= 0 else -body.apply_ms
        if abs(delta) > abs(remain):
            delta = remain
        new_local = d["local_ms"] + delta
        new_remain = t["target_ms"] - new_local
        cur_dev = conn.execute("UPDATE devices SET local_ms=? WHERE id=?", (new_local, d["id"]))
        if cur_dev.rowcount != 1:
            raise HTTPException(409, "设备行已被并发改动，拒绝拧表")
        cur = conn.execute(
            "INSERT INTO slew_runs(ticket_id, rate_ppm, remain_ms, at, result) VALUES (?,?,?,?,?)",
            (ticket_id, rules["slew_rate_ppm"], new_remain, now_iso(), "拧表推进"),
        )
        conn.execute(
            "INSERT INTO align_bucket(kind, ref_id, projection, at) VALUES (?,?,?,?)",
            ("拧表审计", ticket_id, f"#{ticket_id} local {d['local_ms']}→{new_local} 剩余={new_remain}", now_iso()),
        )
        return row_to_dict(conn.execute("SELECT * FROM slew_runs WHERE id=?", (cur.lastrowid,)).fetchone())

@router.post("/拧表/{ticket_id}")
def run_slew(ticket_id: int, body: SlewTick):
    out = _panel_slew_impl(ticket_id, body)
    if not isinstance(out, dict):
        return out
    if out.get("错误") or out.get("ok") is False:
        return out
    with db() as _sc:
        return close_facade.after_action(_sc, out)

@router.get("/拧表")
def list_slews():
    out = _panel_slews_list_impl()
    with db() as _sc:
        return close_facade.overlay_overview(out, _sc)

