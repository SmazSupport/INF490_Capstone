import json
import logging
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from flask import Flask, jsonify, redirect, render_template, request, url_for
from flask_login import (
    LoginManager,
    UserMixin,
    current_user,
    login_required,
    login_user,
    logout_user,
)
from werkzeug.security import check_password_hash, generate_password_hash

from src import config, db, meraki_client

app = Flask(__name__)
app.config["SECRET_KEY"] = config.SECRET_KEY
app.config["TEMPLATES_AUTO_RELOAD"] = True
app.json.sort_keys = False

login_manager = LoginManager(app)
login_manager.login_view = "login"

log = logging.getLogger(__name__)

SEED_USERS = [
    (os.getenv("ADMIN_USERNAME", "admin"), os.getenv("ADMIN_PASSWORD", "change-me"), "admin"),
    (os.getenv("VIEWER_USERNAME", "viewer"), os.getenv("VIEWER_PASSWORD", "change-me"), "viewer"),
]


class User(UserMixin):
    def __init__(self, row):
        self.id = row["id"]
        self.username = row["username"]
        self.role = row["role"]


@login_manager.user_loader
def load_user(user_id):
    with db.get_conn() as conn:
        row = db.get_user_by_id(conn, int(user_id))
    return User(row) if row else None


def seed_users() -> None:
    with db.get_conn() as conn:
        for username, password, role in SEED_USERS:
            db.add_user(conn, username, generate_password_hash(password), role)


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        remember = bool(request.form.get("remember"))
        with db.get_conn() as conn:
            row = db.get_user_by_username(conn, username)
        if row and check_password_hash(row["password_hash"], password):
            login_user(User(row), remember=remember)
            return redirect(request.args.get("next") or url_for("index"))
        return render_template("login.html", error="Invalid username or password."), 401
    return render_template("login.html")


@app.route("/logout", methods=["POST"])
@login_required
def logout():
    logout_user()
    return redirect(url_for("login"))


def _zone_for(device: dict, zones: dict, names: dict) -> str | None:
    if device["mac"] in zones.get("mac_zones", {}):
        return zones["mac_zones"][device["mac"]]
    upstream = names.get(device["switch_serial"])
    if device["switch_port"]:
        return zones.get("port_zones", {}).get(upstream, {}).get(str(device["switch_port"]))
    return zones.get("ap_zones", {}).get(upstream)


_AP_CACHE: dict = {}

VLAN_ROLE = {vlan: role for role, (vlan, _) in config.SEGMENTS.items()}


def _role(vlan) -> str | None:
    return VLAN_ROLE.get(str(vlan))


def _segment_name(vlan) -> str:
    role = _role(vlan)
    return config.SEGMENTS[role][1] if role else (str(vlan) if vlan else "—")


def _segment_summary(devices: list[dict]) -> dict:
    summary = {
        role: {"name": name, "vlan": vlan, "online": 0, "total": 0}
        for role, (vlan, name) in config.SEGMENTS.items()
    }
    for d in devices:
        role = _role(d.get("vlan"))
        if role:
            summary[role]["total"] += 1
            if d["status"] == "online":
                summary[role]["online"] += 1
    return summary


def _infra_names() -> dict:
    with db.get_conn() as conn:
        rows = conn.execute("SELECT name, serial FROM network_devices").fetchall()
    return {r["serial"]: r["name"] for r in rows}


def _network() -> str:
    if not config.MULTI_PROPERTY:
        return config.MERAKI_NETWORK_ID
    return request.args.get("network") or config.MERAKI_NETWORK_ID


@app.context_processor
def _flags():
    return {
        "multi_property": config.MULTI_PROPERTY,
        "org_name": config.ORG_NAME,
        "segment_list": [
            {"role": role, "vlan": vlan, "name": name}
            for role, (vlan, name) in config.SEGMENTS.items()
        ],
    }


def _ap_load(devices: list[dict], nid: str) -> list[dict]:
    with db.get_conn() as conn:
        aps = conn.execute(
            "SELECT name, serial FROM network_devices WHERE product_type = 'wireless' AND network_id = ? ORDER BY name",
            (nid,),
        ).fetchall()
    counts: dict = {}
    for d in devices:
        if d["wireless"] and d["status"] == "online":
            counts[d["switch_serial"]] = counts.get(d["switch_serial"], 0) + 1
    return [{"name": a["name"], "clients": counts.get(a["serial"], 0)} for a in aps]


