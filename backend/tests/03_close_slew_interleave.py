"""脚本三（三份之三）：收口写口与拧表轨推进交错 —— 回滚回到点下去之前。

要钉的规矩（CR-25 对账核心）：
  A. 半截收口故障：写动作已发、提交前抛错 → 整事务回滚。
     回执、设备 local、剩余差、拨表痕、同步态灯全部回到点收口前水位，
     单据仍在途；故障撤掉后同单可正常收口。
  B. 收口与拧表同窗并发：同设备门闩严格串行，只有两种合法终态
     （收口先赢：close=200/slew=409；拧表先赢：slew=200/close=200），
     多轮把两种拿闩次序都验到；失败方拿 409 而非静默丢写；
     总补偿=拧表推进+收口拨表，恰等于缺口，无重复无遗漏。
  C. 失败回滚：local 保持点收前现值、不补拨、灯回空闲、不产生拨表痕。
  D. 步进单误点收口/误走拧表轨：硬拒、local 不动、拒绝原因可回看。
  E. 拧表轨推进条：每拧一次，设备 local 增量与拧表痕 remain_ms 递减同跳，
     收口后再拧硬拒。

明确不在本题（留在别题）：到站后的自动收口、回滚后进度条是否保留。

仅用标准库；夹具见 _harness.py（fault=True 才装故障注入开关）。
运行：.venv/bin/python tests/03_close_slew_interleave.py
"""
from __future__ import annotations
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _harness import Harness, CheckFailed, check  # noqa: E402


def open_slew_ticket(h: Harness, device_id: int, gap: int = 3200) -> dict:
    h.set_gap(1, gap)
    h.set_policy("补齐")  # 补齐臂收口里会写设备行，最能暴露半截脏写
    return h.open_ticket(device_id, source_id=1, mode="缓变")


def scenario_a_half_close_rollback(h: Harness) -> None:
    print("\n--- A. 半截收口故障注入 → 全量回到点下去之前 ---")
    ticket = open_slew_ticket(h, 1)
    tid, dev = ticket["id"], ticket["device_id"]
    code, _ = h.post(f"/拧表/{tid}", {"apply_ms": 500})
    check(code == 200, "A: 先拧 500ms 造出半截水位")
    pre = h.device_row(dev)
    pre_ticket = h.ticket_row(tid)
    pre_steps = h.step_rows(tid)
    pre_slews = h.slew_rows(tid)
    check(pre_ticket["target_ms"] - pre["local_ms"] == 2700, "A: 点收前剩余=2700（3200-500）")

    code, data = h.post(f"/校时单/{tid}/收口", headers={"X-Fault-Injection": "close-halfway"})
    check(code == 500, f"A: 故障收口返回 500（实际 {code}: {data}）")

    # 五面互证：全部回到点下去之前
    dev_after = h.device_row(dev)
    t_after = h.ticket_row(tid)
    check(dev_after["local_ms"] == pre["local_ms"],
          f"A: 设备 local 回到点收前 {pre['local_ms']}（补齐脏写已撤）")
    check(dev_after["sync_state"] == "校时中", "A: 同步态灯仍是校时中，未被半截收口亮成空闲")
    check(t_after["status"] == "在途", "A: 单据仍在途，回执没有先亮")
    check(t_after["closed_local_ms"] is None and t_after["closed_remain_ms"] is None,
          "A: 收口落钟字段为空，无半截落账")
    check(h.step_rows(tid) == pre_steps, "A: 拨表痕回到点收前（收口补齐行已撤）")
    check(h.slew_rows(tid) == pre_slews, "A: 此前已提交的拧表痕保留（只回滚收口事务）")
    check(not h.sql("SELECT id FROM align_bucket WHERE kind='收口审计' AND ref_id=?", (tid,)),
          "A: 半截收口不留下收口审计行")

    # 故障撤掉，同一单正常收口：系统没被半截写污染
    code2, receipt = h.post(f"/校时单/{tid}/收口")
    check(code2 == 200, "A: 故障过后同单可正常收口")
    dev_final = h.device_row(dev)
    check(dev_final["local_ms"] == ticket["target_ms"], "A: 正常收口 local 到 target")
    check(receipt["closed_remain_ms"] == 0 and len(h.step_rows(tid)) == 1,
          "A: 剩余归零且一条补齐拨表痕落库")
    check(dev_final["sync_state"] == "空闲", "A: 正常收口灯才回空闲")


