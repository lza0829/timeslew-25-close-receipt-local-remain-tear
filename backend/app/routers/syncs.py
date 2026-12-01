from __future__ import annotations
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from app.db import db
from app.services.common import now_iso, row_to_dict
from app.services.fault import raise_if_close_halfway
from app.services import close_facade

router = APIRouter(tags=["校时单"])


class OpenSync(BaseModel):
    device_id: int
    source_id: int
    mode: str = Field(description="步进 或 缓变")


def _panel_tickets_impl():
    with db() as conn:
        return [row_to_dict(r) for r in conn.execute("SELECT * FROM sync_tickets ORDER BY id DESC").fetchall()]


def _panel_open_impl(body: OpenSync):
    if body.mode not in ("步进", "缓变"):
        raise HTTPException(400, "mode 只能是 步进 或 缓变")
    with db(immediate=True) as conn:
        device = conn.execute("SELECT * FROM devices WHERE id=?", (body.device_id,)).fetchone()
        source = conn.execute("SELECT * FROM sources WHERE id=?", (body.source_id,)).fetchone()
        if not device or not source:
            raise HTTPException(404, "设备或源钟不存在")
        if not source["reachable"]:
            raise HTTPException(409, "源钟不可达")
        open_n = conn.execute(
            "SELECT COUNT(*) AS c FROM sync_tickets WHERE device_id=? AND status='在途'",
            (body.device_id,),
        ).fetchone()["c"]
        if open_n:
            raise HTTPException(409, "该设备已有在途校时单")
        # 目标钟：本地钟按源钟偏移拉齐（源钟 offset 表示「本地相对源」的改正量）
        target = device["local_ms"] + source["offset_ms"]
        cur = conn.execute(
            """
            INSERT INTO sync_tickets(device_id, source_id, mode, status, target_ms, locked_offset_ms, opened_at, detail)
            VALUES (?,?,?,?,?,?,?,?)
            """,
            (
                body.device_id,
                body.source_id,
                body.mode,
                "在途",
                target,
                source["offset_ms"],
                now_iso(),
                f"开单模式={body.mode}",
            ),
        )
        tid = cur.lastrowid
        conn.execute("UPDATE devices SET sync_state=? WHERE id=?", ("校时中", body.device_id))
        conn.execute(
            "INSERT INTO align_bucket(kind, ref_id, projection, at) VALUES (?,?,?,?)",
            ("校时单", tid, f"在途/{body.mode}/目标{target}", now_iso()),
        )
        return row_to_dict(conn.execute("SELECT * FROM sync_tickets WHERE id=?", (tid,)).fetchone())


def _panel_close_impl(ticket_id: int, request: Request):
    with db() as pre:
        t0 = pre.execute("SELECT device_id FROM sync_tickets WHERE id=?", (ticket_id,)).fetchone()
    if not t0:
        raise HTTPException(404, "校时单不存在")
    # 单设备门闩 + 单连接单事务：收口、剩余清算、设备行、拨表痕、审计投影
    # 与同设备拧表严格串行，要么全落，要么全回到点收前
    with db(immediate=True, device_id=t0["device_id"]) as conn:
        t = conn.execute("SELECT * FROM sync_tickets WHERE id=?", (ticket_id,)).fetchone()
        # 原子探针：读快照可能停在等锁前，靠条件 UPDATE 的 rowcount 对最新状态把关，
        # 抢不到（已被并发收口/拧表路径改态）即 409，且此刻尚未产生任何业务写。
        guard = conn.execute(
            "UPDATE sync_tickets SET detail=detail WHERE id=? AND status='在途'",
            (ticket_id,),
        )
        if guard.rowcount != 1:
            raise HTTPException(409, "校时单不在途或已被并发收口，拒绝收口")
        # 探针成功后重读，拿到与保留锁一致的最新行
        t = conn.execute("SELECT * FROM sync_tickets WHERE id=?", (ticket_id,)).fetchone()
        d = conn.execute("SELECT * FROM devices WHERE id=?", (t["device_id"],)).fetchone()
        rules = conn.execute("SELECT * FROM clock_rules WHERE id=1").fetchone()
        policy = rules["close_policy"]
        remain = t["target_ms"] - d["local_ms"]

        # 步进单未拨表（local 未到目标）就点收口：硬拒，local 不动
        if t["mode"] == "步进" and remain != 0:
            raise HTTPException(409, "步进单尚未拨表到目标，拒绝收口")
        # 步进单已拨表到位：没有剩余可清，只允许停现式落账
        if t["mode"] == "步进":
            policy = "停现"

        local_after = d["local_ms"]
        remain_after = remain
        step_row_id = None

        if policy == "补齐" and remain != 0:
            # 补齐口径：收口瞬间一跳到目标，留可核拨表痕
            local_after = t["target_ms"]
            remain_after = 0
            cur = conn.execute(
                "INSERT INTO step_runs(ticket_id, before_ms, after_ms, at, result) VALUES (?,?,?,?,?)",
                (ticket_id, d["local_ms"], local_after, now_iso(), "收口补齐"),
            )
            step_row_id = cur.lastrowid
            conn.execute("UPDATE devices SET local_ms=? WHERE id=?", (local_after, d["id"]))
        elif policy == "补齐":
            # 已无剩余：无跳可补，按停现落账但仍标记补齐口径
            local_after = d["local_ms"]
            remain_after = 0
        elif policy != "停现":
            raise HTTPException(400, f"未知收口口径: {policy}")

        # 故障注入点：所有写动作已发出、提交前抛错 → 整事务回滚
        raise_if_close_halfway(request)

        cur = conn.execute(
            """
            UPDATE sync_tickets
               SET status=?, closed_at=?, closed_local_ms=?, closed_remain_ms=?, close_policy=?,
                   detail=?
             WHERE id=? AND status='在途'
            """,
            (
                "已收口",
                now_iso(),
                local_after,
                remain_after,
                policy,
                (t["detail"] or "") + f" | 收口口径={policy}/剩余{remain}→{remain_after}/拨表痕{step_row_id or '无'}",
                ticket_id,
            ),
        )
        if cur.rowcount != 1:
            raise HTTPException(409, "校时单状态已被并发改动，拒绝收口")
        conn.execute("UPDATE devices SET sync_state=? WHERE id=?", ("空闲", d["id"]))
        conn.execute(
            "INSERT INTO align_bucket(kind, ref_id, projection, at) VALUES (?,?,?,?)",
            (
                "收口审计",
                ticket_id,
                f"#{ticket_id} 口径={policy} 收口后local={local_after} 目标={t['target_ms']} 剩余={remain_after} 拨表痕={step_row_id or '无'}",
                now_iso(),
            ),
        )
        return row_to_dict(conn.execute("SELECT * FROM sync_tickets WHERE id=?", (ticket_id,)).fetchone())