def _devices_with_zones(nid: str | None = None) -> list[dict]:
    nid = nid or _network()
    zones = db.load_zones(config.ZONES_FILE)
    with db.get_conn() as conn:
        rows = conn.execute(
            """SELECT d.*, n.note FROM devices d
               LEFT JOIN device_notes n ON n.mac = d.mac
               WHERE d.network_id = ? ORDER BY d.vlan, d.name, d.ip""",
            (nid,),
        ).fetchall()
    names = _infra_names()
    out = []
    for r in rows:
        d = dict(r)
        d["zone"] = _zone_for(d, zones, names)
        d["upstream"] = names.get(d["switch_serial"])
        d["wireless"] = d["switch_port"] is None
        d["segment"] = _segment_name(d.get("vlan"))
        d["role"] = _role(d.get("vlan"))
        out.append(d)
    return out


def _pci_status(devices: list[dict]) -> dict:
    known = db.load_known_devices(config.KNOWN_DEVICES_FILE)
    pos = [d for d in devices if str(d.get("vlan")) == config.SEGMENTS["pos"][0]]
    unapproved = [
        d for d in devices
        if str(d.get("vlan")) != config.GUEST_VLAN and d["mac"] not in known
    ]
    return {
        "devices": len(pos),
        "online": sum(1 for d in pos if d["status"] == "online"),
        "unapproved": len(unapproved),
        "compliant": not unapproved,
    }


@app.route("/")
@login_required
def index():
    nid = _network()
    devices = _devices_with_zones(nid)
    with db.get_conn() as conn:
        alert_rows = conn.execute(
            "SELECT * FROM alerts WHERE acknowledged = 0 AND network_id = ? ORDER BY created_at DESC LIMIT 25",
            (nid,),
        ).fetchall()
        changes = conn.execute(
            "SELECT * FROM device_history WHERE network_id = ? ORDER BY changed_at DESC LIMIT 10",
            (nid,),
        ).fetchall()
    online = sum(1 for d in devices if d["status"] == "online")
    vlans = sorted({d["vlan"] for d in devices if d["vlan"]})
    return render_template(
        "index.html",
        devices=devices,
        alerts=alert_rows,
        changes=changes,
        online_count=online,
        offline_count=len(devices) - online,
        online_pct=(online / len(devices) * 100) if devices else 0,
        vlans=vlans,
        segments=_segment_summary(devices),
        pci=_pci_status(devices),
        ap_load=_ap_load(devices, nid),
        network_id=nid,
    )


@app.route("/topology")
@login_required
def topology():
    return render_template("topology.html", network_id=_network())


@app.route("/ports")
@login_required
def ports():
    return render_template("ports.html", network_id=_network())


@app.route("/history")
@login_required
def history():
    nid = _network()
    with db.get_conn() as conn:
        changes = conn.execute(
            "SELECT * FROM device_history WHERE network_id = ? ORDER BY changed_at DESC LIMIT 100",
            (nid,),
        ).fetchall()
        alert_rows = conn.execute(
            "SELECT * FROM alerts WHERE network_id = ? ORDER BY created_at DESC LIMIT 100",
            (nid,),
        ).fetchall()
    return render_template("history.html", changes=changes, alerts=alert_rows, network_id=nid)


@app.route("/architecture")
@login_required
def architecture():
    return render_template("architecture.html", network_id=_network())