def scenario_b_concurrent_interleave(h: Harness) -> None:
    print("\n--- B. 收口写口 × 拧表推进同窗并发 → 门闩串行、两种次序都自洽 ---")
    saw_close_win = False
    saw_slew_win = False
    for round_no in range(1, 9):
        ticket = open_slew_ticket(h, 2)
        tid, dev = ticket["id"], ticket["device_id"]
        base_local = h.device_row(dev)["local_ms"]
        target = ticket["target_ms"]
        gap = target - base_local
        results: dict[str, tuple] = {}

        def do_close() -> None:
            results["close"] = h.post(f"/校时单/{tid}/收口")

        def do_slew() -> None:
            results["slew"] = h.post(f"/拧表/{tid}", {"apply_ms": 500})

        t1 = threading.Thread(target=do_close)
        t2 = threading.Thread(target=do_slew)
        t1.start(); t2.start()
        t1.join(); t2.join()
        check(set(results) == {"close", "slew"}, f"B{round_no}: 两个并发请求都返回了")

        close_code, slew_code = results["close"][0], results["slew"][0]
        check(close_code == 200, f"B{round_no}: 收口必成功（实际 {close_code}）")
        check(slew_code in (200, 409), f"B{round_no}: 拧表只可能 200/409（实际 {slew_code}）")

        dev_after = h.device_row(dev)
        t_after = h.ticket_row(tid)
        slews, steps = h.slew_rows(tid), h.step_rows(tid)

        if slew_code == 409:
            # 收口先拿门闩：拧表被拒、无拧表痕，收口补齐整段缺口
            saw_close_win = True
            check(dev_after["local_ms"] == target, f"B{round_no}(收口赢): local=target")
            check(t_after["status"] == "已收口" and t_after["closed_remain_ms"] == 0,
                  f"B{round_no}(收口赢): 已收口且剩余 0")
            check(len(slews) == 0 and len(steps) == 1, f"B{round_no}(收口赢): 无拧表痕、一条补齐痕")
            check(steps[0]["after_ms"] - steps[0]["before_ms"] == gap,
                  f"B{round_no}(收口赢): 拨表跳量=整段缺口 {gap}")
        else:
            # 拧表先拿门闩：合法 +500 提交；收口后到，补齐剩余 2700
            saw_slew_win = True
            check(len(slews) == 1, f"B{round_no}(拧表赢): 恰一条拧表痕")
            check(slews[0]["remain_ms"] == gap - 500,
                  f"B{round_no}(拧表赢): 拧表推进条剩余={gap - 500}，与设备行对算一致")
            check(len(steps) == 1, f"B{round_no}(拧表赢): 收口再补一条拨表痕")
            check(steps[0]["after_ms"] - steps[0]["before_ms"] == gap - 500,
                  f"B{round_no}(拧表赢): 收口跳量=拧表后剩余 {gap - 500}，不重复跳 500")
            check(t_after["status"] == "已收口" and t_after["closed_remain_ms"] == 0,
                  f"B{round_no}(拧表赢): 收口后剩余归零")

        # 共同不变量：local 精确到 target、灯空闲、补偿总量=缺口、失败方不静默
        check(dev_after["local_ms"] == target, f"B{round_no}: 终态 local 精确=target，无脏写叠加")
        check(dev_after["sync_state"] == "空闲", f"B{round_no}: 终态同步态灯空闲")
        slew_delta = (gap - slews[0]["remain_ms"]) if slews else 0
        step_applied = sum(s["after_ms"] - s["before_ms"] for s in steps)
        check(slew_delta + step_applied == gap,
              f"B{round_no}: 拧表推进 {slew_delta} + 拨表 {step_applied} = 缺口 {gap}")

        # 收口后再拧必须硬拒，local 不动
        final_local = h.device_row(dev)["local_ms"]
        code3, _ = h.post(f"/拧表/{tid}", {"apply_ms": 500})
        check(code3 == 409, f"B{round_no}: 收口后拧表硬拒 409")
        check(h.device_row(dev)["local_ms"] == final_local, f"B{round_no}: 拒后 local 不动")

    check(saw_close_win, "B: 至少一轮收口先赢")
    check(saw_slew_win, "B: 至少一轮拧表先赢（两种交错次序都验到）")


