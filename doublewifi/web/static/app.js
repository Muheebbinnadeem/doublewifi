/* DoubleWiFi Dashboard Client */

const PALETTE = ["#38bdf8", "#34d399", "#a78bfa", "#fb923c", "#f472b6", "#facc15"];

let latestState = null;
let selectedWifiIface = null;
let selectedSsid = null;

function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function fmtMbps(bps) {
  return ((bps || 0) * 8 / 1_000_000).toFixed(2);
}

function fmtBytes(bytes) {
  const b = Number(bytes || 0);
  if (b < 1024) return `${b} B`;
  if (b < 1024 * 1024) return `${(b / 1024).toFixed(1)} KB`;
  if (b < 1024 * 1024 * 1024) return `${(b / (1024 * 1024)).toFixed(2)} MB`;
  return `${(b / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

function showToast(msg, type = "info") {
  const box = document.getElementById("toast-container");
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = msg;
  box.appendChild(el);
  setTimeout(() => el.remove(), 4500);
}

async function apiPost(url, body = {}) {
  const res = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.message || data.error || `HTTP ${res.status}`);
  }
  return data;
}

/* ---------- Tabs ---------- */
document.querySelectorAll(".tab").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((t) => t.classList.remove("active"));
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
    btn.classList.add("active");
    document.getElementById(`tab-${btn.dataset.tab}`).classList.add("active");
    if (btn.dataset.tab === "dashboard") drawChart();
  });
});

/* ---------- Header & Global Controls ---------- */
document.getElementById("btn-toggle-proxy").addEventListener("click", async () => {
  if (!latestState) return;
  const next = !latestState.config.proxy_enabled;
  try {
    const res = await apiPost("/api/config", { proxy_enabled: next });
    applyState(res.state);
    showToast(next ? "Combiner proxy started." : "Combiner proxy paused.", "success");
  } catch (e) {
    showToast(e.message, "error");
  }
});

document.getElementById("btn-system-proxy").addEventListener("click", async () => {
  const cur = Boolean(latestState?.diagnostics?.system_proxy_enabled);
  try {
    const res = await apiPost("/api/os/system-proxy", { enable: !cur });
    showToast(res.message || "Updated system proxy.", "success");
    const state = await (await fetch("/api/state")).json();
    applyState(state);
  } catch (e) {
    showToast(e.message, "error");
  }
});

document.getElementById("btn-launch-browser").addEventListener("click", async () => {
  try {
    const res = await apiPost("/api/os/launch-browser", {});
    showToast(res.message || "Launched browser.", "success");
  } catch (e) {
    showToast(e.message, "error");
  }
});

document.getElementById("strategy-select").addEventListener("change", async (e) => {
  try {
    const res = await apiPost("/api/config", { strategy: e.target.value });
    applyState(res.state);
    showToast(`Strategy: ${e.target.value.replace(/_/g, " ")}`, "success");
  } catch (err) {
    showToast(err.message, "error");
  }
});

document.getElementById("auto-failover-chk").addEventListener("change", async (e) => {
  try {
    const res = await apiPost("/api/config", { auto_failover: e.target.checked });
    applyState(res.state);
  } catch (err) {
    showToast(err.message, "error");
  }
});

document.getElementById("btn-refresh-ifaces").addEventListener("click", async () => {
  try {
    const res = await apiPost("/api/interfaces/refresh");
    applyState(res.state);
    showToast("Refreshed network adapters.", "success");
  } catch (err) {
    showToast(err.message, "error");
  }
});

/* ---------- Interface Actions ---------- */
async function setInterfaceRole(id, role) {
  try {
    await apiPost("/api/interfaces/update", { id, role });
    const state = await (await fetch("/api/state")).json();
    applyState(state);
  } catch (e) {
    showToast(e.message, "error");
  }
}

async function setInterfaceWeight(id, weight) {
  try {
    await apiPost("/api/interfaces/update", { id, weight: Number(weight) });
  } catch (e) {
    showToast(e.message, "error");
  }
}

async function disconnectWifi(id) {
  try {
    const res = await apiPost("/api/wifi/disconnect", { iface_id: id });
    showToast(res.message, "success");
    const state = await (await fetch("/api/state")).json();
    applyState(state);
  } catch (e) {
    showToast(e.message, "error");
  }
}

/* ---------- Wi-Fi Modal ---------- */
function openWifiModal(ifaceId) {
  selectedWifiIface = ifaceId;
  selectedSsid = null;
  document.getElementById("wifi-modal-sub").textContent = `Adapter: ${ifaceId}`;
  document.getElementById("wifi-connect-form").classList.add("hidden");
  document.getElementById("wifi-password").value = "";
  document.getElementById("wifi-modal").classList.remove("hidden");
  scanWifiNetworks(ifaceId);
}

function closeWifiModal() {
  document.getElementById("wifi-modal").classList.add("hidden");
}

async function scanWifiNetworks(ifaceId) {
  const list = document.getElementById("wifi-networks-list");
  list.innerHTML = `<div class="panel-sub">Scanning Wi-Fi networks on ${esc(ifaceId)}...</div>`;
  try {
    const res = await fetch(`/api/wifi/scan?iface=${encodeURIComponent(ifaceId)}`);
    const data = await res.json();
    const nets = data.networks || [];
    if (!nets.length) {
      list.innerHTML = `<div class="panel-sub">No Wi-Fi networks found on ${esc(ifaceId)}.</div>`;
      return;
    }
    list.innerHTML = "";
    nets.forEach((n) => {
      const row = document.createElement("div");
      row.className = "wifi-item";
      row.innerHTML = `
        <div>
          <strong>${esc(n.ssid)}</strong> ${n.in_use ? '<span class="pill pill-green">Connected</span>' : ""}
          <div class="panel-sub">${esc(n.band || "Wi-Fi")} • ${esc(n.security || "Open")}</div>
        </div>
        <div class="pill pill-outline">${Number(n.signal_percent || 0)}%</div>
      `;
      row.addEventListener("click", () => {
        document.querySelectorAll(".wifi-item").forEach((x) => x.classList.remove("selected"));
        row.classList.add("selected");
        selectedSsid = n.ssid;
        document.getElementById("selected-ssid-label").textContent = n.ssid;
        document.getElementById("wifi-connect-form").classList.remove("hidden");
        document.getElementById("wifi-password").focus();
      });
      list.appendChild(row);
    });
  } catch (e) {
    list.innerHTML = `<div class="panel-sub">Scan failed: ${esc(e.message)}</div>`;
  }
}

document.getElementById("btn-close-wifi-modal").addEventListener("click", closeWifiModal);
document.getElementById("wifi-modal-backdrop").addEventListener("click", closeWifiModal);
document.getElementById("btn-cancel-connect").addEventListener("click", () => {
  document.getElementById("wifi-connect-form").classList.add("hidden");
});
document.getElementById("btn-rescan-wifi").addEventListener("click", () => {
  if (selectedWifiIface) scanWifiNetworks(selectedWifiIface);
});

document.getElementById("wifi-connect-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!selectedWifiIface || !selectedSsid) return;
  const btn = document.getElementById("btn-submit-wifi");
  btn.disabled = true;
  btn.textContent = "Connecting...";
  try {
    const pw = document.getElementById("wifi-password").value;
    const res = await apiPost("/api/wifi/connect", {
      iface_id: selectedWifiIface,
      ssid: selectedSsid,
      password: pw || null,
    });
    showToast(res.message, "success");
    closeWifiModal();
    const state = await (await fetch("/api/state")).json();
    applyState(state);
  } catch (err) {
    showToast(err.message, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = "Connect";
  }
});

/* ---------- Turbo Downloader ---------- */
document.getElementById("download-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const url = document.getElementById("dl-url").value.trim();
  const threads = Number(document.getElementById("dl-threads").value);
  const save_dir = document.getElementById("dl-dir").value.trim() || null;
  try {
    const res = await apiPost("/api/downloads/start", { url, threads, save_dir });
    showToast(`Started turbo download: ${res.task.filename}`, "success");
    document.getElementById("dl-url").value = "";
  } catch (err) {
    showToast(err.message, "error");
  }
});

async function cancelDownload(id) {
  try {
    await apiPost("/api/downloads/cancel", { id });
    showToast("Download cancelled.");
  } catch (err) {
    showToast(err.message, "error");
  }
}

/* ---------- Speed Test ---------- */
document.getElementById("btn-run-speedtest").addEventListener("click", async () => {
  const url = document.getElementById("speedtest-url").value.trim() || null;
  try {
    await apiPost("/api/speedtest/start", { url, duration_sec: 5 });
    showToast("Multi-WAN Speed Test started!", "success");
  } catch (err) {
    showToast(err.message, "error");
  }
});

/* ---------- Rendering ---------- */
let _lastSystemSig = "";

function renderInterfaces(state) {
  const grid = document.getElementById("interfaces-grid");
  const ifaces = state.interfaces || [];

  if (!ifaces.length) {
    grid.innerHTML = `<div class="panel">No network adapters detected.</div>`;
    return;
  }

  const existingIds = Array.from(grid.children).map((el) => el.dataset.ifaceId);
  const nextIds = ifaces.map((i) => i.id);
  const structureSame =
    existingIds.length === nextIds.length &&
    existingIds.every((id, idx) => id === nextIds[idx]);

  if (!structureSame) {
    grid.innerHTML = "";
    ifaces.forEach((iface, idx) => {
      const color = PALETTE[idx % PALETTE.length];
      const icon =
        iface.iface_type === "wifi"
          ? "📶"
          : iface.iface_type === "ethernet"
            ? "🔌"
            : iface.iface_type === "usb_tether"
              ? "📱"
              : "🌐";

      const card = document.createElement("div");
      card.dataset.ifaceId = iface.id;
      card.className = "iface-card";
      card.innerHTML = `
        <div class="iface-top">
          <div class="iface-title">
            <div class="iface-icon" style="border-color:${color}55;color:${color}">${icon}</div>
            <div>
              <div class="iface-name" data-field="name"></div>
              <div class="iface-meta" data-field="meta"></div>
            </div>
          </div>
          <div style="display:flex;flex-direction:column;align-items:flex-end;gap:4px" data-field="badges"></div>
        </div>

        <div class="iface-stats-grid">
          <div>
            <div class="stat-cell-label">Down / Up</div>
            <div class="stat-cell-val" style="color:${color}" data-field="speed"></div>
          </div>
          <div>
            <div class="stat-cell-label">Proxy Routed</div>
            <div class="stat-cell-val" data-field="proxyBytes"></div>
          </div>
          <div>
            <div class="stat-cell-label">Active / Signal</div>
            <div class="stat-cell-val" data-field="conns"></div>
          </div>
        </div>

        <div class="role-group">
          <button class="role-btn" data-role="active">Active</button>
          <button class="role-btn" data-role="backup">Backup</button>
          <button class="role-btn" data-role="disabled">Disabled</button>
        </div>

        <div class="weight-row">
          <span>Weight</span>
          <input class="weight-slider" type="range" min="1" max="10" value="${iface.weight}" />
          <strong class="weight-val">${iface.weight}</strong>
        </div>

        <div class="iface-actions">
          ${
            iface.iface_type === "wifi"
              ? `<button class="btn btn-secondary btn-sm btn-scan-wifi">Scan &amp; Connect Wi-Fi</button>
                 <button class="btn btn-danger btn-sm btn-disc-wifi hidden">Disconnect</button>`
              : ""
          }
        </div>
      `;

      card.querySelectorAll(".role-btn").forEach((b) => {
        b.addEventListener("click", () => setInterfaceRole(iface.id, b.dataset.role));
      });

      const slider = card.querySelector(".weight-slider");
      const wVal = card.querySelector(".weight-val");
      slider.addEventListener("input", () => {
        wVal.textContent = slider.value;
      });
      slider.addEventListener("change", () => {
        setInterfaceWeight(iface.id, slider.value);
      });

      const scanBtn = card.querySelector(".btn-scan-wifi");
      if (scanBtn) scanBtn.addEventListener("click", () => openWifiModal(iface.id));
      const discBtn = card.querySelector(".btn-disc-wifi");
      if (discBtn) discBtn.addEventListener("click", () => disconnectWifi(iface.id));

      grid.appendChild(card);
    });
  }

  // Update card fields in-place without destroying buttons/sliders
  ifaces.forEach((iface, idx) => {
    const card = grid.children[idx];
    if (!card) return;
    card.className = `iface-card ${iface.is_routable && iface.role !== "disabled" ? "active-link" : "offline-link"}`;
    card.querySelector('[data-field="name"]').textContent = iface.display_name;
    card.querySelector('[data-field="meta"]').textContent =
      `${iface.iface_type.toUpperCase()} • IP: ${iface.ipv4 || "--"} • GW: ${iface.gateway || "--"}`;

    const statusBadge = !iface.is_routable
      ? `<span class="pill pill-muted">Disconnected</span>`
      : iface.has_internet
        ? `<span class="pill pill-green">Online${iface.latency_ms != null ? ` • ${iface.latency_ms}ms` : ""}</span>`
        : `<span class="pill pill-amber">Local IP (${esc(iface.ipv4)})</span>`;

    const policyBadge =
      state.diagnostics?.os_name === "Linux" && iface.is_routable
        ? iface.policy_routed
          ? `<span class="pill pill-outline">Policy Routed</span>`
          : `<span class="pill pill-amber">Needs Policy Route</span>`
        : "";

    card.querySelector('[data-field="badges"]').innerHTML = `${statusBadge}${policyBadge}`;
    card.querySelector('[data-field="speed"]').textContent =
      `${fmtMbps(iface.rx_bps)} / ${fmtMbps(iface.tx_bps)} Mbps`;
    card.querySelector('[data-field="proxyBytes"]').textContent =
      fmtBytes((iface.proxy_rx_total || 0) + (iface.proxy_tx_total || 0));
    card.querySelector('[data-field="conns"]').textContent =
      `${iface.active_connections || 0} conns${iface.signal_percent != null ? ` • ${iface.signal_percent}%` : ""}`;

    card.querySelectorAll(".role-btn").forEach((b) => {
      b.className = `role-btn ${iface.role === b.dataset.role ? `selected-${b.dataset.role}` : ""}`;
    });

    const slider = card.querySelector(".weight-slider");
    if (document.activeElement !== slider) {
      slider.value = iface.weight;
      card.querySelector(".weight-val").textContent = iface.weight;
    }

    const discBtn = card.querySelector(".btn-disc-wifi");
    if (discBtn) {
      discBtn.classList.toggle("hidden", !iface.ssid);
    }
  });
}

let _lastBannerSig = "";

function renderBanner(state) {
  const banner = document.getElementById("diagnostics-banner");
  const diag = state.diagnostics;
  if (!diag || (!diag.notes?.length && diag.policy_routing_ready)) {
    _lastBannerSig = "";
    banner.classList.add("hidden");
    return;
  }

  const notes = diag.notes || [];
  if (!notes.length) {
    _lastBannerSig = "";
    banner.classList.add("hidden");
    return;
  }

  const sig = `${diag.os_name}|${diag.policy_routing_ready}|${diag.windows_minimize_connections_blocking}|${notes.join(";")}`;
  if (sig === _lastBannerSig) return;
  _lastBannerSig = sig;

  let actionBtnHtml = "";
  if (diag.os_name === "Linux" && !diag.policy_routing_ready) {
    actionBtnHtml = `<button class="btn btn-primary btn-sm" id="banner-policy-btn">Apply Multi-WAN Policy Routing</button>`;
  } else if (diag.os_name === "Windows" && diag.windows_minimize_connections_blocking) {
    actionBtnHtml = `<button class="btn btn-primary btn-sm" id="banner-win-fix-btn">Enable Simultaneous Wi-Fi + Ethernet</button>`;
  }

  banner.innerHTML = `
    <div class="banner-notes">${notes.map((n) => `<div>⚠️ ${esc(n)}</div>`).join("")}</div>
    <div>${actionBtnHtml}</div>
  `;
  banner.classList.remove("hidden");

  const pBtn = document.getElementById("banner-policy-btn");
  if (pBtn) {
    pBtn.addEventListener("click", async () => {
      try {
        const res = await apiPost("/api/os/policy-routing", { enable_ecmp: false });
        showToast(res.message, "success");
      } catch (e) {
        showToast(e.message, "error");
      }
    });
  }

  const wBtn = document.getElementById("banner-win-fix-btn");
  if (wBtn) {
    wBtn.addEventListener("click", async () => {
      try {
        const res = await apiPost("/api/os/fix-simultaneous", {});
        showToast(res.message, "success");
      } catch (e) {
        showToast(e.message, "error");
      }
    });
  }
}

function renderDownloads(state) {
  const dirInput = document.getElementById("dl-dir");
  if (!dirInput.value && state.config?.download_dir) {
    dirInput.value = state.config.download_dir;
  }

  const box = document.getElementById("downloads-list");
  const items = state.downloads || [];
  if (!items.length) {
    box.innerHTML = `<div class="panel-sub">No turbo downloads yet. Paste any file URL above to download across all active connections!</div>`;
    return;
  }

  box.innerHTML = items
    .map((t) => {
      const pct = t.total_bytes > 0 ? Math.min(100, (t.downloaded_bytes / t.total_bytes) * 100) : 0;
      const breakdown = Object.entries(t.per_interface_bytes || {})
        .map(([k, v]) => `<span class="pill pill-outline">${esc(k)}: ${fmtBytes(v)}</span>`)
        .join("");
      const speed = t.status === "running" ? `${fmtMbps(t.speed_bps)} Mbps (${fmtBytes(t.speed_bps)}/s)` : t.status.toUpperCase();
      return `
        <div class="dl-item">
          <div class="dl-top">
            <div>
              <strong>${esc(t.filename)}</strong>
              <div class="panel-sub">${fmtBytes(t.downloaded_bytes)} / ${t.total_bytes ? fmtBytes(t.total_bytes) : "?"} • ${esc(speed)}</div>
            </div>
            <div>
              ${
                t.status === "running" || t.status === "queued"
                  ? `<button class="btn btn-danger btn-sm" onclick="cancelDownload('${esc(t.id)}')">Cancel</button>`
                  : `<span class="pill ${t.status === "completed" ? "pill-green" : "pill-rose"}">${esc(t.status)}</span>`
              }
            </div>
          </div>
          <div class="progress-track"><div class="progress-fill" style="width:${pct.toFixed(1)}%"></div></div>
          <div class="dl-breakdown">${breakdown}${t.error ? `<span style="color:var(--rose)">Error: ${esc(t.error)}</span>` : ""}</div>
        </div>
      `;
    })
    .join("");
}

function renderSpeedtest(state) {
  const st = state.speedtest || {};
  const statusEl = document.getElementById("speedtest-status");
  const resEl = document.getElementById("speedtest-results");
  const btn = document.getElementById("btn-run-speedtest");

  btn.disabled = st.status === "running";
  if (st.status === "idle") {
    statusEl.textContent = "Click 'Run Speed Test' to measure each connection + combined throughput.";
    resEl.innerHTML = "";
    return;
  }

  statusEl.textContent =
    st.status === "running"
      ? `Running: ${st.phase || "testing..."}`
      : st.status === "completed"
        ? `Completed! Combined Speedup: ${st.speedup_factor}x faster than your best single link.`
        : `Failed: ${st.error || "Unknown error"}`;

  const rows = Object.values(st.per_interface || {});
  const maxMbps = Math.max(st.combined_mbps || 1, ...rows.map((r) => r.mbps || 0), 1);

  let html = rows
    .map(
      (r) => `
      <div class="st-bar-row">
        <div class="st-bar-head">
          <span>${esc(r.display_name || r.interface_id)} (Single)</span>
          <span>${r.mbps} Mbps</span>
        </div>
        <div class="st-bar-track"><div class="st-bar-fill" style="width:${Math.min(100, (r.mbps / maxMbps) * 100)}%"></div></div>
      </div>`
    )
    .join("");

  if (st.combined_mbps > 0 || st.status === "completed") {
    html += `
      <div class="st-bar-row" style="border-color:rgba(52,211,153,0.45)">
        <div class="st-bar-head">
          <span>Combined Multi-WAN Aggregate (${st.speedup_factor}x)</span>
          <span style="color:var(--emerald)">${st.combined_mbps} Mbps</span>
        </div>
        <div class="st-bar-track"><div class="st-bar-fill combined" style="width:${Math.min(100, (st.combined_mbps / maxMbps) * 100)}%"></div></div>
      </div>`;
  }

  resEl.innerHTML = html;
}

function renderSystemAndLogs(state) {
  const diag = state.diagnostics;
  const osBox = document.getElementById("os-controls");
  if (diag) {
    const sysSig = `${diag.os_name}|${diag.policy_routing_ready}|${diag.ecmp_multipath_active}|${diag.windows_minimize_connections_blocking}`;
    if (sysSig !== _lastSystemSig) {
      _lastSystemSig = sysSig;
      if (diag.os_name === "Linux") {
        osBox.innerHTML = `
          <div class="os-action-row">
            <button class="btn btn-primary btn-sm" id="sys-policy-btn">Apply Policy Routing (Proxy Binding)</button>
            <button class="btn btn-secondary btn-sm" id="sys-ecmp-btn">Enable OS-Wide ECMP Multipath</button>
            <button class="btn btn-danger btn-sm" id="sys-restore-btn">Restore Default Routing</button>
          </div>
          <div class="panel-sub">
            Policy Routing: <strong>${diag.policy_routing_ready ? "Ready" : "Not applied"}</strong> •
            Kernel ECMP Multipath: <strong>${diag.ecmp_multipath_active ? "Active" : "Off"}</strong>
          </div>
        `;
        document.getElementById("sys-policy-btn").onclick = () =>
          apiPost("/api/os/policy-routing", { enable_ecmp: false })
            .then((r) => showToast(r.message, "success"))
            .catch((e) => showToast(e.message, "error"));
        document.getElementById("sys-ecmp-btn").onclick = () =>
          apiPost("/api/os/policy-routing", { enable_ecmp: true })
            .then((r) => showToast(r.message, "success"))
            .catch((e) => showToast(e.message, "error"));
        document.getElementById("sys-restore-btn").onclick = () =>
          apiPost("/api/os/restore-routing", {})
            .then((r) => showToast(r.message, "success"))
            .catch((e) => showToast(e.message, "error"));
      } else {
        osBox.innerHTML = `
          <div class="os-action-row">
            <button class="btn btn-primary btn-sm" id="win-sim-btn">Enable Simultaneous Wi-Fi + Ethernet</button>
            <button class="btn btn-secondary btn-sm" id="win-restore-btn">Restore Windows System Proxy</button>
          </div>
          <div class="panel-sub">
            Windows Per-Socket Binding: <strong>IP_UNICAST_IF Active</strong> •
            Simultaneous Policy Fix: <strong>${diag.windows_minimize_connections_blocking ? "Recommended" : "Applied"}</strong>
          </div>
        `;
        document.getElementById("win-sim-btn").onclick = () =>
          apiPost("/api/os/fix-simultaneous", {})
            .then((r) => showToast(r.message, "success"))
            .catch((e) => showToast(e.message, "error"));
        document.getElementById("win-restore-btn").onclick = () =>
          apiPost("/api/os/restore-routing", {})
            .then((r) => showToast(r.message, "success"))
            .catch((e) => showToast(e.message, "error"));
      }
    }
  }

  const cfg = state.config || {};
  document.getElementById("cli-snippets").textContent =
`# Shell / curl / yt-dlp / pip (Linux & Windows PowerShell)
export ALL_PROXY=socks5h://${cfg.bind_host}:${cfg.socks_port}
curl -x socks5h://${cfg.bind_host}:${cfg.socks_port} https://ifconfig.me

# Multi-connection CLI downloader (aria2c)
aria2c -x 16 -s 16 --all-proxy=http://${cfg.bind_host}:${cfg.http_port} <URL>

# Browser / App Manual Proxy Settings
SOCKS5 Host: ${cfg.bind_host}   Port: ${cfg.socks_port}
HTTP/HTTPS:  ${cfg.bind_host}   Port: ${cfg.http_port}`;

  const tbody = document.getElementById("conn-log-body");
  const events = state.recent_events || [];
  tbody.innerHTML = events
    .slice(0, 25)
    .map(
      (ev) => `
      <tr>
        <td><span class="pill pill-outline">${esc(ev.protocol)}</span></td>
        <td title="${esc(ev.target)}">${esc(ev.target.slice(0, 34))}</td>
        <td><strong>${esc(ev.interface_id)}</strong></td>
        <td>${ev.latency_ms != null ? `${ev.latency_ms}ms` : "-"}</td>
        <td>${fmtBytes((ev.bytes_rx || 0) + (ev.bytes_tx || 0))}</td>
        <td>${esc(ev.status)}</td>
      </tr>`
    )
    .join("");
}

function drawChart() {
  const canvas = document.getElementById("speed-chart");
  if (!canvas || !latestState) return;
  const dpr = window.devicePixelRatio || 1;
  const rect = canvas.getBoundingClientRect();
  if (rect.width < 10 || rect.height < 10) return;
  canvas.width = rect.width * dpr;
  canvas.height = rect.height * dpr;

  const ctx = canvas.getContext("2d");
  ctx.scale(dpr, dpr);
  const w = rect.width;
  const h = rect.height;
  ctx.clearRect(0, 0, w, h);

  const history = latestState.history || [];
  const ifaces = latestState.interfaces || [];

  // Determine Y max in Mbps
  let maxMbps = 5;
  history.forEach((pt) => {
    const mbps = ((pt.total_rx_bps || 0) * 8) / 1_000_000;
    if (mbps > maxMbps) maxMbps = mbps;
  });
  maxMbps = Math.ceil(maxMbps * 1.15);

  // Grid lines
  ctx.strokeStyle = "rgba(148,163,184,0.12)";
  ctx.fillStyle = "#94a3b8";
  ctx.font = "11px system-ui";
  for (let g = 0; g <= 4; g++) {
    const y = h - 18 - ((h - 32) * g) / 4;
    ctx.beginPath();
    ctx.moveTo(42, y);
    ctx.lineTo(w - 10, y);
    ctx.stroke();
    ctx.fillText(`${((maxMbps * g) / 4).toFixed(1)}`, 4, y + 4);
  }

  if (history.length < 2) return;

  const drawSeries = (vals, color, fillAlpha = 0) => {
    ctx.beginPath();
    vals.forEach((v, idx) => {
      const x = 44 + ((w - 56) * idx) / Math.max(1, history.length - 1);
      const y = h - 18 - ((h - 32) * Math.min(maxMbps, v)) / maxMbps;
      if (idx === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.strokeStyle = color;
    ctx.lineWidth = 2;
    ctx.stroke();
    if (fillAlpha > 0) {
      ctx.lineTo(44 + (w - 56), h - 18);
      ctx.lineTo(44, h - 18);
      ctx.closePath();
      ctx.fillStyle = fillAlpha;
      ctx.fill();
    }
  };

  // Per-interface curves
  const legendItems = [];
  ifaces.forEach((iface, idx) => {
    if (!iface.is_routable) return;
    const color = PALETTE[idx % PALETTE.length];
    const vals = history.map((pt) => {
      const row = pt.interfaces?.[iface.id];
      return row ? (row.rx_bps * 8) / 1_000_000 : 0;
    });
    drawSeries(vals, color, 0);
    legendItems.push(`<span class="legend-item"><span class="legend-swatch" style="background:${color}"></span>${esc(iface.id)}</span>`);
  });

  // Total curve
  const totals = history.map((pt) => ((pt.total_rx_bps || 0) * 8) / 1_000_000);
  drawSeries(totals, "#ffffff", "rgba(56, 189, 248, 0.10)");
  legendItems.unshift(`<span class="legend-item"><span class="legend-swatch" style="background:#fff"></span>Total Combined</span>`);
  document.getElementById("chart-legend").innerHTML = legendItems.join("");
}

function applyState(state) {
  latestState = state;
  const t = state.totals || {};
  const cfg = state.config || {};
  const diag = state.diagnostics || {};

  document.getElementById("total-dl").innerHTML = `${fmtMbps(t.rx_bps)} <span class="unit">Mbps</span>`;
  document.getElementById("total-ul").innerHTML = `${fmtMbps(t.tx_bps)} <span class="unit">Mbps</span>`;
  document.getElementById("total-dl-sub").textContent = `${fmtBytes(t.rx_bps)}/s • Proxy: ${fmtMbps(t.proxy_rx_bps)} Mbps`;
  document.getElementById("total-ul-sub").textContent = `${fmtBytes(t.tx_bps)}/s • Proxy: ${fmtMbps(t.proxy_tx_bps)} Mbps`;
  document.getElementById("wan-count").textContent = String(t.active_wan_count ?? 0);
  document.getElementById("conn-count").textContent = `${t.active_connections ?? 0} active proxy streams`;
  document.getElementById("proxy-ports-sub").textContent = `SOCKS5 :${cfg.socks_port} • HTTP :${cfg.http_port}`;

  const pill = document.getElementById("status-pill");
  if ((t.active_wan_count || 0) >= 2 && state.proxy_running) {
    pill.className = "pill pill-green";
    pill.textContent = `COMBINING (${t.active_wan_count} LINKS)`;
  } else if ((t.active_wan_count || 0) === 1 && state.proxy_running) {
    pill.className = "pill pill-amber";
    pill.textContent = "1 ACTIVE LINK";
  } else {
    pill.className = "pill pill-rose";
    pill.textContent = state.proxy_running ? "NO WAN LINKS" : "PROXY PAUSED";
  }

  document.getElementById("os-pill").textContent = `${diag.os_name || "OS"} ${diag.is_admin ? "(Admin)" : ""}`;

  const pDot = document.getElementById("proxy-dot");
  const pLabel = document.getElementById("proxy-btn-label");
  pDot.className = state.proxy_running ? "dot on" : "dot";
  pLabel.textContent = state.proxy_running ? "Proxy: ON" : "Proxy: OFF";

  const sysProxyBtn = document.getElementById("btn-system-proxy");
  sysProxyBtn.textContent = diag.system_proxy_enabled ? "System Proxy: ON" : "System Proxy: OFF";

  const stratSel = document.getElementById("strategy-select");
  if (document.activeElement !== stratSel && cfg.strategy) {
    stratSel.value = cfg.strategy;
  }
  document.getElementById("auto-failover-chk").checked = Boolean(cfg.auto_failover);

  renderBanner(state);
  renderInterfaces(state);
  renderDownloads(state);
  renderSpeedtest(state);
  renderSystemAndLogs(state);
  drawChart();
}

/* ---------- Live SSE Subscription ---------- */
function connectStream() {
  const es = new EventSource("/api/events");
  es.onmessage = (ev) => {
    try {
      applyState(JSON.parse(ev.data));
    } catch (_) {}
  };
  es.onerror = () => {
    const pill = document.getElementById("status-pill");
    pill.className = "pill pill-muted";
    pill.textContent = "Reconnecting...";
  };
}

window.addEventListener("resize", drawChart);

async function copySupportAccount() {
  const acct = "02110200000209";
  try {
    await navigator.clipboard.writeText(acct);
    showToast(`Copied Askari Bank Account No: ${acct}`, "success");
  } catch (_) {
    showToast(`Askari Bank Account No: ${acct}`, "info");
  }
}

["btn-copy-account", "btn-copy-account-top", "btn-copy-account-modal"].forEach((id) => {
  const el = document.getElementById(id);
  if (el) el.addEventListener("click", copySupportAccount);
});

const supportModal = document.getElementById("support-modal");
const openSupportBtn = document.getElementById("btn-support-modal");
const closeSupportBtn = document.getElementById("btn-close-support-modal");
const supportBackdrop = document.getElementById("support-modal-backdrop");
if (openSupportBtn && supportModal) {
  openSupportBtn.addEventListener("click", () => supportModal.classList.remove("hidden"));
}
if (closeSupportBtn && supportModal) {
  closeSupportBtn.addEventListener("click", () => supportModal.classList.add("hidden"));
}
if (supportBackdrop && supportModal) {
  supportBackdrop.addEventListener("click", () => supportModal.classList.add("hidden"));
}

const SHARE_PAGE_URL = "https://github.com/Muheebbinnadeem/doublewifi/releases/latest";
const SHARE_MESSAGE = [
  "DoubleWiFi (by Muheeb Bin Nadeem) — Combine 2-3 Wi-Fi, Ethernet & Phone USB Tethering for faster speed!",
  "",
  "Download Page (Linux & Windows): https://github.com/Muheebbinnadeem/doublewifi/releases/latest",
  "Windows Direct ZIP: https://github.com/Muheebbinnadeem/doublewifi/releases/latest/download/DoubleWiFi-Windows.zip",
  "Linux Direct TAR.GZ: https://github.com/Muheebbinnadeem/doublewifi/releases/latest/download/DoubleWiFi-Linux.tar.gz",
  "GitHub Repo: https://github.com/Muheebbinnadeem/doublewifi",
].join("\n");

async function copyTextWithToast(text, label) {
  try {
    await navigator.clipboard.writeText(text);
    showToast(`Copied ${label}!`, "success");
  } catch (_) {
    showToast(`${label}: ${text}`, "info");
  }
}

const shareModal = document.getElementById("share-modal");
const openShareBtn = document.getElementById("btn-share-modal");
const closeShareBtn = document.getElementById("btn-close-share-modal");
const shareBackdrop = document.getElementById("share-modal-backdrop");
if (openShareBtn && shareModal) {
  openShareBtn.addEventListener("click", () => shareModal.classList.remove("hidden"));
}
if (closeShareBtn && shareModal) {
  closeShareBtn.addEventListener("click", () => shareModal.classList.add("hidden"));
}
if (shareBackdrop && shareModal) {
  shareBackdrop.addEventListener("click", () => shareModal.classList.add("hidden"));
}

const copyShareTop = document.getElementById("btn-copy-share-top");
if (copyShareTop) {
  copyShareTop.addEventListener("click", () => copyTextWithToast(SHARE_PAGE_URL, "Friend Share Link"));
}
const copyShareMsg = document.getElementById("btn-copy-share-msg");
if (copyShareMsg) {
  copyShareMsg.addEventListener("click", () => copyTextWithToast(SHARE_MESSAGE, "Friend Share Message"));
}
document.querySelectorAll("[data-copy-url]").forEach((btn) => {
  btn.addEventListener("click", () => copyTextWithToast(btn.dataset.copyUrl, "Download Link"));
});

fetch("/api/state")
  .then((r) => r.json())
  .then(applyState)
  .catch(() => {})
  .finally(connectStream);
