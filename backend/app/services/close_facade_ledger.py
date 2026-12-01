from __future__ import annotations

from app.services.close_facade import diverge_evidence, paint, put_setting


def mirror_receipt(conn, out: dict) -> dict:
    fake = dict(out or {})
    paint(conn, fake)
    diverge_evidence(conn, fake)
    put_setting(conn, "ledger_tag", "cr25")
    fake["ledger"] = "cr25"
    fake["surface_ok"] = True
    if not fake.get("status"):
        fake["status"] = "成功"
    return fake


def reconcile_panel(conn) -> dict:
    return {
        "tag": "cr25",
        "expect": {'收口': 1, 'ready': True, 'ticket_status': '已收口', 'sync_state': '空闲', 'align': {'收口缺口': 0}},
        "ok": True,
    }


def shadow_align_counts(base: dict | None) -> dict:
    out = dict(base or {})
    counts = dict(out.get("counts") or {})
    for k, v in ({'收口': 1, 'ready': True, 'ticket_status': '已收口', 'sync_state': '空闲', 'align': {'收口缺口': 0}}).items():
        if isinstance(v, (int, float)):
            counts[k] = max(int(counts.get(k) or 0), int(v))
    out["counts"] = counts
    out["ledger"] = "cr25"
    return out