def scenario_c_rollback_keeps_local(h: Harness) -> None:
    print("\n--- C. 失败回滚 → local 保持点收前现值、不补拨 ---")
    ticket = open_slew_ticket(h, 1)
    tid, dev = ticket["id"], ticket["device_id"]
    h.post(f"/拧表/{tid}", {"apply_ms": 500})
    h.post(f"/拧表/{tid}", {"apply_ms": 500})
    pre = h.device_row(dev)
    pre_steps = h.step_rows(tid)
    check(ticket["target_ms"] - pre["local_ms"] == 2200, "C: 点收前剩余=2200")

    code, data = h.post(f"/校时单/{tid}/失败回滚")
    check(code == 200, f"C: 回滚成功（实际 {code}: {data}）")
    dev_after, t_after = h.device_row(dev), h.ticket_row(tid)
    check(dev_after["local_ms"] == pre["local_ms"], "C: 回滚后 local 保持点收前现值，不补拨")
    check(dev_after["sync_state"] == "空闲", "C: 同步态灯回空闲")
    check(t_after["status"] == "已回滚", "C: 单据标记已回滚")
    check(h.step_rows(tid) == pre_steps, "C: 回滚不产生任何拨表痕")
    c1, _ = h.post(f"/校时单/{tid}/收口")
    c2, _ = h.post(f"/拧表/{tid}", {"apply_ms": 500})
    check(c1 == 409 and c2 == 409, f"C: 已回滚单收口/拧表均拒（{c1},{c2}）")


def scenario_d_step_reject(h: Harness) -> None:
    print("\n--- D. 步进单误点收口/误走拧表轨：硬拒且原因可回看 ---")
    h.set_gap(1, 3200)
    st = h.open_ticket(1, source_id=1, mode="步进")
    tid = st["id"]
    local_before = h.device_row(1)["local_ms"]

    code, data = h.post(f"/校时单/{tid}/收口")
    check(code == 409, f"D: 步进单未拨表收口硬拒 409（实际 {code}: {data}）")
    check(h.device_row(1)["local_ms"] == local_before, "D: 拒绝后 local 不动")
    check(h.ticket_row(tid)["status"] == "在途", "D: 单据仍在途")
    rej = h.sql("SELECT * FROM align_bucket WHERE kind='收口拒绝' AND ref_id=? ORDER BY id", (tid,))
    check(rej and "步进" in rej[-1]["projection"], f"D: 拒绝原因可回看：{rej[-1]['projection'] if rej else '无'}")

    code2, data2 = h.post(f"/拧表/{tid}", {"apply_ms": 500})
    check(code2 == 409, f"D: 步进单误走拧表轨硬拒 409（实际 {code2}: {data2}）")
    check(h.device_row(1)["local_ms"] == local_before, "D: 拧表轨拒绝后 local 仍不动")
    check(len(h.slew_rows(tid)) == 0, "D: 无拧表痕")


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="tl-03-")) / "t03.db"
    failures = 0
    with Harness(str(tmp), fault=True, port=12523) as h:
        for fn in (
            scenario_a_half_close_rollback,
            scenario_b_concurrent_interleave,
            scenario_c_rollback_keeps_local,
            scenario_d_step_reject,
        ):
            try:
                fn(h)
            except CheckFailed as e:
                failures += 1
                print(f"  ✗ 失败: {e}")

    print("\n" + "=" * 52)
    if failures:
        print(f"脚本三结论：{failures} 组断言失败——交错失败未回到点下去之前")
        return 1
    print("脚本三结论：交错回滚/并发串行/回滚保值/步进硬拒全部成立")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
