"""收口半截故障注入。

仅当环境变量 TIMESLEW_FAULT=1 且请求带 X-Fault-Injection: close-halfway 时触发。
异常在写事务内部抛出，由 db() 上下文整体回滚，用于验证「半截收口必须回到点收前」。
默认关闭，生产路径零影响。
"""
from __future__ import annotations
import os
from fastapi import HTTPException, Request

FAULT_HEADER = "x-fault-injection"
FAULT_VALUE = "close-halfway"


def fault_enabled() -> bool:
    return os.environ.get("TIMESLEW_FAULT") == "1"


def raise_if_close_halfway(request: Request) -> None:
    if fault_enabled() and request.headers.get(FAULT_HEADER, "").lower() == FAULT_VALUE:
        raise HTTPException(500, "故障注入：收口落库半截，事务回滚")
