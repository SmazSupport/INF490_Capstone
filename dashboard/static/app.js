const $ = (sel, el = document) => el.querySelector(sel);
const $$ = (sel, el = document) => [...el.querySelectorAll(sel)];

const ROLE_COLORS = { staff: "#82b9d9", pos: "#bd93d1", iot: "#74c0ad", infra: "#dcb96d", guest: "#dc8baa" };
const roleColor = (role) => ROLE_COLORS[role] || "#d67d68";

function fmtTime(iso) {
  if (!iso) return "—";
  return iso.slice(0, 19).replace("T", " ");
}

function fmtKB(kb) {
  if (kb == null) return "—";
  if (kb >= 1048576) return `${(kb / 1048576).toFixed(1)} GB`;
  if (kb >= 1024) return `${(kb / 1024).toFixed(1)} MB`;
  return `${Math.round(kb)} KB`;
}

function esc(s) {
  const d = document.createElement("div");
  d.textContent = s ?? "";
  return d.innerHTML;
}

/* ---------- Property (portfolio) selection ---------- */

function currentNetwork() {
  const url = new URLSearchParams(window.location.search).get("network");
  if (url) return url;
  return localStorage.getItem("property") || "";
}

async function api(path, opts) {
  const nid = currentNetwork();
  if (nid && path.startsWith("/api/")) {
    path += (path.includes("?") ? "&" : "?") + "network=" + encodeURIComponent(nid);
  }
  const r = await fetch(path, opts);
  if (!r.ok) throw new Error(`${path}: ${r.status}`);
  return r.json();
}

function initPropertySelector() {
  const card = $("#prop-card"), menu = $("#prop-menu");
  if (!card || !menu) return;
  if (!card.dataset.multi) localStorage.removeItem("property");
  const stored = localStorage.getItem("property");
  const inUrl = new URLSearchParams(window.location.search).get("network");
  if (stored && !inUrl) {
    const q = new URLSearchParams(window.location.search);
    q.set("network", stored);
    window.location.search = q.toString();
    return;
  }
  api("/api/networks").then((nets) => {
    if (!nets.length) return;
    const cur = nets.find((n) => n.id === currentNetwork()) || nets.find((n) => n.primary) || nets[0];
    localStorage.setItem("property", cur.id);
    $$(".nav-item").forEach((a) => {
      const u = new URL(a.href, location.origin);
      u.searchParams.set("network", cur.id);
      a.href = u.pathname + u.search;
    });
    const short = cur.property?.name?.replace(/^GF /, "") || cur.name.split("—")[0].trim();
    $("#prop-name").textContent = short;
    $("#prop-meta").innerHTML = cur.property?.code ? `ID ${esc(cur.property.code)}` : "";
    const crumb = $("#crumb-prop");
    if (crumb) crumb.textContent = short;
    menu.innerHTML = nets.map((n) => {
      const nm = n.property?.name?.replace(/^GF /, "") || n.name;
      return `<button class="prop-menu-item ${n.id === cur.id ? "current" : ""}" data-nid="${n.id}">
        <span>${esc(nm)}</span>
        <span class="prop-menu-sub">${n.online}/${n.total} online${n.alerts ? ` · ${n.alerts} alerts` : ""}</span>
      </button>`;
    }).join("");
    menu.querySelectorAll(".prop-menu-item").forEach((b) => b.onclick = () => {
      localStorage.setItem("property", b.dataset.nid);
      const q = new URLSearchParams(window.location.search);
      q.set("network", b.dataset.nid);
      window.location.search = q.toString();
    });
  }).catch(() => {});
  $("#prop-switch").onclick = (e) => { e.stopPropagation(); menu.classList.toggle("open"); };
  document.addEventListener("click", () => menu.classList.remove("open"));
}

/* ---------- Status strip ---------- */

let summaryTimer = null;
function initStatusStrip() {
  const strip = $("#status-strip");
  if (!strip) return;
  const refresh = async () => {
    try {
      const s = await api("/api/summary");
      const lp = s.last_poll;
      const ago = lp ? Math.max(0, Math.round((Date.now() - new Date(lp.polled_at)) / 1000)) : null;
      const lat = lp && lp.api_latency_ms != null ? `${Math.round(lp.api_latency_ms)} ms` : "—";
      const seg = s.segments || {};
      const guest = seg.guest?.online ?? 0;
      const staff = seg.staff?.online ?? 0;
      const core = s.core || {};
      strip.innerHTML = `
        <span><span class="status-dot"></span><b>Network controller</b> connected · ${lat}</span>
        <span><b>Last sync</b> ${ago != null ? `${ago}s ago` : "—"}</span>
        <span><b>Guest Wi-Fi</b> <span class="live">${guest} connected</span></span>
        <span><b>Staff network</b> ${staff} devices online</span>
        <span><b>Devices</b> <span class="live">${s.online} online</span> / ${s.total}</span>
        <span><b>Core</b> ${core.gateway} gateway · ${core.switch} switch · ${core.ap} AP</span>`;
      const hs = $("#header-status");
      if (hs) {
        const n = s.unacked_alerts ?? 0;
        hs.innerHTML = n > 0
          ? `<span class="status-dot warn"></span>${n} alert${n === 1 ? "" : "s"} require attention`
          : `<span class="status-dot"></span>All systems operational`;
      }
    } catch { /* strip keeps last good values */ }
  };
  refresh();
  summaryTimer = setInterval(refresh, 10000);
}

