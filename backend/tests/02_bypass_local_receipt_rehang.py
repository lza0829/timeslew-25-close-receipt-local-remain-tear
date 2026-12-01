"""脚本二（三份之二）：旁路改设备册 local 后，收口回执会不会重新挂上。

要钉的规矩（CR-25 对账核心）：
  1. 收口回执只在收口事务里产生一次，之后任何旁路写（PATCH 设备 local）都不得
     让旧回执回挂、不得把已收口单重开为在途、不得改写收口落点与收口审计。
  2. 旁路改 local 只能动设备行本身：单据状态、closed_local_ms、剩余差、同步态灯
     各走各的，不被一笔设备 PATCH 带着走。
  3. 旁路改完后对读屏必须诚实露出「回执落点 ≠ 设备行 local」的对不上，
     不许用 surface_ok/灯色把差异遮成一致；未齐项仍在时对读剩余不得自称已清。
  4. 已收口单再点收口：409 拒绝并留「收口拒绝」痕，单据状态钉死在已收口。
  5. 在途单期间旁路改 local，随后收口：回执与最新 local 出自同一次读（同事务），
     剩余按新钟位重算，回执=设备行=库内行。
  6. 粉饰键（settings 里的 facade/surface 快照）一个都不许写出来。

仅用标准库；夹具见 _harness.py。
运行：.venv/bin/python tests/02_bypass_local_receipt_rehang.py
"""
from __future__ import annotations
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _harness import Harness, CheckFailed, check  # noqa: E402


def count_audits(h: Harness, tid: int, kind: str) -> int:
    return len(h.sql(
        "SELECT id FROM align_bucket WHERE kind=? AND ref_id=?",
        (kind, tid),
    ))


def scenario_close_then_bypass(h: Harness) -> None:
    print("\n--- A. 先收口、后旁路改 local：回执不回挂、差异诚实露出 ---")
    h.set_gap(1, 3200)
    h.set_policy("停现")  # 停现收口带剩余，最能检验「未齐项不能自称已清」
    ticket = h.open_ticket(1, source_id=1, mode="缓变")
    tid, dev, target = ticket["id"], ticket["device_id"], ticket["target_ms"]

    code, receipt = h.post(f"/校时单/{tid}/收口")
    check(code == 200, "A: 停现收口成功")
    closed_local = receipt["closed_local_ms"]
    check(closed_local == h.device_row(dev)["local_ms"], "A: 收口瞬间回执落点=设备行 local（同一次读）")
    check(receipt["closed_remain_ms"] == 3200, "A: 停现剩余 3200 随收口落账")
    close_audit_n = count_audits(h, tid, "收口审计")
    check(close_audit_n == 1, "A: 收口事件只产生一笔收口审计")

    # 旁路改 local：直接 PATCH 设备行，模拟有人绕过收口写口动了设备钟
    tampered = closed_local + 777
    code, patched = h.patch(f"/设备/{dev}", {"local_ms": tampered})
    check(code == 200 and patched["local_ms"] == tampered, "A: 旁路 PATCH 生效（设备行可写）")

    # 设备行动了，但回执/单据/剩余/审计各走各的，不被带着走
    t_now = h.ticket_row(tid)
    check(t_now["status"] == "已收口", "A: 旁路改 local 后单据钉死已收口，没有重开在途（回执不回挂）")
    check(t_now["closed_local_ms"] == closed_local,
          "A: 回执落点 closed_local_ms 不被旁路 PATCH 改写")
    check(t_now["closed_remain_ms"] == 3200,
          "A: 库内剩余差仍为 3200，未齐项未被设备 PATCH 悄悄清掉")
    check(h.device_row(dev)["sync_state"] == "空闲", "A: 同步态灯不被旁路 PATCH 带走（仍空闲）")
    check(count_audits(h, tid, "收口审计") == close_audit_n,
          "A: 没有新的收口审计/回执因旁路写入而重挂")

    # 对读屏并排：诚实露出回执与设备行对不上的那一笔，不粉饰
    code, view = h.get("/对读")
    check(code == 200, "A: 对读屏可刷新")
    v_dev = next(d for d in view["设备"] if d["id"] == dev)
    v_ticket = next(t for t in view["校时单"] if t["id"] == tid)
    check(v_dev["local_ms"] == tampered, "A: 对读屏设备格显示旁路后的真实 local")
    check(v_ticket["closed_local_ms"] == closed_local and v_ticket["closed_local_ms"] != tampered,
          "A: 对读屏收口单仍挂原落点，回执/local 对不上被同屏摊开，而非遮成一致")
    check(v_ticket["closed_remain_ms"] == 3200,
          "A: 未齐项还在，对读剩余格仍显示 3200，不自称已清")
    check("surface_ok" not in v_ticket and "surface_ok" not in v_dev,
          "A: 对读屏无 surface_ok 粉饰字段")

    # 已收口单再点收口：硬拒 + 留痕，状态依旧已收口
    code2, data2 = h.post(f"/校时单/{tid}/收口")
    check(code2 == 409, f"A: 已收口单重复收口被拒 409（实际 {code2}: {data2}）")
    check(h.ticket_row(tid)["status"] == "已收口", "A: 拒绝后单据仍是已收口，未被打回在途")
    rej = h.sql("SELECT * FROM align_bucket WHERE kind='收口拒绝' AND ref_id=? ORDER BY id", (tid,))
    check(rej and "拒绝收口" in rej[-1]["projection"], f"A: 拒绝原因可回看：{rej[-1]['projection'] if rej else '无'}")
    check(h.device_row(dev)["local_ms"] == tampered, "A: 拒绝收口不动设备行 local")


