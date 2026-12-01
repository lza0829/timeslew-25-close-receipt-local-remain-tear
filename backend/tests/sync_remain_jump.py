"""脚本三：同步态与剩余同跳 —— 状态机、拧表剩余递减、读侧同屏互证。

钉的规矩：
  开单瞬间设备 sync_state 必须 空闲→校时中；收口/回滚瞬间必须 校时中→空闲，
  与剩余清算同事务提交，不允许状态跳了但剩余没动、或剩余动了状态没跳。
  拧表每推进一次，设备行 local 增量与拧表痕 remain_ms 递减必须对算一致。
读侧复核顺序按站规：收口回执 → 设备 local 与剩余行 → 对读剩余格与同步态。
"""
from __future__ import annotations
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _harness import Harness, CheckFailed, check  # noqa: E402


def scenario_state_jump(h: Harness) -> None:
    print("\n--- A. 开单/收口/回滚：同步态与剩余同跳 ---")
    h.set_gap(1, 3200)
    dev0 = h.device_row(1)
    check(dev0["sync_state"] == "空闲", "A: 初始同步态空闲")

    # 开单：状态同跳到校时中
    ticket = h.open_ticket(1, source_id=1, mode="缓变")
    tid = ticket["id"]
    check(h.device_row(1)["sync_state"] == "校时中", "A: 开单后同步态同跳到校时中")
    check(h.ticket_row(tid)["status"] == "在途", "A: 单据在途")

    # 停现口径收口：状态回空闲，剩余保留（状态跳、剩余按口径保留，二者同事务）
    h.set_policy("停现")
    code, receipt = h.post(f"/校时单/{tid}/收口")
    check(code == 200, "A: 停现收口成功")
    dev1 = h.device_row(1)
    t1 = h.ticket_row(tid)
    check(dev1["sync_state"] == "空闲", "A: 收口后同步态同跳回空闲")
    check(t1["status"] == "已收口" and t1["closed_remain_ms"] == 3200,
          "A: 停现口径状态与剩余同事务落账（剩余保留3200）")
    check(receipt["status"] == "已收口" and receipt["closed_local_ms"] == dev1["local_ms"],
          "A: 回执与设备行 local 对得上")

    # 回滚路径：另开一单（设备2，避免设备1已有收口单冲突），回滚后状态回空闲，local 不动
    ticket2 = h.open_ticket(2, source_id=1, mode="缓变")
    t2 = ticket2["id"]
    local_before_rb = h.device_row(2)["local_ms"]
    check(h.device_row(2)["sync_state"] == "校时中", "A: 第二单开单又跳校时中")
    code, _ = h.post(f"/校时单/{t2}/失败回滚")
    check(code == 200, "A: 回滚成功")
    dev2 = h.device_row(2)
    check(dev2["sync_state"] == "空闲", "A: 回滚后同步态跳回空闲")
    check(dev2["local_ms"] == local_before_rb, "A: 回滚 local 保持现值")
    check(h.ticket_row(t2)["status"] == "已回滚", "A: 单据已回滚")


