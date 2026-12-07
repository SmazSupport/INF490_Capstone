import os
from dotenv import load_dotenv

load_dotenv()

MERAKI_API_KEY = os.getenv("MERAKI_API_KEY")
MERAKI_ORG_ID = os.getenv("MERAKI_ORG_ID")
MERAKI_NETWORK_ID = os.getenv("MERAKI_NETWORK_ID")
MERAKI_BASE_URL = os.getenv("MERAKI_BASE_URL", "https://api.meraki.com/api/v1")

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///data/monitoring.db")
POLL_INTERVAL_SECONDS = int(os.getenv("POLL_INTERVAL_SECONDS", "300"))
ALERT_WEBHOOK_URL = os.getenv("ALERT_WEBHOOK_URL", "")

SECRET_KEY = os.getenv("SECRET_KEY", "dev-secret-change-me")
ORG_NAME = os.getenv("ORG_NAME", "Property Operations")

KNOWN_DEVICES_FILE = os.getenv("KNOWN_DEVICES_FILE", "data/known_devices.json")
ZONES_FILE = os.getenv("ZONES_FILE", "data/zones.json")

GUEST_VLAN = os.getenv("GUEST_VLAN", "50")
GUEST_SSID_PREFIX = os.getenv("GUEST_SSID_PREFIX", "Guest")

SEGMENTS = {
    "staff": (os.getenv("STAFF_VLAN", "10"), "Staff"),
    "pos": (os.getenv("POS_VLAN", "20"), "PMS / POS"),
    "iot": (os.getenv("IOT_VLAN", "30"), "IoT / Voice"),
    "infra": (os.getenv("INFRA_VLAN", "40"), "Infrastructure"),
    "guest": (GUEST_VLAN, "Guest"),
}

MULTI_PROPERTY = os.getenv("MULTI_PROPERTY", "").lower() in ("1", "true", "yes")

_PLACEHOLDERS = {
    "", "your_api_key_here", "your_org_id_here", "your_network_id_here", "change-me",
}


def validate() -> list[str]:
    return [
        name
        for name, val in (
            ("MERAKI_API_KEY", MERAKI_API_KEY),
            ("MERAKI_ORG_ID", MERAKI_ORG_ID),
            ("MERAKI_NETWORK_ID", MERAKI_NETWORK_ID),
        )
        if (val or "") in _PLACEHOLDERS
    ]