@app.route("/report")
@login_required
def report():
    nid = _network()
    days = 7
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    devices = _devices_with_zones(nid)
    with db.get_conn() as conn:
        net = conn.execute("SELECT * FROM networks WHERE network_id = ?", (nid,)).fetchone()
        polls = conn.execute(
            "SELECT * FROM polls WHERE network_id = ? AND polled_at >= ? ORDER BY id", (nid, since)
        ).fetchall()
        alerts = conn.execute(
            "SELECT * FROM alerts WHERE network_id = ? AND created_at >= ?", (nid, since)
        ).fetchall()
        infra = conn.execute(
            "SELECT * FROM network_devices WHERE network_id = ?", (nid,)
        ).fetchall()
    prop = json.loads(net["property_json"]) if net and net["property_json"] else {}
    uplink = json.loads(net["uplink_json"]) if net and net["uplink_json"] else []
    talkers = sorted(devices, key=lambda d: d.get("usage_recv") or 0, reverse=True)[:10]
    guest_peak = 0
    for p in polls:
        if p["meta"]:
            guest_peak = max(guest_peak, json.loads(p["meta"]).get("segments", {}).get(config.GUEST_VLAN) or 0)
    by_type: dict = {}
    for a in alerts:
        by_type[a["alert_type"]] = by_type.get(a["alert_type"], 0) + 1
    return render_template(
        "report.html",
        devices=devices,
        property=prop,
        network=dict(net) if net else {},
        uplink=uplink,
        polls_count=len(polls),
        online=sum(1 for d in devices if d["status"] == "online"),
        total=len(devices),
        guest_peak=guest_peak,
        guest_now=sum(1 for d in devices if str(d.get("vlan")) == config.GUEST_VLAN and d["status"] == "online"),
        ap_load=_ap_load(devices, nid),
        talkers=talkers,
        alerts_by_type=by_type,
        alerts=alerts[:20],
        infra=infra,
        segments=_segment_summary(devices),
        pci=_pci_status(devices),
        days=days,
        generated=datetime.now(timezone.utc).isoformat(),
    )


@app.route("/wallboard")
@login_required
def wallboard():
    return render_template("wallboard.html", network_id=_network())


@app.route("/api/devices")
@login_required
def api_devices():
    return jsonify(_devices_with_zones())


@app.route("/api/networks")
@login_required
def api_networks():
    with db.get_conn() as conn:
        rows = conn.execute("SELECT * FROM networks ORDER BY name").fetchall()
        if not config.MULTI_PROPERTY:
            rows = [r for r in rows if r["network_id"] == config.MERAKI_NETWORK_ID]
        counts = conn.execute(
            "SELECT network_id, COUNT(*) total, SUM(status='online') online FROM devices GROUP BY network_id"
        ).fetchall()
        alerts = conn.execute(
            "SELECT network_id, COUNT(*) n FROM alerts WHERE acknowledged = 0 GROUP BY network_id"
        ).fetchall()
    online_map = {r["network_id"]: dict(r) for r in counts}
    alert_map = {r["network_id"]: r["n"] for r in alerts}
    out = []
    for r in rows:
        prop = json.loads(r["property_json"]) if r["property_json"] else {}
        c = online_map.get(r["network_id"], {})
        out.append({
            "id": r["network_id"],
            "name": r["name"],
            "property": prop,
            "online": (c or {}).get("online") or 0,
            "total": (c or {}).get("total") or 0,
            "alerts": alert_map.get(r["network_id"], 0),
            "primary": r["network_id"] == config.MERAKI_NETWORK_ID,
        })
    return jsonify(out)


@app.route("/api/uplink")
@login_required
def api_uplink():
    nid = _network()
    since = (datetime.now(timezone.utc) - timedelta(hours=48)).isoformat()
    with db.get_conn() as conn:
        net = conn.execute("SELECT * FROM networks WHERE network_id = ?", (nid,)).fetchone()
        rows = conn.execute(
            "SELECT polled_at, meta FROM polls WHERE network_id = ? AND polled_at >= ? AND meta IS NOT NULL ORDER BY id",
            (nid, since),
        ).fetchall()
    series = []
    for p in rows:
        m = json.loads(p["meta"])
        if m.get("uplink_ms") is not None:
            series.append({"at": p["polled_at"], "ms": m["uplink_ms"]})
    statuses = json.loads(net["uplink_json"]) if net and net["uplink_json"] else []
    return jsonify({"statuses": statuses, "latency": series[-96:]})


