from __future__ import annotations
import sqlite3
import threading
from contextlib import contextmanager
from app.config import DB_PATH

# 应用层按设备串行化写门闩。
# WAL 下两个连接可同时 BEGIN IMMEDIATE 而不立刻冲突，读快照都定格在对方提交前，
# 单靠数据库锁挡不住「收口与拧表同窗」的交错双写；同一设备的写事务在此排队，
# 后到者拿到门闩后再开事务，读到的必然是前一个已提交的最新状态。
_device_locks: dict[int, threading.Lock] = {}
_locks_guard = threading.Lock()


def device_lock(device_id: int) -> threading.Lock:
    with _locks_guard:
        lk = _device_locks.get(device_id)
        if lk is None:
            lk = threading.Lock()
            _device_locks[device_id] = lk
        return lk


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


@contextmanager
def db(immediate: bool = False, device_id: int | None = None):
    """写事务上下文。

    immediate: 开 BEGIN IMMEDIATE 拿数据库保留锁。
    device_id: 给定后，先取该设备的应用层门闩，把同一设备的收口/拧表/拨表
               严格串行，消除 WAL 读快照竞态；门闩在整个事务期间持有。
    """
    app_lock = device_lock(device_id) if device_id is not None else None
    if app_lock is not None:
        app_lock.acquire()
    conn = connect()
    try:
        if immediate:
            conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
        if app_lock is not None:
            app_lock.release()


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS devices (
          id INTEGER PRIMARY KEY,
          name TEXT NOT NULL,
          local_ms INTEGER NOT NULL,
          drift_ppm INTEGER NOT NULL DEFAULT 0,
          sync_state TEXT NOT NULL DEFAULT '空闲',
          note TEXT
        );
        CREATE TABLE IF NOT EXISTS sources (
          id INTEGER PRIMARY KEY,
          name TEXT NOT NULL,
          reachable INTEGER NOT NULL DEFAULT 1,
          offset_ms INTEGER NOT NULL DEFAULT 0,
          weight INTEGER NOT NULL DEFAULT 1
        );
        CREATE TABLE IF NOT EXISTS sync_tickets (
          id INTEGER PRIMARY KEY,
          device_id INTEGER NOT NULL,
          source_id INTEGER NOT NULL,
          mode TEXT NOT NULL,
          status TEXT NOT NULL DEFAULT '在途',
          target_ms INTEGER NOT NULL,
          locked_offset_ms INTEGER,
          opened_at TEXT NOT NULL,
          closed_at TEXT,
          detail TEXT,
          FOREIGN KEY(device_id) REFERENCES devices(id),
          FOREIGN KEY(source_id) REFERENCES sources(id)
        );
        CREATE TABLE IF NOT EXISTS step_runs (
          id INTEGER PRIMARY KEY,
          ticket_id INTEGER NOT NULL,
          before_ms INTEGER NOT NULL,
          after_ms INTEGER NOT NULL,
          at TEXT NOT NULL,
          result TEXT NOT NULL,
          FOREIGN KEY(ticket_id) REFERENCES sync_tickets(id)
        );
        CREATE TABLE IF NOT EXISTS slew_runs (
          id INTEGER PRIMARY KEY,
          ticket_id INTEGER NOT NULL,
          rate_ppm INTEGER NOT NULL,
          remain_ms INTEGER NOT NULL,
          at TEXT NOT NULL,
          result TEXT NOT NULL,
          FOREIGN KEY(ticket_id) REFERENCES sync_tickets(id)
        );
        CREATE TABLE IF NOT EXISTS write_stamps (
          id INTEGER PRIMARY KEY,
          device_id INTEGER NOT NULL,
          ticket_id INTEGER,
          stamp_ms INTEGER NOT NULL,
          follow TEXT NOT NULL,
          at TEXT NOT NULL,
          payload TEXT,
          FOREIGN KEY(device_id) REFERENCES devices(id),
          FOREIGN KEY(ticket_id) REFERENCES sync_tickets(id)
        );
        CREATE TABLE IF NOT EXISTS drift_rows (
          id INTEGER PRIMARY KEY,
          device_id INTEGER NOT NULL,
          ticket_id INTEGER,
          status TEXT NOT NULL DEFAULT '待核',
          gap_ms INTEGER NOT NULL,
          at TEXT NOT NULL,
          note TEXT,
          FOREIGN KEY(device_id) REFERENCES devices(id)
        );
        CREATE TABLE IF NOT EXISTS align_bucket (
          id INTEGER PRIMARY KEY,
          kind TEXT NOT NULL,
          ref_id INTEGER NOT NULL,
          projection TEXT NOT NULL,
          at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS clock_rules (
          id INTEGER PRIMARY KEY CHECK (id = 1),
          default_mode TEXT NOT NULL DEFAULT '缓变',
          step_threshold_ms INTEGER NOT NULL DEFAULT 5000,
          slew_rate_ppm INTEGER NOT NULL DEFAULT 200,
          stamp_follow TEXT NOT NULL DEFAULT '跟新钟',
          close_policy TEXT NOT NULL DEFAULT '停现'
        );
        """
    )
    _migrate(conn)


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _migrate(conn: sqlite3.Connection) -> None:
    """对既有库做加法式迁移，保留旧数据。"""
    ticket_cols = _columns(conn, "sync_tickets")
    if "closed_local_ms" not in ticket_cols:
        conn.execute("ALTER TABLE sync_tickets ADD COLUMN closed_local_ms INTEGER")
    if "closed_remain_ms" not in ticket_cols:
        conn.execute("ALTER TABLE sync_tickets ADD COLUMN closed_remain_ms INTEGER")
    if "close_policy" not in ticket_cols:
        conn.execute("ALTER TABLE sync_tickets ADD COLUMN close_policy TEXT")
    rule_cols = _columns(conn, "clock_rules")
    if "close_policy" not in rule_cols:
        conn.execute("ALTER TABLE clock_rules ADD COLUMN close_policy TEXT NOT NULL DEFAULT '停现'")