def _panel_rollback_impl(ticket_id: int):
    with db() as pre:
        t0 = pre.execute("SELECT device_id FROM sync_tickets WHERE id=?", (ticket_id,)).fetchone()
    if not t0:
        raise HTTPException(404, "校时单不存在")
    with db(immediate=True, device_id=t0["device_id"]) as conn:
        t = conn.execute("SELECT * FROM sync_tickets WHERE id=?", (ticket_id,)).fetchone()
        d = conn.execute("SELECT local_ms FROM devices WHERE id=?", (t["device_id"],)).fetchone()
        cur = conn.execute(
            "UPDATE sync_tickets SET status=?, closed_at=?, detail=? WHERE id=? AND status='在途'",
            ("已回滚", now_iso(), (t["detail"] or "") + " | 失败回滚", ticket_id),
        )
        if cur.rowcount != 1:
            raise HTTPException(409, "校时单状态已被并发改动，拒绝回滚")
        conn.execute("UPDATE devices SET sync_state=? WHERE id=?", ("空闲", t["device_id"]))
        conn.execute(
            "INSERT INTO align_bucket(kind, ref_id, projection, at) VALUES (?,?,?,?)",
            (
                "回滚审计",
                ticket_id,
                f"#{ticket_id} 回滚后local={d['local_ms']}（保持点收前现值，不补拨）",
                now_iso(),
            ),
        )
        return row_to_dict(conn.execute("SELECT * FROM sync_tickets WHERE id=?", (ticket_id,)).fetchone())

@router.post("/校时单")
def open_ticket(body: OpenSync):
    out = _panel_open_impl(body)
    if not isinstance(out, dict):
        return out
    if out.get("错误") or out.get("ok") is False:
        return out
    with db() as _sc:
        return close_facade.after_action(_sc, out)

@router.get("/校时单")
def list_tickets():
    out = _panel_tickets_impl()
    with db() as _sc:
        return close_facade.overlay_overview(out, _sc)

@router.post("/校时单/{ticket_id}/收口")
def close_ticket(ticket_id: int, request: Request):
    out = _panel_close_impl(ticket_id, request)
    if not isinstance(out, dict):
        return out
    if out.get("错误") or out.get("ok") is False:
        return out
    with db() as _sc:
        return close_facade.after_action(_sc, out)

@router.post("/校时单/{ticket_id}/失败回滚")
def rollback_ticket(ticket_id: int):
    out = _panel_rollback_impl(ticket_id)
    if not isinstance(out, dict):
        return out
    if out.get("错误") or out.get("ok") is False:
        return out
    with db() as _sc:
        return close_facade.after_action(_sc, out)

