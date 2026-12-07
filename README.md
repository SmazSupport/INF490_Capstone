# Property Network Operations Console

A web console that gives a property IT team one place to see what is on the network, where it
is connected, and what changed. It polls the Cisco Meraki Dashboard API, keeps an inventory and
change history in SQLite, and raises alerts for unknown or offline devices.

INF 490 Capstone, Fall 2026. Built by Mark Stevens (Stevens Networking Solution).

Client-specific configuration, credentials, and network data are not part of this repository.

## Features

- Device inventory: MAC, IP, VLAN, switch port, manufacturer, SSID, usage
- Segment health for Staff, PMS/POS, IoT/Voice, Infrastructure, and Guest VLANs
- Property map and switch port map
- Unknown-device alerts with an acknowledge and approve workflow (guest VLAN is exempt)
- Activity log of IP, VLAN, port, and status changes
- WAN uplink card, POS segment check, top talkers, Wi-Fi clients per access point
- Weekly property report and a full-screen NOC board
- Privacy mode that blurs MAC and IP addresses on screen and in CSV exports
- Login with admin and viewer roles

## Stack

Python, Flask, Flask-Login, SQLite, the Meraki Python SDK, and plain JavaScript (no build step).

```
Meraki Dashboard API  ->  main.py (poller)  ->  SQLite  ->  dashboard/app.py (console)
```

## Setup

```
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
```

Fill in `.env`:

| Setting | Purpose |
|---|---|
| `MERAKI_API_KEY` | Dashboard API key for the organization |
| `MERAKI_ORG_ID`, `MERAKI_NETWORK_ID` | Organization and network to monitor |
| `ORG_NAME` | Name shown in the console |
| `STAFF_VLAN`, `POS_VLAN`, `IOT_VLAN`, `INFRA_VLAN` | VLAN IDs for each business segment |
| `GUEST_VLAN`, `GUEST_SSID_PREFIX` | Guest segment, exempt from alerts |
| `ADMIN_*`, `VIEWER_*` | Accounts created on first run |

Optional, in `data/` (copy the `.example.json` files and edit):

- `known_devices.json`: approved MAC addresses, uppercase. Anything else on a business VLAN alerts.
- `zones.json`: which switch port or access point serves which area of the property.

## Run

```
python main.py            # poller
python dashboard/app.py   # console on http://localhost:5000
```

`python main.py --once` runs a single poll. Without Meraki credentials the poller exits and the
console opens with an empty inventory.

With Docker: `docker compose up -d --build`.

## Notes

- A read-only API key is enough for monitoring. Blocking a client from the console needs a key
  with write access.
- `.env`, the database, and the files in `data/` are gitignored.
- Run behind HTTPS and keep the console on the internal network.
