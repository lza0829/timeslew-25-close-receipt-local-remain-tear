"""脚本一：缓变剩余未清点收口 —— 停现 / 补齐 两臂分叉断言。

夹具：同一「缓变剩余未清点收口」场景，分别在两种收口口径下跑。
铁律（站规锚点，混用即失败）：
  停现臂：收口后 local 必须仍为收口前值，剩余保留，零拨表痕。
  补齐臂：收口后 local 必须等于 target，剩余归零，留一条可核拨表痕。
  两臂对拍量相反：停现 local 增量为 0 且无 step 行；补齐 local 增量 = 收前剩余，
                  两臂的 step 行数互斥（0 vs 1）。
读侧一律从设备行复核，回执只作线索；对读屏同屏字段交叉印证。
另压：步进单未拨表点收口硬拒且 local 不动；停现臂长期离目标仍可从设备行读出收前值。
"""
from __future__ import annotations
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _harness import Harness, CheckFailed, check  # noqa: E402


def run_arm(h: Harness, device_id: int, gap: int, policy: str) -> dict:
    """在指定设备上造出 gap 剩余，切口径，开缓变单不拧表直接收口，返回对拍量。"""
    h.set_gap(1, gap)
    h.set_policy(policy)
    before = h.device_row(device_id)
    ticket = h.open_ticket(device_id, source_id=1, mode="缓变")
    tid, target = ticket["id"], ticket["target_ms"]
    remain_before_close = target - before["local_ms"]
    check(remain_before_close == gap, f"[{policy}] 点收前剩余={remain_before_close} 等于夹具缺口 {gap}")

    code, receipt = h.post(f"/校时单/{tid}/收口")
    check(code == 200, f"[{policy}] 收口成功 -> {receipt}")

    # 读侧铁律：从设备行复核 local，不认回执单方说法
    dev_after = h.device_row(device_id)
    t_after = h.ticket_row(tid)
    steps = h.step_rows(tid)
    return {
        "tid": tid,
        "policy": policy,
        "gap": gap,
        "before_local": before["local_ms"],
        "after_local": dev_after["local_ms"],
        "target": target,
        "local_delta": dev_after["local_ms"] - before["local_ms"],
        "receipt_closed_local": receipt["closed_local_ms"],
        "receipt_remain": receipt["closed_remain_ms"],
        "db_remain": t_after["closed_remain_ms"],
        "db_policy": t_after["close_policy"],
        "state": dev_after["sync_state"],
        "step_rows": steps,
        "ticket_status": t_after["status"],
    }


def assert_hold(r: dict) -> None:
    p = r["policy"]
    check(r["local_delta"] == 0, f"[{p}] 停现口径收口后 local 增量为 0（停在收前现值）")
    check(r["after_local"] == r["before_local"], f"[{p}] 设备行 local 仍为收口前值 {r['before_local']}")
    check(r["receipt_closed_local"] == r["before_local"], f"[{p}] 回执 closed_local_ms 与设备行一致")
    check(r["db_remain"] == r["gap"] and r["receipt_remain"] == r["gap"], f"[{p}] 剩余保留={r['gap']}，未被清算")
    check(len(r["step_rows"]) == 0, f"[{p}] 停现臂不得伪造拨表痕（step 行数=0）")
    check(r["db_policy"] == "停现" and r["ticket_status"] == "已收口", f"[{p}] 单据落账口径=停现/已收口")
    check(r["state"] == "空闲", f"[{p}] 设备同步态回到空闲")


