import argparse
import json
import logging
import sys
import time

from src import alerts, config, db, meraki_client

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("monitor")


def fetch_networks() -> list[dict]:
    try:
        nets = meraki_client.get_org_networks()
        if nets and not config.MULTI_PROPERTY:
            nets = [n for n in nets if n["id"] == config.MERAKI_NETWORK_ID]
        if nets:
            return nets
    except Exception:
        log.exception("Could not list org networks — polling the configured network only")
    return [{"id": config.MERAKI_NETWORK_ID, "name": "Property Network"}]


def fetch_clients(network_id: str) -> tuple[list[dict], float | None]:
    t0 = time.perf_counter()
    raw = meraki_client.get_clients(network_id)
    latency_ms = (time.perf_counter() - t0) * 1000
    return [meraki_client.normalize_client(c) for c in raw], latency_ms


def _segment_meta(clients: list[dict]) -> dict:
    segs: dict[str, int] = {}
    for c in clients:
        v = str(c.get("vlan") or "")
        segs[v] = segs.get(v, 0) + 1
    return segs


def poll_network(conn, network: dict) -> None:
    nid = network["id"]
    clients, latency_ms = fetch_clients(nid)
    devices_raw = meraki_client.get_network_devices(nid)
    try:
        uplink = meraki_client.get_uplink_statuses(nid)
    except Exception:
        log.warning("No uplink status for %s", nid)
        uplink = []
    log.info("Polled %s: %d clients (%.0f ms)", network.get("name", nid), len(clients), latency_ms or 0)

    db.upsert_network(
        conn, nid, network.get("name"),
        json.dumps({
            "name": network.get("name"),
            "tags": network.get("tags") or [],
            "timeZone": network.get("timeZone"),
        }),
    )
    db.update_network_uplink(conn, nid, json.dumps(uplink))

    seen = set()
    for c in clients:
        if not c.get("mac"):
            continue
        c["network_id"] = nid
        seen.add(c["mac"])
        changes = db.upsert_device(conn, c)
        if changes:
            db.log_changes(conn, c["mac"], changes, network_id=nid)
    offline = db.mark_missing_offline(conn, seen, nid)
    alerts.check_offline(conn, offline, nid)
    alerts.check_rogue_devices(conn, clients, nid)

    total = conn.execute(
        "SELECT COUNT(*) FROM devices WHERE network_id = ?", (nid,)
    ).fetchone()[0]
    online = conn.execute(
        "SELECT COUNT(*) FROM devices WHERE network_id = ? AND status = 'online'", (nid,)
    ).fetchone()[0]
    wan = next((u for u in uplink if u.get("interface") == "wan1"), {})
    meta = json.dumps({
        "segments": _segment_meta(clients),
        "uplink_ms": wan.get("latency"),
        "loss_pct": wan.get("loss"),
    })
    db.record_poll(conn, online, total - online, total, latency_ms,
                   network_id=nid, meta=meta)

    for d in devices_raw:
        db.upsert_network_device(conn, d, nid)


def poll_once() -> None:
    with db.get_conn() as conn:
        for network in fetch_networks():
            poll_network(conn, network)
        alerts.dispatch(conn)


def main() -> None:
    parser = argparse.ArgumentParser(description="Property network monitor")
    parser.add_argument("--once", action="store_true", help="run a single poll and exit")
    args = parser.parse_args()

    missing = config.validate()
    if missing:
        log.error("Missing env vars: %s — cannot poll", ", ".join(missing))
        sys.exit(1)
    db.init_db(config.MERAKI_NETWORK_ID)
    if args.once:
        poll_once()
        return

    log.info("Monitor started — polling every %ss", config.POLL_INTERVAL_SECONDS)
    while True:
        try:
            poll_once()
        except Exception:
            log.exception("Poll failed")
        time.sleep(config.POLL_INTERVAL_SECONDS)


if __name__ == "__main__":
    main()
