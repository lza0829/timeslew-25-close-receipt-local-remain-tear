"""脚本二：收口与拧表同窗交错半截 —— 回滚后 local/剩余必须回到点收前。

覆盖两条双侧可验路径：
  A. 半截收口回滚：带故障头的收口在提交前抛错，整事务回滚；
     收口回执、设备 local、剩余行、拨表痕全部回到点收前水位，单据仍在途。
  B. 收口与拧表并发同窗：两线程同时打收口与拧表，BEGIN IMMEDIATE 串行化，
     不允许交错脏写；无论谁先谁后，设备行 local 与库内剩余/拧表痕必须自洽，
     且失败方收到 409 而不是静默丢写。
  C. 回滚接口（失败回滚）：在途单回滚后 local 保持点收前现值，不补拨、状态空闲。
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
    h.set_policy("补齐")  # 补齐臂才会在收口里写设备行，最能暴露半截脏写
    ticket = h.open_ticket(device_id, source_id=1, mode="缓变")
    return ticket


def scenario_a_half_close_rollback(h: Harness) -> None:
    print("\n--- A. 半截收口故障注入 → 全量回到点收前 ---")
    ticket = open_slew_ticket(h, 1)
    tid, dev = ticket["id"], ticket["device_id"]
    # 先拧一下，制造半截水位
    code, _ = h.post(f"/拧表/{tid}", {"apply_ms": 500})
    check(code == 200, "A: 先拧 500ms 成功")
    pre = h.device_row(dev)
    pre_ticket = h.ticket_row(tid)
    pre_steps = h.step_rows(tid)
    pre_slews = h.slew_rows(tid)
    check(pre_ticket["target_ms"] - pre["local_ms"] == 2700, "A: 点收前剩余=2700（3200-500）")

    code, data = h.post(f"/校时单/{tid}/收口", headers={"X-Fault-Injection": "close-halfway"})
    check(code == 500, f"A: 故障收口返回 500（实际 {code}: {data}）")

    # 回滚后四面互证
    dev_after = h.device_row(dev)
    t_after = h.ticket_row(tid)
    check(dev_after["local_ms"] == pre["local_ms"], f"A: 设备行 local 回到点收前 {pre['local_ms']}（补齐脏写已撤）")
    check(dev_after["sync_state"] == "校时中", "A: 同步态仍为校时中，未被半截收口改成空闲")
    check(t_after["status"] == "在途", "A: 单据仍在途，未落已收口账")
    check(t_after["closed_local_ms"] is None and t_after["closed_remain_ms"] is None,
          "A: 收口落钟字段为空，无半截落账")
    check(h.step_rows(tid) == pre_steps, "A: 拨表痕条数与内容回到点收前（收口补齐行已撤）")
    check(h.slew_rows(tid) == pre_slews, "A: 已提交的拧表痕保留（只回滚收口，不回滚此前已提交拧表）")

    # 故障撤掉后同一单可正常收口，证明系统未被半截写污染
    code2, receipt = h.post(f"/校时单/{tid}/收口")
    check(code2 == 200, "A: 故障过后同单可正常收口")
    dev_final = h.device_row(dev)
    check(dev_final["local_ms"] == ticket["target_ms"], "A: 正常收口后 local 到 target")
    check(receipt["closed_remain_ms"] == 0 and len(h.step_rows(tid)) == 1, "A: 剩余归零且补齐拨表痕落库")


def scenario_b_concurrent_interleave(h: Harness) -> None:
    print("\n--- B. 收口与拧表并发同窗 → 设备门闩串行、无脏写、终态自洽（多轮覆盖两种次序）---")
    # 合法终态只有三种，全部由设备门闩串行产生：
    #   收口先赢: close=200 slew=409，无拧表痕
    #   拧表先赢: slew=200 close=200，拧表合法推进后收口照常补齐（两条痕各属一个合法动作）
    # 不可能出现：close=409（无并发对手能让收口失败，除非拧表先赢但收口仍应成功）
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

        close_code = results["close"][0]
        slew_code = results["slew"][0]
        check(close_code == 200, f"B{round_no}: 收口必成功（实际 {close_code}）")
        check(slew_code in (200, 409), f"B{round_no}: 拧表只可能 200/409（实际 {slew_code}）")

        dev_after = h.device_row(dev)
        t_after = h.ticket_row(tid)
        slews = h.slew_rows(tid)
        steps = h.step_rows(tid)

        if slew_code == 409:
            # 收口先拿门闩：拧表被拒，无拧表痕，收口直接补齐整段缺口
            saw_close_win = True
            check(dev_after["local_ms"] == target, f"B{round_no}(收口赢): 设备行 local=target")
            check(t_after["status"] == "已收口" and t_after["closed_remain_ms"] == 0,
                  f"B{round_no}(收口赢): 单已收口剩余0")
            check(len(slews) == 0 and len(steps) == 1, f"B{round_no}(收口赢): 无拧表痕、一条收口补齐痕")
            check(steps[0]["after_ms"] - steps[0]["before_ms"] == gap,
                  f"B{round_no}(收口赢): 拨表跳量=整段缺口 {gap}")
        else:
            # 拧表先拿门闩：合法 +500 并提交；收口后到，对仍在途单补齐剩余 2700
            saw_slew_win = True
            check(len(slews) == 1, f"B{round_no}(拧表赢): 恰一条拧表痕")
            check(slews[0]["remain_ms"] == gap - 500,
                  f"B{round_no}(拧表赢): 拧表后剩余={gap - 500}，与设备行可对算")
            check(len(steps) == 1, f"B{round_no}(拧表赢): 收口再补一条拨表痕")
            check(steps[0]["after_ms"] - steps[0]["before_ms"] == gap - 500,
                  f"B{round_no}(拧表赢): 收口补齐跳量=拧表后剩余 {gap - 500}，不重复跳 500")
            check(t_after["status"] == "已收口" and t_after["closed_remain_ms"] == 0,
                  f"B{round_no}(拧表赢): 收口后剩余归零")

        # 两种次序的共同不变量：local 精确到 target、无超调/丢失、状态空闲、痕账对算一致
        check(dev_after["local_ms"] == target, f"B{round_no}: 终态设备行 local 精确=target，无脏写叠加")
        check(dev_after["sync_state"] == "空闲", f"B{round_no}: 终态同步态空闲")
        # 总补偿 = 拧表推进量（slew_runs）+ 收口拨表跳量（step_runs），恰补满缺口
        # 拧表推进量 = 缺口 - 拧表后剩余（首个拧表痕的 remain）
        slew_delta = (gap - slews[0]["remain_ms"]) if slews else 0
        step_applied = sum(s["after_ms"] - s["before_ms"] for s in steps)
        check(slew_delta + step_applied == gap,
              f"B{round_no}: 拧表推进 {slew_delta} + 拨表跳量 {step_applied} = 缺口 {gap}（无重复/遗漏）")

        # 收口后再来拧表必须 409，local 不动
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
    dev_after = h.device_row(dev)
    t_after = h.ticket_row(tid)
    check(dev_after["local_ms"] == pre["local_ms"], "C: 回滚后 local 保持点收前现值，不补拨")
    check(dev_after["sync_state"] == "空闲", "C: 同步态回到空闲")
    check(t_after["status"] == "已回滚", "C: 单据标记已回滚")
    check(h.step_rows(tid) == pre_steps, "C: 回滚不产生任何拨表痕")
    # 回滚后再收口/拧表都应拒
    c1, _ = h.post(f"/校时单/{tid}/收口")
    c2, _ = h.post(f"/拧表/{tid}", {"apply_ms": 500})
    check(c1 == 409 and c2 == 409, f"C: 已回滚单收口/拧表均拒（{c1},{c2}）")


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="tl-interleave-")) / "interleave.db"
    failures = 0
    # 故障注入必须打开，A 场景依赖它
    with Harness(str(tmp), fault=True, port=12512) as h:
        for fn in (scenario_a_half_close_rollback, scenario_b_concurrent_interleave, scenario_c_rollback_keeps_local):
            try:
                fn(h)
            except CheckFailed as e:
                failures += 1
                print(f"  ✗ 失败: {e}")

    print("\n" + "=" * 48)
    if failures:
        print(f"脚本二结论：{failures} 组断言失败")
        return 1
    print("脚本二结论：交错半截回滚与并发串行化全部成立，local/剩余均回到点收前水位")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
