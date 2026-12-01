"""脚本一（三份之一）：收口时 local 与拧表剩余差是否一起动。

要钉的规矩（CR-25 对账核心）：
  1. 收口回执一出现，立刻把「回执字段」与「设备册 local / 库内剩余差」并排读，
     再刷新对读屏与同步态灯——任何一面与另一面不一致即错账。
  2. 停现臂：local 停在点收口前水位、剩余差保留、零拨表痕；
     补齐臂：local 一跳到目标、剩余差归零、留且仅留一条「收口补齐」拨表痕；
     两臂对拍量互斥。未拧完就收口选哪条口径由钟规决定，本题不重选。
  3. 剩余差未归零的已收口单，对读屏必须把「收口未齐项」亮出来，
     不得自称已清；同步态灯以 local 与剩余差是否同跳为准，不靠灯色把收口说圆。
  4. 步进单未拨表到位误点收口：硬拒 409、local 不动、单据仍在途，
     拒绝原因落「收口拒绝」审计，可回看；步进单误走拧表轨同拒。
  5. 收口事件与设备 local 必须出自同一次读（同事务提交，回执=设备行=库内行）。

仅用标准库；夹具见 _harness.py（独立 uvicorn + 临时库，设备行直读为准）。
运行：.venv/bin/python tests/01_local_remain_together.py
"""
from __future__ import annotations
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _harness import Harness, CheckFailed, check  # noqa: E402


def close_audit(h: Harness, tid: int) -> dict | None:
    """取该单最近一条收口审计（投影桶视图只留近 30 行，直读审计表更稳）。"""
    rows = h.sql(
        "SELECT * FROM align_bucket WHERE kind='收口审计' AND ref_id=? ORDER BY id DESC LIMIT 1",
        (tid,),
    )
    return rows[0] if rows else None


def paired_read_after_close(h: Harness, tid: int, dev: int) -> dict:
    """站规读序：收口回执出现后，立刻并排读 回执 / 设备册 local / 单据剩余差，
    再刷新对读屏与同步态灯，全部同屏交叉印证。"""
    code, view = h.get("/对读")
    check(code == 200, "对读屏可刷新")
    return {
        "dev": h.device_row(dev),
        "ticket": h.ticket_row(tid),
        "view_dev": next(d for d in view["设备"] if d["id"] == dev),
        "view_ticket": next(t for t in view["校时单"] if t["id"] == tid),
        "view": view,
        "audit": close_audit(h, tid),
    }


def assert_triplet_consistent(face: dict, receipt: dict, label: str) -> None:
    """回执、设备行、对读屏三面同源：收口事件与 local 出自同一次读。"""
    dev, ticket = face["dev"], face["ticket"]
    v_dev, v_ticket = face["view_dev"], face["view_ticket"]
    check(receipt["status"] == ticket["status"] == v_ticket["status"] == "已收口",
          f"[{label}] 回执/库内/对读屏 单据状态同为已收口，无单方亮回执")
    check(receipt["closed_local_ms"] == dev["local_ms"] == v_dev["local_ms"] == v_ticket["closed_local_ms"],
          f"[{label}] 回执落点=设备行 local=对读屏 local，三面同值")
    check(receipt["closed_remain_ms"] == ticket["closed_remain_ms"] == v_ticket["closed_remain_ms"],
          f"[{label}] 剩余差三面同值，对读剩余不另报一套数")
    check(dev["sync_state"] == v_dev["sync_state"],
          f"[{label}] 同步态灯以设备行为准，对读屏与设备册同灯")