/* ---------- Toasts + live alerts ---------- */

let seenAlertIds = new Set();
let toastTimer = null;

function toast(a) {
  const stack = $("#toast-stack");
  if (!stack) return;
  const el = document.createElement("div");
  el.className = `toast ${a.alert_type}`;
  el.innerHTML = `
    <span class="alert-badge ${a.alert_type}">${a.alert_type.replace("_", " ")}</span>
    <span class="grow">${esc(a.message)}</span>
    <button class="mini-btn green" title="Acknowledge">ACK</button>`;
  el.querySelector("button").onclick = async () => {
    await api(`/api/alerts/${a.id}/ack`, { method: "POST" });
    el.remove();
    refreshAlertUI();
  };
  stack.appendChild(el);
}

function refreshAlertUI() {
  if (typeof window.onAlertsChanged === "function") window.onAlertsChanged();
}

function initToasts() {
  if (!$("#toast-stack")) return;
  const poll = async () => {
    try {
      const alerts = await api("/api/alerts?unacked=1");
      let fresh = false;
      for (const a of alerts) {
        if (!seenAlertIds.has(a.id)) {
          seenAlertIds.add(a.id);
          fresh = true;
          toast(a);
        }
      }
      if (fresh) refreshAlertUI();
    } catch { /* ignore */ }
  };
  poll();
  toastTimer = setInterval(poll, 15000);
}

/* ---------- Device drawer ---------- */

let devicesCache = [];

async function openDrawer(mac) {
  const drawer = $("#drawer"), backdrop = $("#drawer-backdrop");
  if (!drawer) return;
  const dev = devicesCache.find((d) => d.mac === mac);
  if (!dev) return;

  drawer.classList.add("open");
  backdrop.classList.add("open");

  const known = await api("/api/devices").then((ds) => {
    devicesCache = ds;
    return devicesCache.find((d) => d.mac === mac);
  }).catch(() => dev);
  const d = known || dev;

  $("#drawer-title").innerHTML = `
    <span class="dot ${d.status}"></span>
    ${d.name ? esc(d.name) : '<span class="device-name unknown">Unknown Device</span>'}`;
  $("#drawer-meta").innerHTML = `
    <div class="meta-item"><div class="k">MAC Address</div><div class="v sensitive">${esc(d.mac)}</div></div>
    <div class="meta-item"><div class="k">IP Address</div><div class="v sensitive">${esc(d.ip) || "—"}</div></div>
    <div class="meta-item"><div class="k">VLAN</div><div class="v">${esc(d.vlan) || "—"}</div></div>
    <div class="meta-item"><div class="k">Connection</div><div class="v">${d.wireless ? `Wireless (${esc(d.ssid) || "SSID"})${d.upstream ? " · " + esc(d.upstream) : ""}` : `${d.upstream ? esc(d.upstream) + " · " : ""}Port ${esc(d.switch_port)}`}</div></div>
    <div class="meta-item"><div class="k">Manufacturer</div><div class="v">${esc(d.manufacturer) || "Unknown"}</div></div>
    <div class="meta-item"><div class="k">Zone</div><div class="v">${esc(d.zone) || "Unmapped"}</div></div>
    <div class="meta-item"><div class="k">First Seen</div><div class="v">${fmtTime(d.first_seen)}</div></div>
    <div class="meta-item"><div class="k">Last Seen</div><div class="v">${fmtTime(d.last_seen)}</div></div>
    <div class="meta-item"><div class="k">Usage (last window)</div><div class="v">↓ ${fmtKB(d.usage_recv)} · ↑ ${fmtKB(d.usage_sent)}</div></div>
    <div class="meta-item"><div class="k">Policy</div><div class="v">${d.policy === "blocked" ? '<span class="policy-blocked">Blocked</span>' : "Normal"}</div></div>`;

  const noteEl = $("#drawer-note");
  if (noteEl) {
    noteEl.value = d.note || "";
    noteEl.dataset.mac = d.mac;
    const saved = $("#drawer-note-saved");
    if (saved) saved.textContent = d.note ? "Saved" : "";
  }

  const hist = await api(`/api/history/${encodeURIComponent(mac)}`).catch(() => []);
  const alerts = await api("/api/alerts").catch(() => []);
  const devAlerts = alerts.filter((a) => a.mac === mac).slice(0, 6);
  $("#drawer-history").innerHTML = hist.length
    ? hist.map((h) => `
        <div class="timeline-item">
          <span class="t">${fmtTime(h.changed_at)}</span>
          <span><span class="field-badge">${esc(h.field)}</span>
            <span class="change-old ${h.field === "ip" ? "sensitive" : ""}">${esc(h.old_value)}</span>
            <span class="change-arrow">→</span>
            <span class="change-new ${h.field === "ip" ? "sensitive" : ""}">${esc(h.new_value)}</span></span>
        </div>`).join("")
    : '<div class="section-desc">No recorded changes.</div>';

  $("#drawer-alerts").innerHTML = devAlerts.length
    ? devAlerts.map((a) => `
        <div class="timeline-item">
          <span class="t">${fmtTime(a.created_at)}</span>
          <span class="sensitive">${esc(a.message)}</span> ${a.acknowledged ? '<span class="field-badge">ack</span>' : ""}
        </div>`).join("")
    : '<div class="section-desc">No alerts for this device.</div>';

  const wl = $("#drawer-whitelist");
  wl.style.display = d.status === "online" ? "" : "none";
  wl.onclick = async () => {
    await api("/api/whitelist", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ mac }),
    });
    closeDrawer();
    refreshAlertUI();
  };

  const blk = $("#drawer-block");
  if (blk) {
    const blocked = d.policy === "blocked";
    blk.style.display = window.isAdmin ? "" : "none";
    blk.textContent = blocked ? "Unblock device" : "Block device";
    blk.classList.toggle("danger", !blocked);
    blk.onclick = async () => {
      blk.disabled = true;
      try {
        await api(`/api/devices/${encodeURIComponent(mac)}/${blocked ? "unblock" : "block"}`, { method: "POST" });
        openDrawer(mac);
      } finally {
        blk.disabled = false;
      }
    };
  }

  const noteBtn = $("#drawer-note-save");
  if (noteBtn) {
    noteBtn.style.display = window.isAdmin ? "" : "none";
    noteBtn.onclick = async () => {
      const note = $("#drawer-note").value;
      await api(`/api/devices/${encodeURIComponent(mac)}/note`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ note }),
      });
      const saved = $("#drawer-note-saved");
      if (saved) { saved.textContent = "Saved ✓"; setTimeout(() => (saved.textContent = ""), 2000); }
    };
  }
}