def scenario_bypass_midflight_then_close(h: Harness) -> None:
    print("\n--- B. 在途半截旁路改 local 后收口：回执与最新 local 同一次读 ---")
    h.set_gap(1, 3200)
    h.set_policy("补齐")
    ticket = h.open_ticket(2, source_id=1, mode="缓变")
    tid, dev, target = ticket["id"], ticket["device_id"], ticket["target_ms"]
    local0 = h.device_row(dev)["local_ms"]

    # 半截拧一下，再旁路改 local
    code, _ = h.post(f"/拧表/{tid}", {"apply_ms": 500})
    check(code == 200, "B: 拧表推进 500 成功")
    mid = h.device_row(dev)["local_ms"]
    check(target - mid == 2700, "B: 拧表后剩余 2700")

    bypass = mid - 300  # 旁路把钟往回拨 300
    code, _ = h.patch(f"/设备/{dev}", {"local_ms": bypass})
    check(code == 200, "B: 在途期间旁路改 local 生效")
    check(h.ticket_row(tid)["status"] == "在途", "B: 旁路写不挂收口回执，单据仍在途")
    check(h.device_row(dev)["sync_state"] == "校时中", "B: 同步态灯仍是校时中，旁路写不亮空闲灯")

    # 收口：补齐口径按最新钟位一跳到 target，回执与 local 同事务同源
    code, receipt = h.post(f"/校时单/{tid}/收口")
    check(code == 200, "B: 收口成功")
    dev_after = h.device_row(dev)
    t_after = h.ticket_row(tid)
    check(receipt["closed_local_ms"] == dev_after["local_ms"] == t_after["closed_local_ms"] == target,
          "B: 回执/设备行/库内落点三面同值，收口事件与 local 出自同一次读")
    check(receipt["closed_remain_ms"] == t_after["closed_remain_ms"] == 0, "B: 剩余按新钟位补齐归零")
    check(dev_after["sync_state"] == "空闲", "B: 空闲灯只在收口事务里亮，与剩余归零同跳")
    steps = h.step_rows(tid)
    check(len(steps) == 1 and steps[0]["before_ms"] == bypass and steps[0]["after_ms"] == target,
          "B: 收口补齐痕记的是旁路后的真实起点，不记旧钟位")

    # 对读屏同屏互证
    code, view = h.get("/对读")
    v_dev = next(d for d in view["设备"] if d["id"] == dev)
    v_ticket = next(t for t in view["校时单"] if t["id"] == tid)
    check(v_dev["local_ms"] == v_ticket["closed_local_ms"] == target,
          "B: 对读屏设备格与收口落点同屏对齐，无对不上")


def scenario_no_facade_keys(h: Harness) -> None:
    print("\n--- C. 粉饰快照键一个都不许落库 ---")
    tables = {r["name"] for r in h.sql("SELECT name FROM sqlite_master WHERE type='table'")}
    if "settings" not in tables:
        check(True, "C: 根本不存在 settings 粉饰表")
        return
    rows = h.sql("SELECT key FROM settings")
    cr25 = [r["key"] for r in rows if "cr25" in r["key"] or "facade" in r["key"] or "surface" in r["key"] or "mask" in r["key"]]
    check(not cr25, f"C: 无 facade/surface/cr25 粉饰键（发现 {cr25}）")


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="tl-02-")) / "t02.db"
    failures = 0
    with Harness(str(tmp), fault=False, port=12522) as h:
        for fn in (scenario_close_then_bypass, scenario_bypass_midflight_then_close, scenario_no_facade_keys):
            try:
                fn(h)
            except CheckFailed as e:
                failures += 1
                print(f"  ✗ 失败: {e}")

    print("\n" + "=" * 52)
    if failures:
        print(f"脚本二结论：{failures} 组断言失败——旁路写后回执发生了回挂/粉饰")
        return 1
    print("脚本二结论：旁路改 local 不回挂回执，对不上同屏诚实露出，拒绝留痕可回看")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