def run_arm(h: Harness, device_id: int, gap: int, policy: str) -> dict:
    """造 gap 剩余 → 切口径 → 开缓变单不拧表直接收口，回传对拍量。"""
    h.set_gap(1, gap)
    h.set_policy(policy)
    before = h.device_row(device_id)
    ticket = h.open_ticket(device_id, source_id=1, mode="缓变")
    tid, target, dev = ticket["id"], ticket["target_ms"], ticket["device_id"]
    remain_before = target - before["local_ms"]
    check(remain_before == gap, f"[{policy}] 点收前剩余={remain_before} 等于夹具缺口 {gap}")

    code, receipt = h.post(f"/校时单/{tid}/收口")
    check(code == 200, f"[{policy}] 收口成功 -> {receipt}")

    # 回执一出现立刻并排读，再刷新对读与同步态
    face = paired_read_after_close(h, tid, dev)
    assert_triplet_consistent(face, receipt, policy)
    return {
        "tid": tid,
        "dev": dev,
        "policy": policy,
        "gap": gap,
        "before_local": before["local_ms"],
        "after_local": face["dev"]["local_ms"],
        "target": target,
        "local_delta": face["dev"]["local_ms"] - before["local_ms"],
        "receipt": receipt,
        "db_remain": face["ticket"]["closed_remain_ms"],
        "state": face["dev"]["sync_state"],
        "step_rows": h.step_rows(tid),
        "view": face["view"],
        "audit": face["audit"],
    }


def assert_hold(r: dict) -> None:
    p = r["policy"]
    check(r["local_delta"] == 0, f"[{p}] local 与剩余一起按停现落账：local 增量 0，停在点收前水位")
    check(r["after_local"] == r["before_local"], f"[{p}] 设备行 local 仍为收口前值 {r['before_local']}")
    check(r["receipt"]["closed_local_ms"] == r["before_local"], f"[{p}] 回执落点与设备行一致")
    check(r["db_remain"] == r["gap"] and r["receipt"]["closed_remain_ms"] == r["gap"],
          f"[{p}] 剩余差保留={r['gap']}，local 不动则剩余不清，二者同跳口径一致")
    check(len(r["step_rows"]) == 0, f"[{p}] 停现臂零拨表痕，不靠假痕把账做平")
    face = r["view"]
    # 未齐项必须亮出来：停现收口后仍有剩余，对读屏不得自称已清
    v_ticket = next(t for t in face["校时单"] if t["id"] == r["tid"])
    check(v_ticket["closed_remain_ms"] == r["gap"] and r["gap"] != 0,
          f"[{p}] 未齐项在场：对读剩余={v_ticket['closed_remain_ms']} 非 0，未自称已清")
    check(v_ticket["status"] == "已收口",
          f"[{p}] 单据可以是已收口，但收口审计行不能单独充当已清（剩余仍挂着）")
    audit = r["audit"]
    check(audit is not None and re.search(rf"(?<!\d)剩余={re.escape(str(r['gap']))}(?!\d)", audit["projection"]),
          f"[{p}] 收口审计行同屏写出保留剩余 {r['gap']}，未齐项可翻")
    check(r["state"] == "空闲", f"[{p}] 同步态灯回空闲——灯色不掩盖未齐剩余")


def assert_catchup(r: dict) -> None:
    p = r["policy"]
    check(r["after_local"] == r["target"], f"[{p}] local 与剩余一起动：local 一跳到 target {r['target']}")
    check(r["local_delta"] == r["gap"], f"[{p}] local 增量={r['local_delta']} 恰为收前剩余 {r['gap']}")
    check(r["receipt"]["closed_local_ms"] == r["target"], f"[{p}] 回执落点=target，与设备行一致")
    check(r["db_remain"] == 0 and r["receipt"]["closed_remain_ms"] == 0,
          f"[{p}] local 到目标的同一跳里剩余差归零，不允许 local 动了剩余不归零")
    check(len(r["step_rows"]) == 1, f"[{p}] 补齐臂留且仅留一条拨表痕")
    s = r["step_rows"][0]
    check(s["result"] == "收口补齐" and s["before_ms"] == r["before_local"] and s["after_ms"] == r["target"],
          f"[{p}] 拨表痕可核：{s['before_ms']}→{s['after_ms']}")
    check(r["state"] == "空闲", f"[{p}] 同步态灯回空闲，与剩余归零同跳")
    audit = r["audit"]
    check(audit is not None and re.search(r"剩余=0(?!\d)", audit["projection"]),
          f"[{p}] 收口审计行记录剩余归零")