@app.route("/api/summary")
@login_required
def api_summary():
    nid = _network()
    devices = _devices_with_zones(nid)
    with db.get_conn() as conn:
        last_poll = conn.execute(
            "SELECT * FROM polls WHERE network_id = ? ORDER BY id DESC LIMIT 1", (nid,)
        ).fetchone()
        unacked = conn.execute(
            "SELECT COUNT(*) FROM alerts WHERE acknowledged = 0 AND network_id = ?", (nid,)
        ).fetchone()[0]
        infra_rows = conn.execute(
            "SELECT product_type, COUNT(*) AS n FROM network_devices WHERE network_id = ? GROUP BY product_type",
            (nid,),
        ).fetchall()
        guest_peak_rows = conn.execute(
            "SELECT meta FROM polls WHERE network_id = ? AND polled_at >= ? AND meta IS NOT NULL",
            (nid, (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()),
        ).fetchall()
    by_status: dict = {}
    for d in devices:
        by_status[d["status"]] = by_status.get(d["status"], 0) + 1

    core = {"gateway": 0, "switch": 0, "ap": 0, "total": 0}
    for r in infra_rows:
        core["total"] += r["n"]
        if r["product_type"] == "appliance":
            core["gateway"] = r["n"]
        elif r["product_type"] == "switch":
            core["switch"] = r["n"]
        elif r["product_type"] == "wireless":
            core["ap"] = r["n"]

    guest_peak = 0
    for p in guest_peak_rows:
        guest_peak = max(guest_peak, json.loads(p["meta"]).get("segments", {}).get(config.GUEST_VLAN) or 0)
    guest_now = _segment_summary(devices)["guest"]["online"]

    return jsonify({
        "last_poll": dict(last_poll) if last_poll else None,
        "poll_interval": config.POLL_INTERVAL_SECONDS,
        "online": by_status.get("online", 0),
        "offline": by_status.get("offline", 0),
        "total": len(devices),
        "unacked_alerts": unacked,
        "segments": _segment_summary(devices),
        "core": core,
        "pci": _pci_status(devices),
        "guest_peak_24h": max(guest_peak, guest_now),
        "username": current_user.username,
        "role": current_user.role,
    })


@app.route("/api/presence")
@login_required
def api_presence():
    since = datetime.now(timezone.utc) - timedelta(hours=48)
    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT polled_at, online, total FROM polls WHERE network_id = ? AND polled_at >= ? ORDER BY id",
            (_network(), since.isoformat()),
        ).fetchall()
    return jsonify([dict(r) for r in rows])


@app.route("/api/switches")
@login_required
def api_switches():
    zones = db.load_zones(config.ZONES_FILE)
    nid = _network()
    with db.get_conn() as conn:
        switches = conn.execute(
            "SELECT * FROM network_devices WHERE product_type = 'switch' AND network_id = ? ORDER BY (name LIKE '%MDF%') DESC, name",
            (nid,),
        ).fetchall()
        clients = conn.execute(
            "SELECT mac, name, ip, vlan, switch_serial, switch_port, status FROM devices WHERE network_id = ?",
            (nid,),
        ).fetchall()
    out = []
    for sw in switches:
        port_count = 24
        model = sw["model"] or ""
        if "48" in model:
            port_count = 48
        occupancy = {str(c["switch_port"]): dict(c) for c in clients if c["switch_serial"] == sw["serial"] and c["switch_port"]}
        port_zones = zones.get("port_zones", {}).get(sw["name"], {})
        cabled = zones.get("infra_ports", {}).get(sw["name"], {})
        ports = []
        for n in range(1, port_count + 1):
            key = str(n)
            entry = {"n": n, "state": "empty", "zone": port_zones.get(key)}
            if key in occupancy:
                entry["state"] = "up" if occupancy[key]["status"] == "online" else "down"
                entry["device"] = occupancy[key]
            elif key in cabled:
                entry["state"] = "ap" if "-AP" in cabled[key] else "uplink"
                entry["label"] = cabled[key]
            ports.append(entry)
        out.append({
            "name": sw["name"], "serial": sw["serial"], "model": sw["model"], "ports": ports,
            "location": zones.get("switch_zones", {}).get(sw["name"], "IDF / Back Office"),
        })
    return jsonify(out)


