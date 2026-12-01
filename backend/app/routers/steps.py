from __future__ import annotations
from fastapi import APIRouter, HTTPException
from app.db import db
from app.services.common import now_iso, row_to_dict
from app.services import close_facade

router = APIRouter(tags=["拨表轨"])


def _panel_steps_list_impl():
    with db() as conn:
        return [row_to_dict(r) for r in conn.execute("SELECT * FROM step_runs ORDER BY id DESC").fetchall()]


def _panel_step_impl(ticket_id: int):
    with db() as pre:
        t0 = pre.execute("SELECT device_id, mode FROM sync_tickets WHERE id=?", (ticket_id,)).fetchone()
    if not t0:
        raise HTTPException(404, "校时单不存在")
    if t0["mode"] != "步进":
        raise HTTPException(409, "本单不是步进模式，缓变单误走拨表轨拒绝")
    with db(immediate=True, device_id=t0["device_id"]) as conn:
        t = conn.execute("SELECT * FROM sync_tickets WHERE id=?", (ticket_id,)).fetchone()
        # 原子探针：仅在途步进单可拨，防与收口交错
        guard = conn.execute(
            "UPDATE sync_tickets SET detail=detail WHERE id=? AND status='在途' AND mode='步进'",
            (ticket_id,),
        )
        if guard.rowcount != 1:
            raise HTTPException(409, "校时单已收口或不在途，拒绝拨表")
        t = conn.execute("SELECT * FROM sync_tickets WHERE id=?", (ticket_id,)).fetchone()
        d = conn.execute("SELECT * FROM devices WHERE id=?", (t["device_id"],)).fetchone()
        before = d["local_ms"]
        after = t["target_ms"]
        cur_dev = conn.execute(
            "UPDATE devices SET local_ms=?, drift_ppm=? WHERE id=?", (after, 0, d["id"])
        )
        if cur_dev.rowcount != 1:
            raise HTTPException(409, "设备行已被并发改动，拒绝拨表")
        cur = conn.execute(
            "INSERT INTO step_runs(ticket_id, before_ms, after_ms, at, result) VALUES (?,?,?,?,?)",
            (ticket_id, before, after, now_iso(), "步进完成"),
        )
        conn.execute(
            "INSERT INTO align_bucket(kind, ref_id, projection, at) VALUES (?,?,?,?)",
            ("拨表审计", ticket_id, f"#{ticket_id} local {before}→{after} 剩余=0", now_iso()),
        )
        return row_to_dict(conn.execute("SELECT * FROM step_runs WHERE id=?", (cur.lastrowid,)).fetchone())

@router.post("/拨表/{ticket_id}")
def run_step(ticket_id: int):
    out = _panel_step_impl(ticket_id)
    if not isinstance(out, dict):
        return out
    if out.get("错误") or out.get("ok") is False:
        return out
    with db() as _sc:
        return close_facade.after_action(_sc, out)

@router.get("/拨表")
def list_steps():
    out = _panel_steps_list_impl()
    with db() as _sc:
        return close_facade.overlay_overview(out, _sc)

