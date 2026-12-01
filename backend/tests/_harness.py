"""测试公共件：自起隔离 uvicorn（临时库），API 调用 + 设备行直读双路复核。

仅用标准库；脚本放在 backend/tests/，与业务代码分离。
运行：.venv/bin/python tests/_harness.py 自检
"""
from __future__ import annotations
import json
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.request
import urllib.error
import urllib.parse
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]


def _free_port(port: int) -> None:
    """清理可能残留、占用本测试端口的 uvicorn 进程。

    容器内 ss 可能拿不到 pid，这里直接按命令行里的 --port <port> 精确匹配，
    只杀 uvicorn 测试进程，不碰别的。
    """
    suffix = f"--port {port}"
    try:
        out = subprocess.run(["ps", "-eo", "pid,args"], capture_output=True, text=True, timeout=5).stdout
    except Exception:  # noqa: BLE001
        return
    for line in out.splitlines():
        if "uvicorn" not in line or suffix not in line:
            continue
        pid_str = line.strip().split(None, 1)[0]
        if not pid_str.isdigit():
            continue
        pid = int(pid_str)
        if pid == os.getpid():
            continue
        try:
            os.kill(pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            continue
    # 等端口真正释放
    for _ in range(20):
        if not _port_open(port):
            return
        time.sleep(0.25)


def _port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


class CheckFailed(AssertionError):
    pass


def check(cond: bool, msg: str) -> None:
    if not cond:
        raise CheckFailed(msg)
    print(f"  ✓ {msg}")


class Harness:
    def __init__(self, db_path: str, fault: bool = False, port: int = 12501):
        self.db_path = db_path
        self.port = port
        self.base = f"http://127.0.0.1:{port}/api"
        # 全新库 + 端口清理，杜绝旧服务/旧库干扰
        for suffix in ("", "-wal", "-shm"):
            p = Path(db_path + suffix)
            if p.exists():
                p.unlink()
        _free_port(port)
        env = os.environ.copy()
        env["TIMESLEW_DB"] = db_path
        if fault:
            env["TIMESLEW_FAULT"] = "1"
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port), "--log-level", "warning"],
            cwd=BACKEND_DIR,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        self._wait_ready()

    def _wait_ready(self, timeout: float = 40.0) -> None:
        deadline = time.time() + timeout
        last = None
        ready_once = False
        while time.time() < deadline:
            if self.proc.poll() is not None:
                out = self.proc.stdout.read().decode("utf-8", "replace") if self.proc.stdout else ""
                raise RuntimeError(f"服务提前退出（多半端口被占）:\n{out}")
            try:
                code, data = self.get("/健康")
                if code == 200 and self._schema_ready():
                    # 确认对的是自己这个新库：种子刚建、尚无任何校时单
                    tickets = self.sql("SELECT COUNT(*) AS c FROM sync_tickets")
                    if tickets and tickets[0]["c"] == 0:
                        return
                    ready_once = True
                    last = "健康通过但库非全新（疑似连到旧服务），继续等待端口切换"
            except Exception as exc:  # noqa: BLE001
                last = exc
            time.sleep(0.5)
        raise RuntimeError(f"服务未在 {timeout}s 内就绪（ready_once={ready_once}）: {last}")

    def _schema_ready(self) -> bool:
        try:
            conn = sqlite3.connect(self.db_path, timeout=2)
            try:
                names = {r[0] for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()}
            finally:
                conn.close()
            return {"devices", "sync_tickets", "clock_rules"} <= names
        except sqlite3.Error:
            return False

    def close(self) -> None:
        self.proc.terminate()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()

    def __enter__(self) -> "Harness":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ---- HTTP ----
    def request(self, method: str, path: str, body=None, headers=None):
        # 中文路径按 UTF-8 百分号编码，避免 urllib 默认 ASCII 编码报错
        url = self.base + urllib.parse.quote(path, safe="/")
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Content-Type", "application/json")
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                raw = resp.read().decode()
                return resp.status, json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            raw = e.read().decode()
            try:
                return e.code, json.loads(raw)
            except json.JSONDecodeError:
                return e.code, {"原文": raw}

    def get(self, path: str):
        return self.request("GET", path)

    def post(self, path: str, body=None, headers=None):
        return self.request("POST", path, body, headers)

    def patch(self, path: str, body=None):
        return self.request("PATCH", path, body)

    # ---- 读侧：从设备行/库表直读复核，不信回执单方说法 ----
    def sql(self, sql: str, params=(), retries: int = 5):
        """独立连接直读。WAL 下偶发看不到对端最新帧，按重试拉齐。"""
        last_err = None
        for attempt in range(retries):
            try:
                conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True, timeout=15)
                conn.row_factory = sqlite3.Row
                try:
                    conn.execute("PRAGMA busy_timeout=15000")
                    return [dict(r) for r in conn.execute(sql, params).fetchall()]
                finally:
                    conn.close()
            except sqlite3.Error as exc:  # noqa: BLE001
                last_err = exc
                time.sleep(0.3 * (attempt + 1))
        raise RuntimeError(f"直读失败({sql}): {last_err}")

    def device_row(self, device_id: int) -> dict:
        rows = self.sql("SELECT * FROM devices WHERE id=?", (device_id,))
        check(len(rows) == 1, f"设备 {device_id} 唯一存在")
        return rows[0]

    def ticket_row(self, ticket_id: int) -> dict:
        rows = self.sql("SELECT * FROM sync_tickets WHERE id=?", (ticket_id,))
        check(len(rows) == 1, f"校时单 {ticket_id} 唯一存在")
        return rows[0]

    def step_rows(self, ticket_id: int) -> list[dict]:
        return self.sql("SELECT * FROM step_runs WHERE ticket_id=? ORDER BY id", (ticket_id,))

    def slew_rows(self, ticket_id: int) -> list[dict]:
        return self.sql("SELECT * FROM slew_runs WHERE ticket_id=? ORDER BY id", (ticket_id,))

    def set_policy(self, policy: str) -> None:
        code, data = self.patch("/钟规", {"close_policy": policy})
        check(code == 200 and data["close_policy"] == policy, f"钟规收口口径切为 {policy}")

    def open_ticket(self, device_id: int, source_id: int = 1, mode: str = "缓变") -> dict:
        code, data = self.post("/校时单", {"device_id": device_id, "source_id": source_id, "mode": mode})
        check(code == 200, f"开单成功(device={device_id}, mode={mode}) -> {data}")
        return data

    def set_gap(self, source_id: int, offset_ms: int) -> None:
        code, _ = self.patch(f"/源钟/{source_id}", {"offset_ms": offset_ms})
        check(code == 200, f"源 {source_id} 偏移置 {offset_ms}ms（造出真实剩余）")