@app.route("/api/network-devices")
@login_required
def api_network_devices():
    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM network_devices WHERE network_id = ? ORDER BY name", (_network(),)
        ).fetchall()
    zones = db.load_zones(config.ZONES_FILE)
    out = []
    for r in rows:
        d = dict(r)
        d["zone"] = zones.get("ap_zones", {}).get(d["name"]) or zones.get("switch_zones", {}).get(d["name"], "IDF / Back Office")
        out.append(d)
    return jsonify(out)


@app.route("/api/history/<mac>")
@login_required
def api_history(mac):
    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM device_history WHERE mac = ? ORDER BY changed_at DESC LIMIT 200",
            (mac,),
        ).fetchall()
    return jsonify([dict(r) for r in rows])


@app.route("/api/alerts")
@login_required
def api_alerts():
    unacked_only = request.args.get("unacked") == "1"
    sql = "SELECT * FROM alerts WHERE network_id = ?"
    if unacked_only:
        sql += " AND acknowledged = 0"
    sql += " ORDER BY created_at DESC LIMIT 100"
    with db.get_conn() as conn:
        rows = conn.execute(sql, (_network(),)).fetchall()
    return jsonify([dict(r) for r in rows])


@app.route("/api/alerts/<int:alert_id>/ack", methods=["POST"])
@login_required
def api_ack_alert(alert_id):
    with db.get_conn() as conn:
        conn.execute("UPDATE alerts SET acknowledged = 1 WHERE id = ?", (alert_id,))
    return jsonify({"ok": True})


@app.route("/api/alerts/ack-all", methods=["POST"])
@login_required
def api_ack_all():
    with db.get_conn() as conn:
        conn.execute("UPDATE alerts SET acknowledged = 1 WHERE acknowledged = 0")
    return jsonify({"ok": True})


@app.route("/api/whitelist", methods=["POST"])
@login_required
def api_whitelist():
    if current_user.role != "admin":
        return jsonify({"error": "admin role required"}), 403
    mac = (request.json or {}).get("mac")
    if not mac:
        return jsonify({"error": "mac required"}), 400
    path = Path(config.KNOWN_DEVICES_FILE)
    known = db.load_known_devices(config.KNOWN_DEVICES_FILE)
    if mac not in known:
        known.add(mac)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(sorted(known), indent=2) + "\n")
    with db.get_conn() as conn:
        conn.execute(
            "UPDATE alerts SET acknowledged = 1 WHERE mac = ? AND alert_type = 'rogue_device' AND acknowledged = 0",
            (mac,),
        )
    return jsonify({"ok": True, "mac": mac})


@app.route("/api/devices/<mac>/note", methods=["POST"])
@login_required
def api_set_note(mac):
    if current_user.role != "admin":
        return jsonify({"error": "admin role required"}), 403
    note = (request.json or {}).get("note", "").strip()
    with db.get_conn() as conn:
        db.set_device_note(conn, mac, note, current_user.username)
    return jsonify({"ok": True, "mac": mac, "note": note})


def _set_policy(network_id: str, mac: str, policy: str) -> bool:
    try:
        meraki_client.set_client_policy(network_id, mac, policy)
        return True
    except Exception:
        log.exception("Could not apply policy %s to %s", policy, mac)
        return False


@app.route("/api/devices/<mac>/<action>", methods=["POST"])
@login_required
def api_device_action(mac, action):
    if action not in ("block", "unblock"):
        return jsonify({"error": "unknown action"}), 404
    if current_user.role != "admin":
        return jsonify({"error": "admin role required"}), 403
    policy = "Blocked" if action == "block" else "Normal"
    ok = _set_policy(_network(), mac, policy)
    stored = "blocked" if action == "block" else None
    with db.get_conn() as conn:
        conn.execute("UPDATE devices SET policy = ? WHERE mac = ?", (stored, mac))
    if not ok:
        return jsonify({"ok": False, "error": "Meraki API rejected the policy change"}), 502
    return jsonify({"ok": True, "mac": mac, "policy": stored})


if __name__ == "__main__":
    db.init_db(config.MERAKI_NETWORK_ID)
    with db.get_conn() as conn:
        n_users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    if n_users == 0:
        seed_users()
    app.run(host="0.0.0.0", port=5000, debug=False)