def assert_step_rejection(h: Harness) -> None:
    print("\n--- 步进单未拨表误点收口：硬拒 + 拒绝原因可回看 ---")
    h.set_gap(1, 3200)
    st = h.open_ticket(1, source_id=1, mode="步进")
    tid = st["id"]
    local_before = h.device_row(1)["local_ms"]

    code, data = h.post(f"/校时单/{tid}/收口")
    check(code == 409, f"步进单未拨到位点收口被硬拒 409（实际 {code}: {data}）")
    check(h.device_row(1)["local_ms"] == local_before, "硬拒后设备册 local 一寸不动")
    check(h.ticket_row(tid)["status"] == "在途", "硬拒后单据仍在途，没有回执先亮")
    check(h.device_row(1)["sync_state"] == "校时中", "硬拒后同步态灯仍是校时中，未跳空闲")

    # 拒绝原因可回看：独立短事务留痕，不随主事务回滚
    rows = h.sql(
        "SELECT * FROM align_bucket WHERE kind='收口拒绝' AND ref_id=? ORDER BY id",
        (tid,),
    )
    check(len(rows) >= 1 and "步进" in rows[-1]["projection"],
          f"收口拒绝审计可回看：{rows[-1]['projection'] if rows else '无留痕'}")

    # 步进单误走拧表轨同样硬拒，且不留拧表痕、local 不动
    code2, data2 = h.post(f"/拧表/{tid}", {"apply_ms": 500})
    check(code2 == 409, f"步进单误走拧表轨被拒 409（实际 {code2}: {data2}）")
    check(h.device_row(1)["local_ms"] == local_before, "拧表轨硬拒后 local 仍不动")
    check(len(h.slew_rows(tid)) == 0, "无拧表痕落库")

    # 拨表到位后再收口：这才允许，且收口后 local=target、剩余 0
    code3, step_row = h.post(f"/拨表/{tid}")
    check(code3 == 200, f"步进单拨表到位成功（实际 {code3}）")
    code4, receipt = h.post(f"/校时单/{tid}/收口")
    check(code4 == 200, "拨表到位后收口放行")
    face = paired_read_after_close(h, tid, 1)
    assert_triplet_consistent(face, receipt, "步进到位收口")
    check(face["dev"]["local_ms"] == st["target_ms"] and receipt["closed_remain_ms"] == 0,
          "步进到位收口 local=target、剩余 0")


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="tl-01-")) / "t01.db"
    failures = 0
    with Harness(str(tmp), fault=False, port=12521) as h:
        # 两个方向：设备1 慢钟（正缺口）、设备2 快钟（负缺口）
        for device_id, gap, direction in ((1, 3200, "慢钟/正缺口"), (2, -2600, "快钟/负缺口")):
            print(f"\n=== 设备{device_id} {direction}（gap={gap}）两臂对拍 ===")
            try:
                hold = run_arm(h, device_id, gap, "停现")
                assert_hold(hold)
                # 停现臂长期离目标：local 水位在半截之后再看一次，仍是收前值
                again = h.device_row(device_id)
                check(again["local_ms"] == hold["before_local"],
                      f"[停现] local 水位再读仍为收前值 {hold['before_local']}，回执没把 local 偷偷带走")

                catch = run_arm(h, device_id, gap, "补齐")
                assert_catchup(catch)

                # 两臂对拍量必须互斥：local 与剩余要么一起停、要么一起清
                check(hold["local_delta"] == 0 and catch["local_delta"] == gap,
                      "两臂 local 对拍：停现=0 vs 补齐=剩余，互斥")
                check(len(hold["step_rows"]) == 0 and len(catch["step_rows"]) == 1,
                      "两臂拨表痕对拍：停现无痕 vs 补齐一痕，互斥")
                check(hold["db_remain"] == gap and catch["db_remain"] == 0,
                      "两臂剩余对拍：停现保留 vs 补齐归零，随 local 同跳")
            except CheckFailed as e:
                failures += 1
                print(f"  ✗ 失败: {e}")

        try:
            assert_step_rejection(h)
        except CheckFailed as e:
            failures += 1
            print(f"  ✗ 失败: {e}")

    print("\n" + "=" * 52)
    if failures:
        print(f"脚本一结论：{failures} 组断言失败——local 与剩余没有一起动")
        return 1
    print("脚本一结论：local 与剩余差同跳成立，未齐项亮灯、步进硬拒留痕均成立")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
