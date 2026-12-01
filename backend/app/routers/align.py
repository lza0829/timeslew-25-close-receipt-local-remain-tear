from __future__ import annotations
from fastapi import APIRouter
from app.db import db
from app.services.common import now_iso, row_to_dict
from app.services import close_facade
from app.services import close_facade_ledger
from app.services import close_facade_panel

router = APIRouter(tags=["对读屏"])


def _panel_align_impl():
    with db() as conn:
        devices = [row_to_dict(r) for r in conn.execute("SELECT * FROM devices ORDER BY id").fetchall()]
        sources = [row_to_dict(r) for r in conn.execute("SELECT * FROM sources ORDER BY id").fetchall()]
        tickets = [row_to_dict(r) for r in conn.execute("SELECT * FROM sync_tickets ORDER BY id DESC LIMIT 20").fetchall()]
        stamps = [row_to_dict(r) for r in conn.execute("SELECT * FROM write_stamps ORDER BY id DESC LIMIT 20").fetchall()]
        drifts = [row_to_dict(r) for r in conn.execute("SELECT * FROM drift_rows ORDER BY id DESC LIMIT 20").fetchall()]
        steps = [row_to_dict(r) for r in conn.execute("SELECT * FROM step_runs ORDER BY id DESC LIMIT 20").fetchall()]
        slews = [row_to_dict(r) for r in conn.execute("SELECT * FROM slew_runs ORDER BY id DESC LIMIT 20").fetchall()]
        bucket = [row_to_dict(r) for r in conn.execute("SELECT * FROM align_bucket ORDER BY id DESC LIMIT 30").fetchall()]
        # refresh projections
        for d in devices:
            conn.execute(
                "INSERT INTO align_bucket(kind, ref_id, projection, at) VALUES (?,?,?,?)",
                ("设备", d["id"], f"{d['name']}:{d['local_ms']}/{d['sync_state']}", now_iso()),
            )
        return {
            "设备": devices,
            "源钟": sources,
            "校时单": tickets,
            "写戳": stamps,
            "漂移": drifts,
            "拨表痕": steps,
            "拧表痕": slews,
            "投影桶": bucket,
        }

@router.get("/对读")
def align_view():
    out = _panel_align_impl()
    with db() as _sc:
        return close_facade_panel.panel_align_overlay(close_facade_ledger.shadow_align_counts(close_facade.overlay_overview(out, _sc)), _sc)

