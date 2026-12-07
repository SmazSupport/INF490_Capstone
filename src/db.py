import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "monitoring.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS networks (
    network_id TEXT PRIMARY KEY,
    name TEXT,
    property_json TEXT,
    uplink_json TEXT,
    last_poll TEXT
);

CREATE TABLE IF NOT EXISTS devices (
    mac TEXT PRIMARY KEY,
    network_id TEXT,
    name TEXT,
    ip TEXT,
    vlan TEXT,
    switch_serial TEXT,
    switch_port TEXT,
    manufacturer TEXT,
    ssid TEXT,
    first_seen TEXT,
    last_seen TEXT,
    status TEXT DEFAULT 'online',
    usage_sent INTEGER,
    usage_recv INTEGER,
    policy TEXT
);

CREATE TABLE IF NOT EXISTS device_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    network_id TEXT,
    mac TEXT,
    field TEXT,
    old_value TEXT,
    new_value TEXT,
    changed_at TEXT
);

CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    network_id TEXT,
    alert_type TEXT,
    mac TEXT,
    message TEXT,
    created_at TEXT,
    acknowledged INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS network_devices (
    serial TEXT PRIMARY KEY,
    network_id TEXT,
    name TEXT,
    model TEXT,
    mac TEXT,
    lan_ip TEXT,
    firmware TEXT,
    product_type TEXT,
    first_seen TEXT,
    last_seen TEXT
);

CREATE TABLE IF NOT EXISTS device_notes (
    mac TEXT PRIMARY KEY,
    note TEXT,
    updated_at TEXT,
    updated_by TEXT
);

CREATE TABLE IF NOT EXISTS polls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    network_id TEXT,
    polled_at TEXT,
    online INTEGER,
    offline INTEGER,
    total INTEGER,
    api_latency_ms REAL,
    source TEXT DEFAULT 'api',
    meta TEXT
);

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE,
    password_hash TEXT,
    role TEXT DEFAULT 'viewer',
    created_at TEXT
);
"""


def get_conn() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def init_db(primary_network_id: str | None = None) -> None:
    with get_conn() as conn:
        conn.executescript(SCHEMA)
        dev_cols = {r["name"] for r in conn.execute("PRAGMA table_info(devices)")}
        for col, ddl in (
            ("ssid", "ALTER TABLE devices ADD COLUMN ssid TEXT"),
            ("usage_sent", "ALTER TABLE devices ADD COLUMN usage_sent INTEGER"),
            ("usage_recv", "ALTER TABLE devices ADD COLUMN usage_recv INTEGER"),
            ("network_id", "ALTER TABLE devices ADD COLUMN network_id TEXT"),
            ("policy", "ALTER TABLE devices ADD COLUMN policy TEXT"),
        ):
            if col not in dev_cols:
                conn.execute(ddl)
        for table in ("device_history", "alerts", "network_devices"):
            cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
            if "network_id" not in cols:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN network_id TEXT")
        poll_cols = {r["name"] for r in conn.execute("PRAGMA table_info(polls)")}
        if "network_id" not in poll_cols:
            conn.execute("ALTER TABLE polls ADD COLUMN network_id TEXT")
        if "meta" not in poll_cols:
            conn.execute("ALTER TABLE polls ADD COLUMN meta TEXT")
        if primary_network_id:
            for table in ("devices", "device_history", "alerts", "network_devices", "polls"):
                conn.execute(
                    f"UPDATE {table} SET network_id = ? WHERE network_id IS NULL",
                    (primary_network_id,),
                )


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


TRACKED_FIELDS = ("ip", "vlan", "switch_serial", "switch_port", "status")


def upsert_device(conn: sqlite3.Connection, device: dict, now: str | None = None) -> list[tuple]:
    mac = device["mac"]
    now = now or _now()
    row = conn.execute("SELECT * FROM devices WHERE mac = ?", (mac,)).fetchone()

    if row is None:
        first_seen = device.get("first_seen") or now
        conn.execute(
            """INSERT INTO devices
               (mac, network_id, name, ip, vlan, switch_serial, switch_port, manufacturer,
                ssid, first_seen, last_seen, status, usage_sent, usage_recv, policy)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                mac,
                device.get("network_id"),
                device.get("name"),
                device.get("ip"),
                device.get("vlan"),
                device.get("switch_serial"),
                device.get("switch_port"),
                device.get("manufacturer"),
                device.get("ssid"),
                first_seen,
                now,
                "online",
                device.get("usage_sent"),
                device.get("usage_recv"),
                device.get("policy"),
            ),
        )
        return [("first_seen", None, first_seen)]

    changes = []
    updates = {}
    for field in ("name", "ip", "vlan", "switch_serial", "switch_port", "manufacturer", "ssid",
                  "usage_sent", "usage_recv", "policy"):
        new = device.get(field)
        if new != row[field]:
            updates[field] = new
            if field in TRACKED_FIELDS:
                changes.append((field, row[field], new))

    if row["status"] != "online":
        updates["status"] = "online"
        changes.append(("status", row["status"], "online"))

    updates["last_seen"] = now
    if updates:
        sets = ", ".join(f"{k} = ?" for k in updates)
        conn.execute(
            f"UPDATE devices SET {sets} WHERE mac = ?", (*updates.values(), mac)
        )
    return changes