function closeDrawer() {
  $("#drawer")?.classList.remove("open");
  $("#drawer-backdrop")?.classList.remove("open");
}

function initDrawer() {
  const backdrop = $("#drawer-backdrop");
  if (!backdrop) return;
  backdrop.onclick = closeDrawer;
  $("#drawer-close").onclick = closeDrawer;
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") closeDrawer();
    if (e.key === "/" && !/INPUT|TEXTAREA/.test(document.activeElement.tagName)) {
      const search = $("#search-input");
      if (search) { e.preventDefault(); search.focus(); }
    }
  });
}

/* ---------- Actions used by multiple pages ---------- */

async function ackAlert(id, el) {
  await api(`/api/alerts/${id}/ack`, { method: "POST" });
  el?.closest(".alert-card, .toast")?.remove();
  refreshAlertUI();
}

async function ackAll(el) {
  await api("/api/alerts/ack-all", { method: "POST" });
  $$(".alert-card").forEach((a) => a.remove());
  refreshAlertUI();
}

async function whitelistDevice(mac, el) {
  await api("/api/whitelist", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ mac }),
  });
  el?.closest(".alert-card, .toast")?.remove();
  refreshAlertUI();
}

/* ---------- Privacy (redact) mode ---------- */

const PRIVACY_KEY = "privacy";

function initPrivacyToggle() {
  const btn = $("#privacy-toggle");
  if (!btn) return;

  const apply = (on) => {
    document.body.classList.toggle("privacy", on);
    btn.classList.toggle("on", on);
    const label = $("#privacy-label");
    if (label) label.textContent = on ? "Data redacted" : "Redact data";
    try { localStorage.setItem(PRIVACY_KEY, on ? "1" : "0"); } catch { /* ignore */ }
    if (typeof window.drawTopology === "function") window.drawTopology();
    if (typeof window.drawPorts === "function") window.drawPorts();
  };

  let on = false;
  try { on = localStorage.getItem(PRIVACY_KEY) === "1"; } catch { /* ignore */ }
  apply(on);

  btn.addEventListener("click", () => {
    apply(!document.body.classList.contains("privacy"));
  });
}

/* ---------- CSV export ---------- */

function exportCSV(rows, filename) {
  if (!rows.length) return;
  const redact = document.body.classList.contains("privacy");
  const keys = Object.keys(rows[0]);
  const csv = [
    keys.join(","),
    ...rows.map((r) => keys.map((k) => {
      let v = String(r[k] ?? "");
      if (redact && (k === "mac" || k === "ip")) v = "redacted";
      return `"${v.replace(/"/g, '""')}"`;
    }).join(",")),
  ].join("\n");
  const blob = new Blob([csv], { type: "text/csv" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = filename;
  a.click();
  URL.revokeObjectURL(a.href);
}

/* ---------- Boot ---------- */

document.addEventListener("DOMContentLoaded", () => {
  initPropertySelector();
  initDrawer();
  initToasts();
  initStatusStrip();
  initPrivacyToggle();
});

function shortName(n) { return (n || "").replace(/^[A-Z]{3,6}\d*-(?=[A-Z0-9]+-)/, ""); }
