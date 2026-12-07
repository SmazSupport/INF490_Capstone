from datetime import datetime, timezone

import meraki

from . import config

PRODUCT_TYPES = {"MX": "appliance", "Z": "appliance", "MS": "switch", "C9": "switch",
                 "MR": "wireless", "CW": "wireless", "MG": "cellularGateway"}


def _dashboard() -> meraki.DashboardAPI:
    return meraki.DashboardAPI(
        api_key=config.MERAKI_API_KEY,
        base_url=config.MERAKI_BASE_URL,
        suppress_logging=True,
    )


def get_org_networks() -> list[dict]:
    dash = _dashboard()
    return dash.organizations.getOrganizationNetworks(config.MERAKI_ORG_ID, total_pages="all")


def get_clients(network_id: str | None = None) -> list[dict]:
    dash = _dashboard()
    return dash.networks.getNetworkClients(
        network_id or config.MERAKI_NETWORK_ID,
        timespan=config.POLL_INTERVAL_SECONDS * 2,
        perPage=1000,
        total_pages="all",
    )


def _product_type(model: str) -> str | None:
    for prefix, kind in PRODUCT_TYPES.items():
        if (model or "").upper().startswith(prefix):
            return kind
    return None


def get_network_devices(network_id: str | None = None) -> list[dict]:
    dash = _dashboard()
    devices = dash.networks.getNetworkDevices(network_id or config.MERAKI_NETWORK_ID)
    for d in devices:
        d["productType"] = d.get("productType") or _product_type(d.get("model"))
        d["name"] = d.get("name") or d.get("serial")
    return devices


def get_uplink_statuses(network_id: str) -> list[dict]:
    dash = _dashboard()
    rows = dash.appliance.getOrganizationApplianceUplinkStatuses(
        config.MERAKI_ORG_ID, networkIds=[network_id], total_pages="all"
    )
    uplinks = []
    serials = set()
    for row in rows:
        serials.add(row.get("serial"))
        for u in row.get("uplinks", []):
            uplinks.append({
                "interface": u.get("interface"),
                "status": u.get("status"),
                "publicIp": u.get("publicIp"),
                "serial": row.get("serial"),
                "latency": None,
                "loss": None,
            })

    try:
        stats = dash.organizations.getOrganizationDevicesUplinksLossAndLatency(
            config.MERAKI_ORG_ID, timespan=300
        )
    except meraki.APIError:
        stats = []
    for s in stats:
        if s.get("serial") not in serials:
            continue
        series = [p for p in s.get("timeSeries", []) if p.get("latencyMs") is not None]
        if not series:
            continue
        for u in uplinks:
            if u["serial"] == s["serial"] and u["interface"] == s.get("uplink"):
                u["latency"] = round(series[-1]["latencyMs"], 1)
                u["loss"] = series[-1].get("lossPercent")
    return sorted(uplinks, key=lambda u: u["interface"] != "wan1")


def get_vlans() -> list[dict]:
    dash = _dashboard()
    return dash.appliance.getNetworkApplianceVlans(config.MERAKI_NETWORK_ID)


def set_client_policy(network_id: str, mac: str, policy: str) -> None:
    dash = _dashboard()
    dash.networks.updateNetworkClientPolicy(network_id, mac, devicePolicy=policy)


def normalize_client(raw: dict) -> dict:
    first_seen = raw.get("firstSeen")
    if isinstance(first_seen, (int, float)):
        first_seen = datetime.fromtimestamp(first_seen, tz=timezone.utc).isoformat()
    return {
        "mac": (raw.get("mac") or "").upper() or None,
        "name": raw.get("description") or raw.get("dhcpHostname"),
        "ip": raw.get("ip"),
        "vlan": str(raw.get("vlan")) if raw.get("vlan") not in (None, "") else None,
        "switch_serial": raw.get("recentDeviceSerial"),
        "switch_port": str(raw.get("switchport")) if raw.get("switchport") else None,
        "manufacturer": raw.get("manufacturer"),
        "ssid": raw.get("ssid"),
        "first_seen": first_seen,
        "usage_sent": (raw.get("usage") or {}).get("sent"),
        "usage_recv": (raw.get("usage") or {}).get("recv"),
        "policy": raw.get("policy"),
    }