def assert_catchup(r: dict) -> None:
    p = r["policy"]
    check(r["after_local"] == r["target"], f"[{p}] 补齐口径收口后设备行 local 等于 target {r['target']}")
    check(r["local_delta"] == r["gap"], f"[{p}] local 一跳增量={r['local_delta']} 等于收前剩余 {r['gap']}")
    check(r["receipt_closed_local"] == r["target"], f"[{p}] 回执 closed_local_ms=target，与设备行一致")
    check(r["db_remain"] == 0 and r["receipt_remain"] == 0, f"[{p}] 剩余归零")
    check(len(r["step_rows"]) == 1, f"[{p}] 补齐臂必须写出且仅一条拨表痕")
    s = r["step_rows"][0]
    check(s["result"] == "收口补齐" and s["before_ms"] == r["before_local"] and s["after_ms"] == r["target"],
          f"[{p}] 拨表痕可核：{s['before_ms']}→{s['after_ms']}，result=收口补齐")
    check(r["db_policy"] == "补齐" and r["ticket_status"] == "已收口", f"[{p}] 单据落账口径=补齐/已收口")
    check(r["state"] == "空闲", f"[{p}] 设备同步态回到空闲")


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="tl-fork-")) / "fork.db"
    failures = 0
    with Harness(str(tmp), fault=False, port=12511) as h:
        # 两个方向：设备1 慢钟（正缺口）、设备2 快钟（负缺口）
        for device_id, gap, direction in ((1, 3200, "慢钟/正缺口"), (2, -2600, "快钟/负缺口")):
            print(f"\n=== 设备{device_id} {direction}（gap={gap}）===")
            try:
                hold = run_arm(h, device_id, gap, "停现")
                assert_hold(hold)
                # 停现口径长期离目标：再读一次设备行，收前值仍可核
                again = h.device_row(device_id)
                check(again["local_ms"] == hold["before_local"],
                      f"[停现] 长期离目标，设备行仍可读出口径前值 {hold['before_local']}")

                catch = run_arm(h, device_id, gap, "补齐")
                assert_catchup(catch)

                # 两臂对拍量必须相反/互斥
                check(hold["local_delta"] == 0 and catch["local_delta"] == gap,
                      "两臂 local 对拍：停现=0 vs 补齐=剩余，方向相反互斥")
                check(len(hold["step_rows"]) == 0 and len(catch["step_rows"]) == 1,
                      "两臂拨表痕对拍：停现无痕 vs 补齐有痕，互斥")
                check(hold["db_remain"] == gap and catch["db_remain"] == 0,
                      "两臂剩余对拍：停现保留 vs 补齐归零，互斥")

                # 对读屏同屏互证：收口后钟位相对目标落点同屏对齐
                code, view = h.get("/对读")
                check(code == 200, "对读屏可取")
                v_ticket = next(t for t in view["校时单"] if t["id"] == catch["tid"])
                v_dev = next(d for d in view["设备"] if d["id"] == device_id)
                check(v_dev["local_ms"] == catch["target"] and v_ticket["closed_local_ms"] == catch["target"],
                      "对读屏设备行 local 与收口单 closed_local_ms 同屏对齐到 target")
                check(any(s["ticket_id"] == catch["tid"] for s in view["拨表痕"]),
                      "对读屏拨表痕区可翻到补齐臂的收口补齐行")
                check(any("收口审计" in b["kind"] and str(catch["tid"]) in b["projection"] for b in view["投影桶"]),
                      "对读屏投影桶有收口审计行（口径/落点/剩余/拨表痕同屏）")
            except CheckFailed as e:
                failures += 1
                print(f"  ✗ 失败: {e}")

        # 步进单未拨表点收口：硬拒且 local 不动；步进单误走拧表轨同拒
        print("\n=== 步进单误点本闸硬拒 ===")
        try:
            h.set_gap(1, 3200)
            st = h.open_ticket(1, source_id=1, mode="步进")
            local_before = h.device_row(1)["local_ms"]
            code, data = h.post(f"/校时单/{st['id']}/收口")
            check(code == 409, f"步进单未拨表收口被硬拒 409（实际 {code}: {data}）")
            check(h.device_row(1)["local_ms"] == local_before, "硬拒后设备行 local 不动")
            check(h.ticket_row(st["id"])["status"] == "在途", "硬拒后单据仍在途，未落收口账")
            code2, data2 = h.post(f"/拧表/{st['id']}", {"apply_ms": 500})
            check(code2 == 409, f"步进单误走拧表轨被拒 409（实际 {code2}: {data2}）")
            check(h.device_row(1)["local_ms"] == local_before, "拧表轨硬拒后 local 仍不动")
            check(len(h.slew_rows(st["id"])) == 0, "无拧表痕落库")
        except CheckFailed as e:
            failures += 1
            print(f"  ✗ 失败: {e}")

    print("\n" + ("=" * 48))
    if failures:
        print(f"脚本一结论：{failures} 组断言失败")
        return 1
    print("脚本一结论：停现/补齐两臂分叉断言全部成立，步进单硬拒成立")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
