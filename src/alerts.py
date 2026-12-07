import requests
from sqlite3 import Connection

from . import config, db


def _is_guest(c: dict) -> bool:
    return str(c.get("vlan")) == config.GUEST_VLAN or (
        c.get("ssid") or ""
    ).startswith(config.GUEST_SSID_PREFIX)


def check_rogue_devices(conn: Connection, clients: list[dict], network_id: str) -> list[dict]:
    known = db.load_known_devices(config.KNOWN_DEVICES_FILE)
    open_rogues = {
        r["mac"]
        for r in conn.execute(
            "SELECT mac FROM alerts WHERE alert_type = 'rogue_device' AND acknowledged = 0 AND network_id = ?",
            (network_id,),
        )
    }
    rogue = []
    for c in clients:
        if _is_guest(c):
            continue
        if c["mac"] in known or c["mac"] in open_rogues:
            continue
        rogue.append(c)
        db.add_alert(
            conn,
            "rogue_device",
            c["mac"],
            f"Unknown device {c['mac']} ({c.get('manufacturer') or 'unknown mfr'}) "
            f"on VLAN {c.get('vlan')} port {c.get('switch_port') or 'wireless'}",
            network_id=network_id,
        )
    return rogue


def check_offline(conn: Connection, offline_macs: list[str], network_id: str) -> None:
    for mac in offline_macs:
        row = conn.execute(
            "SELECT vlan, ssid FROM devices WHERE mac = ?", (mac,)
        ).fetchone()
        if row and _is_guest({"vlan": row["vlan"], "ssid": row["ssid"]}):
            continue
        db.add_alert(conn, "offline", mac, f"Device {mac} went offline", network_id=network_id)


def dispatch(conn: Connection) -> None:
    if not config.ALERT_WEBHOOK_URL:
        return
    pending = conn.execute(
        "SELECT * FROM alerts WHERE acknowledged = 0"
    ).fetchall()
    for a in pending:
        try:
            requests.post(
                config.ALERT_WEBHOOK_URL,
                json={"type": a["alert_type"], "mac": a["mac"], "message": a["message"]},
                timeout=10,
            )
            conn.execute("UPDATE alerts SET acknowledged = 1 WHERE id = ?", (a["id"],))
        except requests.RequestException:
            break