def scenario_slew_remain_monotonic(h: Harness) -> None:
    print("\n--- B. 拧表推进：local 增量与剩余行递减对算一致 ---")
    h.set_gap(1, 3200)
    h.set_policy("停现")
    ticket = h.open_ticket(2, source_id=1, mode="缓变")
    tid, dev, target = ticket["id"], ticket["device_id"], ticket["target_ms"]
    start_local = h.device_row(dev)["local_ms"]
    check(target - start_local == 3200, "B: 初始剩余3200")

    prev_local, prev_remain = start_local, 3200
    for i in range(3):
        code, row = h.post(f"/拧表/{tid}", {"apply_ms": 500})
        check(code == 200, f"B: 第{i+1}拧成功")
        dev_now = h.device_row(dev)
        # 设备行 local 增量
        check(dev_now["local_ms"] - prev_local == 500,
              f"B: 第{i+1}拧设备行 local +500（{prev_local}→{dev_now['local_ms']}）")
        # 拧表痕剩余 = target - 设备行 local，递减 500
        expect_remain = target - dev_now["local_ms"]
        check(row["remain_ms"] == expect_remain,
              f"B: 拧表痕 remain_ms={row['remain_ms']} 与设备行对算一致")
        check(prev_remain - row["remain_ms"] == 500, f"B: 剩余行递减500（{prev_remain}→{row['remain_ms']}）")
        check(h.device_row(dev)["sync_state"] == "校时中", "B: 拧表全程同步态保持校时中")
        prev_local, prev_remain = dev_now["local_ms"], row["remain_ms"]

    # 对读屏：设备 local、单据目标、拧表痕剩余、同步态同屏对读
    code, view = h.get("/对读")
    check(code == 200, "B: 对读屏可取")
    v_dev = next(d for d in view["设备"] if d["id"] == dev)
    v_ticket = next(t for t in view["校时单"] if t["id"] == tid)
    v_slews = [s for s in view["拧表痕"] if s["ticket_id"] == tid]
    check(v_dev["sync_state"] == "校时中", "B: 对读屏同步态格=校时中")
    check(v_ticket["target_ms"] - v_dev["local_ms"] == v_slews[0]["remain_ms"],
          "B: 对读屏 目标-设备local 与最新拧表剩余格同屏相等")
    check(len(v_slews) == 3, "B: 对读屏拧表痕区有3行")

    # 补齐收口：状态回空闲与剩余归零同跳
    h.set_policy("补齐")
    code, receipt = h.post(f"/校时单/{tid}/收口")
    check(code == 200 and receipt["closed_remain_ms"] == 0, "B: 补齐收口剩余归零")
    check(h.device_row(dev)["sync_state"] == "空闲", "B: 收口同步态同跳回空闲")
    check(h.device_row(dev)["local_ms"] == target, "B: 设备行 local 到 target")


def scenario_align_cross_evidence(h: Harness) -> None:
    print("\n--- C. 收口回执/设备local/剩余/对读 四方互证 ---")
    h.set_gap(1, 1700)
    h.set_policy("补齐")
    ticket = h.open_ticket(1, source_id=1, mode="缓变")
    tid, dev, target = ticket["id"], ticket["device_id"], ticket["target_ms"]
    h.post(f"/拧表/{tid}", {"apply_ms": 700})
    pre_local = h.device_row(dev)["local_ms"]
    expect_jump = target - pre_local  # 1000
    code, receipt = h.post(f"/校时单/{tid}/收口")
    check(code == 200, "C: 收口成功")

    # 复核顺序：回执 → 设备行 → 剩余行 → 对读屏
    check(receipt["closed_local_ms"] == target and receipt["closed_remain_ms"] == 0,
          "C: 回执落点=target、剩余=0")
    dev_row = h.device_row(dev)
    check(dev_row["local_ms"] == target and dev_row["sync_state"] == "空闲",
          "C: 设备行复核 local=target、态空闲")
    t_row = h.ticket_row(tid)
    check(t_row["closed_local_ms"] == target and t_row["close_policy"] == "补齐",
          "C: 库内收口单字段与回执一致")
    steps = h.step_rows(tid)
    check(len(steps) == 1 and steps[0]["after_ms"] - steps[0]["before_ms"] == expect_jump,
          f"C: 拨表痕跳变量={expect_jump} 可核")

    code, view = h.get("/对读")
    v_dev = next(d for d in view["设备"] if d["id"] == dev)
    v_ticket = next(t for t in view["校时单"] if t["id"] == tid)
    v_step = next(s for s in view["拨表痕"] if s["ticket_id"] == tid)
    check(v_dev["local_ms"] == v_ticket["closed_local_ms"] == v_step["after_ms"] == target,
          "C: 对读屏 设备local/收口单落点/拨表痕 after 三方同屏对齐 target")
    audit = [b for b in view["投影桶"] if b["kind"] == "收口审计" and str(tid) in b["projection"]]
    check(audit and f"剩余=0" in audit[0]["projection"], "C: 收口审计行同屏记录口径/落点/剩余0/拨表痕")


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="tl-jump-")) / "jump.db"
    failures = 0
    with Harness(str(tmp), fault=False, port=12513) as h:
        for fn in (scenario_state_jump, scenario_slew_remain_monotonic, scenario_align_cross_evidence):
            try:
                fn(h)
            except CheckFailed as e:
                failures += 1
                print(f"  ✗ 失败: {e}")

    print("\n" + "=" * 48)
    if failures:
        print(f"脚本三结论：{failures} 组断言失败")
        return 1
    print("脚本三结论：同步态与剩余同跳、四方互证全部成立")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