def log_changes(conn: sqlite3.Connection, mac: str, changes: list[tuple],
                now: str | None = None, network_id: str | None = None) -> None:
    now = now or _now()
    conn.executemany(
        "INSERT INTO device_history (network_id, mac, field, old_value, new_value, changed_at) VALUES (?, ?, ?, ?, ?, ?)",
        [(network_id, mac, f, str(o), str(n), now) for f, o, n in changes],
    )


def mark_missing_offline(
    conn: sqlite3.Connection, seen_macs: set[str], network_id: str, now: str | None = None
) -> list[str]:
    if not seen_macs:
        return []
    placeholders = ",".join("?" * len(seen_macs))
    rows = conn.execute(
        f"SELECT mac FROM devices WHERE status = 'online' AND network_id = ? AND mac NOT IN ({placeholders})",
        (network_id, *seen_macs),
    ).fetchall()
    offline = [r["mac"] for r in rows]
    conn.executemany(
        "UPDATE devices SET status = 'offline' WHERE mac = ?",
        [(m,) for m in offline],
    )
    for m in offline:
        log_changes(conn, m, [("status", "online", "offline")], now=now, network_id=network_id)
    return offline


def add_alert(
    conn: sqlite3.Connection, alert_type: str, mac: str, message: str,
    now: str | None = None, network_id: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO alerts (network_id, alert_type, mac, message, created_at, acknowledged) VALUES (?, ?, ?, ?, ?, 0)",
        (network_id, alert_type, mac, message, now or _now()),
    )


def upsert_network_device(conn: sqlite3.Connection, d: dict, network_id: str, now: str | None = None) -> None:
    now = now or _now()
    row = conn.execute("SELECT * FROM network_devices WHERE serial = ?", (d["serial"],)).fetchone()
    fields = (d.get("name"), d.get("model"), d.get("mac"), d.get("lanIp"),
              d.get("firmware"), d.get("productType"), network_id)
    if row is None:
        conn.execute(
            """INSERT INTO network_devices
               (serial, name, model, mac, lan_ip, firmware, product_type, network_id, first_seen, last_seen)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (d["serial"], *fields, now, now),
        )
    else:
        conn.execute(
            """UPDATE network_devices SET name = ?, model = ?, mac = ?, lan_ip = ?,
               firmware = ?, product_type = ?, network_id = ?, last_seen = ? WHERE serial = ?""",
            (*fields, now, d["serial"]),
        )


def upsert_network(conn: sqlite3.Connection, network_id: str, name: str,
                   property_json: str | None = None) -> None:
    conn.execute(
        """INSERT INTO networks (network_id, name, property_json, last_poll) VALUES (?, ?, ?, ?)
           ON CONFLICT(network_id) DO UPDATE SET name = excluded.name,
             property_json = COALESCE(excluded.property_json, networks.property_json),
             last_poll = excluded.last_poll""",
        (network_id, name, property_json, _now()),
    )


def update_network_uplink(conn: sqlite3.Connection, network_id: str, uplink_json: str) -> None:
    conn.execute(
        "UPDATE networks SET uplink_json = ?, last_poll = ? WHERE network_id = ?",
        (uplink_json, _now(), network_id),
    )


def set_device_note(conn: sqlite3.Connection, mac: str, note: str, user: str) -> None:
    conn.execute(
        """INSERT INTO device_notes (mac, note, updated_at, updated_by) VALUES (?, ?, ?, ?)
           ON CONFLICT(mac) DO UPDATE SET note = excluded.note,
             updated_at = excluded.updated_at, updated_by = excluded.updated_by""",
        (mac, note, _now(), user),
    )


def record_poll(
    conn: sqlite3.Connection, online: int, offline: int, total: int,
    latency_ms: float | None, source: str = "api", polled_at: str | None = None,
    network_id: str | None = None, meta: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO polls (network_id, polled_at, online, offline, total, api_latency_ms, source, meta) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (network_id, polled_at or _now(), online, offline, total, latency_ms, source, meta),
    )


def add_user(conn: sqlite3.Connection, username: str, password_hash: str, role: str) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO users (username, password_hash, role, created_at) VALUES (?, ?, ?, ?)",
        (username, password_hash, role, _now()),
    )


def get_user_by_username(conn: sqlite3.Connection, username: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()


def get_user_by_id(conn: sqlite3.Connection, user_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()


def load_known_devices(path: str) -> set[str]:
    p = Path(path)
    if not p.exists():
        return set()
    return set(json.loads(p.read_text()))


def load_zones(path: str) -> dict:
    p = Path(path)
    if not p.exists():
        return {}
    return json.loads(p.read_text())
