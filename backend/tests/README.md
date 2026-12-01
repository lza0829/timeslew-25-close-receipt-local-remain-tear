# 收口/拧表 可验脚本（CR-25 三份）

三个脚本各自启动**隔离的临时 uvicorn + 临时 SQLite 库**（端口互不相同、跑完即止），
不依赖外部环境、不需要预装 httpx，仅用标准库。读侧一律同时走 HTTP 回执与
设备行/库表直读两条路，回执只作线索，落点以设备行为准。

## 运行

```bash
cd backend
.venv/bin/python tests/01_local_remain_together.py        # 脚本一：local 与剩余是否一起动
.venv/bin/python tests/02_bypass_local_receipt_rehang.py  # 脚本二：旁路改 local 后回执会不会回挂
.venv/bin/python tests/03_close_slew_interleave.py        # 脚本三：收口和拧表交错
```

退出码 0 表示全部断言成立；任一断言失败退出码为 1 并打印 `✗`。

## 各脚本钉的规矩

| 脚本 | 覆盖的双侧可验路径 |
| --- | --- |
| `01_local_remain_together.py` | 收口回执出现后立刻并排读 回执/设备册 local/库内剩余差，再刷新对读屏与同步态灯，三面同值；停现臂 local 停收前水位、剩余保留、零拨表痕；补齐臂 local 一跳到 target、剩余归零、留一条「收口补齐」痕；两臂对拍量互斥；未齐项（剩余非 0）在对读屏与收口审计行亮出，不自称已清；同步态灯以 local 与剩余差是否同跳为准；步进单未拨表点收口与误走拧表轨均硬拒、local 不动、拒绝原因落「收口拒绝」可回看；正/负缺口两个方向 |
| `02_bypass_local_receipt_rehang.py` | 先收口后旁路 PATCH 设备 local：回执不回挂、单据钉死已收口、closed_local_ms/剩余差/同步态/收口审计不被旁路写带走；对读屏诚实摊开「回执落点 ≠ 设备行 local」的对不上、无 surface_ok 粉饰键；已收口单重复收口 409 且留痕；在途半截旁路改 local 后收口，回执与最新 local 同一次读、补齐痕记真实起点；断言 settings 中无任何 facade/surface/cr25 粉饰快照键 |
| `03_close_slew_interleave.py` | 半截收口故障注入后整事务回滚（回执/local/剩余/拨表痕/态灯全回点收前、无半截审计），故障撤后同单可正常收口；收口×拧表 8 轮并发（两种拿闩次序都验到），门闩串行、失败方 409、总补偿=拧表推进+收口拨表恰等于缺口；失败回滚后 local 保持现值不补拨；步进单误点收口/误走拧表轨硬拒且原因可回看；收口后再拧硬拒。到站自动收口、回滚后进度条保留不在本题 |

## 读序（站规）

收口回执一出现，立刻把 local 和剩余并排读，再刷新对读剩余和同步态灯：
任一屏与另一屏对不上即错账。灯先齐后跳时，以 local 与剩余差是否同跳为准，
不能用灯色或收口文案把收口说圆；剩余差不归零时，收口审计行不能单独充当已清。

## 故障注入开关

半截回滚只在环境变量 `TIMESLEW_FAULT=1` 且请求带头
`X-Fault-Injection: close-halfway` 时触发；默认关闭，生产路径零影响
（见 `app/services/fault.py`）。
