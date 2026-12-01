# 收口/拧表 可验脚本

三个脚本各自启动**隔离的临时 uvicorn + 临时 SQLite 库**（端口互不相同、跑完即止），
不依赖外部环境、不需要预装 httpx，仅用标准库。读侧一律同时走 HTTP 回执与
设备行/库表直读两条路，回执只作线索，落点以设备行为准。

## 运行

```bash
cd backend
.venv/bin/python tests/close_policy_fork.py       # 脚本一：停现/补齐两臂分叉断言
.venv/bin/python tests/close_slew_interleave.py  # 脚本二：收口×拧表交错半截回滚 + 并发串行
.venv/bin/python tests/sync_remain_jump.py       # 脚本三：同步态与剩余同跳、四方互证
```

退出码 0 表示全部断言成立；任一断言失败退出码为 1 并打印 `✗`。

## 各脚本钉的规矩

| 脚本 | 覆盖的双侧可验路径 |
| --- | --- |
| `close_policy_fork.py` | 剩余未清收口（正/负缺口两个方向）、停现臂 local 不变且零拨表痕、补齐臂 local=target 且剩余归零并留「收口补齐」痕、两臂对拍量互斥、步进单未拨表收口与误走拧表轨均硬拒且 local 不动、停现口径长期离目标仍可从设备行读出收前值、对读屏同屏对齐 |
| `close_slew_interleave.py` | 半截收口故障注入（`TIMESLEW_FAULT=1` + `X-Fault-Injection: close-halfway`）后整事务回到点收前、收口与拧表 8 轮并发（两种拿闩次序都验到）终态自洽无脏写、失败回滚后 local 保持现值不补拨 |
| `sync_remain_jump.py` | 开单/收口/回滚的同步态与剩余同事务同跳、拧表 local 增量与剩余行递减对算一致、收口回执→设备 local→剩余行→对读屏四方互证 |

## 故障注入开关

半截回滚只在环境变量 `TIMESLEW_FAULT=1` 且请求带头
`X-Fault-Injection: close-halfway` 时触发；默认关闭，生产路径零影响
（见 `app/services/fault.py`）。
