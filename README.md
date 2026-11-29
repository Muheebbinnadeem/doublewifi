<div align="center">

# ⚡ DoubleWiFi — Multi-WAN Speed Combiner for Linux & Windows

### Combine 2–3 Wi-Fi Networks + Ethernet + Phone USB Tethering • Local SOCKS5/HTTP Load-Balancing Proxy • Turbo Multi-Interface Downloader • Live Web Control Center

**Crafted & Engineered by [Muheeb Bin Nadeem](https://github.com/Muheebbinnadeem) (`Made by Muheeb`)**

[![OS: Linux & Windows](https://img.shields.io/badge/OS-Linux%20%7C%20Windows%2010%2F11-0284C7?style=for-the-badge&logo=linux&logoColor=white)](#-how-to-install--run-on-linux)
[![Download: Releases](https://img.shields.io/badge/Download-Windows%20%26%20Linux-10B981?style=for-the-badge&logo=github&logoColor=white)](https://github.com/Muheebbinnadeem/doublewifi/releases/latest)
[![Python: 3.10+ Zero Deps](https://img.shields.io/badge/Python-3.10%2B%20(Zero%20Deps)-059669?style=for-the-badge&logo=python&logoColor=white)](#-how-to-install--run-on-windows-10--windows-11)
[![Proxy: SOCKS5 & HTTP](https://img.shields.io/badge/Proxy-SOCKS5%20%3A1080%20%7C%20HTTP%20%3A8080-4F46E5?style=for-the-badge)](#daily-life-usage-guide)
[![License: MIT](https://img.shields.io/badge/License-MIT-1E293B?style=for-the-badge)](LICENSE)

*Last Updated: November 29, 2026*

</div>

---

## Direct Download & Share Links (Linux & Windows)

Share this page or send these direct download links to any friend so they can install DoubleWiFi in seconds (requires only Python 3.10+):

| Platform | Direct Download Link | How to Run After Extracting |
|---|---|---|
| **Windows 10 / 11** | [**Download `DoubleWiFi-Windows.zip`**](https://github.com/Muheebbinnadeem/doublewifi/releases/latest/download/DoubleWiFi-Windows.zip) | Extract ZIP → double-click **`start.bat`** |
| **Linux (Ubuntu / Kali / Debian / Arch)** | [**Download `DoubleWiFi-Linux.tar.gz`**](https://github.com/Muheebbinnadeem/doublewifi/releases/latest/download/DoubleWiFi-Linux.tar.gz) | Extract → run **`./start.sh`** (or `./scripts/linux/install-desktop.sh`) |
| **All Downloads / Release Page** | [**github.com/Muheebbinnadeem/doublewifi/releases/latest**](https://github.com/Muheebbinnadeem/doublewifi/releases/latest) | Pick Windows ZIP, Linux TAR.GZ, or Source ZIP |

---

## What Is DoubleWiFi and How Does It Combine Multiple Internet Connections?

**DoubleWiFi** is a free, open-source, zero-dependency **Multi-WAN speed combiner and Wi-Fi manager** for **Linux and Windows 10/11**. It lets you connect **2–3 Wi-Fi networks, Ethernet LAN, and phone USB tethering simultaneously** and combine their speeds into one faster, failover-safe internet experience through a local Control Center dashboard (`http://127.0.0.1:8787`), a dual-protocol **SOCKS5/HTTP load-balancing proxy**, and a **parallel HTTP Range Turbo Downloader** — with **no paid VPN server or external cloud subscription required**.

```mermaid
flowchart LR
    Apps["Browser / Turbo Downloader / curl / aria2c"] --> Proxy["DoubleWiFi Load Balancer<br/>(SOCKS5 :1080 | HTTP :8080)"]
    Proxy -->|"Weight 6 • Bound Socket"| W1["Wi-Fi 1 (wlan0 / Wi-Fi)"]
    Proxy -->|"Weight 5 • Bound Socket"| W2["Wi-Fi 2 USB (wlan1 / Wi-Fi 2)"]
    Proxy -->|"Weight 8 • Bound Socket"| ETH["Ethernet / Phone USB Tether"]
```

### Key Highlights at a Glance
- **Zero External Dependencies**: Runs on pure Python 3.10+ standard library (`asyncio`, `socket`, `ctypes`, `winreg`) — no `pip install` conflicts or C++ build tools needed.
- **Cross-Platform Native Socket Binding**:
  - **Linux**: Source-IP socket binding paired with `iproute2` **Source Policy Routing (`ip rule`)** + optional **Kernel ECMP Multipath** for OS-wide per-flow balancing.
  - **Windows 10/11**: Winsock **`IP_UNICAST_IF`** per-socket interface pinning (works without Admin rights for proxy & downloads) + 1-click **`fMinimizeConnections = 0` fix** so Windows stops disconnecting Wi-Fi when Ethernet is plugged in.
- **Per-Adapter Wi-Fi Manager**: Scan nearby Wi-Fi networks and connect each Wi-Fi card (`wlan0`, `wlan1`, `Wi-Fi`, `Wi-Fi 2`) to a different router or mobile hotspot directly from the UI.
- **Turbo Multi-Interface Downloader**: Splits any single large HTTP/HTTPS download into `4–32` parallel byte-range chunks spread across all active interfaces, with automatic mid-download failover.
- **5 Load-Balancing Modes**: `Weighted Round-Robin`, `Adaptive Speed`, `Least Connections`, `Lowest Latency`, and `Primary + Backup Failover`.

---

## Can You Connect 2 or 3 Wi-Fi Networks at the Same Time? (Hardware Guide)

Yes — as long as each simultaneous Wi-Fi SSID has its own radio interface. Most built-in laptop Wi-Fi cards restrict `managed` (station) mode to **1 SSID at a time** (on Linux you can inspect this with `iw list`, where `#{ managed } <= 1`).

To combine **2–3 connections simultaneously** in daily life, use any of these setups:

| Setup | Required Hardware | Works on Linux & Windows? |
|---|---|---|
| **2–3 Wi-Fi Networks** | Built-in Wi-Fi + 1–2 USB Wi-Fi dongles (`wlan1`, `Wi-Fi 2`) | Yes — connect each adapter to a different router/hotspot in UI |
| **Wi-Fi + Ethernet** | Built-in Wi-Fi + LAN cable | Yes — Windows includes 1-click simultaneous fix |
| **Wi-Fi + Phone USB Tethering** | Built-in Wi-Fi + Android/iPhone over USB cable | Yes — USB tethering creates an independent WAN interface (`usb0`/`eth0`/`Remote NDIS`) |
| **Wi-Fi + USB Wi-Fi + USB Tether** | 3 active links together | Yes — all 3 combine in DoubleWiFi's pool |

---

## DoubleWiFi vs Paid Bonding VPNs (Speedify / OpenMPTCProuter)

| Feature | DoubleWiFi (`Made by Muheeb`) | Paid Bonding VPNs (e.g. Speedify) | Self-Hosted MPTCP Router |
|---|---|---|---|
| **Monthly Cost** | **$0 (100% Free & Open Source)** | Monthly subscription | Requires external VPS |
| **Speed Limit / Data Cap** | **Unlimited (local hardware speed)** | Free tier capped | Limited by VPS bandwidth |
| **Setup Time** | **Under 1 minute (`./start.sh` / `start.bat`)** | Account + app install | Complex router/VPS setup |
| **Multi-Connection Speed (Browsing, IDM, Downloads)** | **Full combined bandwidth** | Full combined | Full combined |
| **Built-In Multi-Part File Downloader** | **Yes (4–32 parallel streams across links)** | No | No |
| **Single-TCP Stream Bonding** | Uses per-flow balancing + failover | Yes (via VPN server) | Yes (via VPS) |

---

## How to Install & Run on Linux (Ubuntu, Kali, Debian, Arch, Fedora)

### Prerequisites
- Python **3.10+**
- `iproute2` (`ip`) and `nmcli` (NetworkManager, for Wi-Fi scan/connect from the UI)

### Quick Run & Daily-Life Installation

```bash
git clone https://github.com/Muheebbinnadeem/doublewifi.git
cd doublewifi
chmod +x start.sh scripts/linux/*.sh

# Option A: Run immediately
./start.sh

# Option B: Install CLI launcher (~/.local/bin/doublewifi), Desktop icon, App Menu entry & systemd user service
./scripts/linux/install-desktop.sh
```

> **Important for 2+ Links on Linux:** When 2 or more WAN connections are active, click **"Apply Multi-WAN Policy Routing"** in the Control Center banner (uses `pkexec`), or run:
> ```bash
> sudo ./scripts/linux/setup-policy-routing.sh apply
> # Add --ecmp for OS-wide kernel multipath load balancing across all apps:
> sudo ./scripts/linux/setup-policy-routing.sh apply --ecmp
> ```

---

## How to Install & Run on Windows (Windows 10 & Windows 11)

### Prerequisites
- Python **3.10+** installed from [python.org](https://www.python.org/downloads/) (standard library only — no `pip install` needed).

### Quick Run & Daily-Life Setup

```bat
git clone https://github.com/Muheebbinnadeem/doublewifi.git
cd doublewifi
start.bat
```

1. **Create a 1-Click Desktop Shortcut**:
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\scripts\windows\create-shortcut.ps1
   ```
2. **Keep Wi-Fi + Ethernet Connected Simultaneously**:
   Windows sometimes disconnects Wi-Fi automatically when Ethernet is plugged in. Click **"Enable Simultaneous Wi-Fi + Ethernet"** in the UI (or run as Administrator):
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\scripts\windows\enable-multi-wifi.ps1
   ```

---

## Daily-Life Usage Guide

1. **Open the Control Center**: Visit `http://127.0.0.1:8787` (or launch via the **DoubleWiFi** Desktop icon / `doublewifi` command).
2. **Connect Your Links**: Use **Scan & Connect Wi-Fi** on each wireless card, plug in Ethernet, or enable Phone USB Tethering.
3. **Set Weights & Roles**:
   - Assign higher **Weight** (`1–10`) to faster links (e.g., Fiber Wi-Fi = `8`, Mobile Hotspot = `3`).
   - Set metered SIM/hotspot links to **Backup** so they stay idle unless your main Wi-Fi drops.
4. **Use Combined Speed Everywhere**:
   - Click **"Launch Combined Browser"** in the top bar (opens Chrome/Edge/Brave/Firefox pre-routed through DoubleWiFi without modifying your daily browser profile), **OR**
   - Toggle **System Proxy: ON**, **OR**
   - Paste large file links into the **Turbo Downloader** tab to pull chunks from all active adapters simultaneously.

### Terminal & Download Manager Proxy Commands
```bash
export ALL_PROXY=socks5h://127.0.0.1:1080
curl -x socks5h://127.0.0.1:1080 https://ifconfig.me
aria2c -x 16 -s 16 --all-proxy=http://127.0.0.1:8080 https://example.com/large-file.iso
```

### CLI Flags
```text
doublewifi --status                 # Print detected interfaces, IPs, gateways & diagnostics
doublewifi --no-browser             # Run headless/background service
doublewifi --web-port 8787          # Custom Control Center UI port
doublewifi --socks-port 1080        # Custom SOCKS5 proxy port
doublewifi --http-port 8080         # Custom HTTP/HTTPS proxy port
doublewifi --apply-routing [--ecmp] # Apply Linux policy routing (+ optional ECMP) / Windows fix
doublewifi --restore                # Restore original OS routing & system proxy settings
```

---

## Frequently Asked Questions (FAQ)

### How can I combine two Wi-Fi connections on Windows 11 or Linux without a paid VPN?
Connect a second USB Wi-Fi adapter (or use Wi-Fi + Ethernet / Phone USB Tethering) and run DoubleWiFi. DoubleWiFi binds sockets to each adapter's local IP (`IP_UNICAST_IF` on Windows, Source Policy Routing / ECMP on Linux) and distributes parallel connections and download segments across all active adapters locally.

### Why did Windows disconnect my Wi-Fi when I plugged in Ethernet?
Windows Group Policy defaults (`fMinimizeConnections`) often tear down Wi-Fi when Ethernet becomes active. DoubleWiFi includes a 1-click **"Enable Simultaneous Wi-Fi + Ethernet"** button (and `scripts/windows/enable-multi-wifi.ps1`) that sets `fMinimizeConnections = 0` so both stay active.

### Does DoubleWiFi make a single file download faster?
Yes. Even if a browser normally opens only 1 TCP stream for a download, DoubleWiFi's built-in **Turbo Downloader** splits the file into `4–32` parallel `HTTP Range` byte segments across every active Wi-Fi, Ethernet, and USB tether link at once.

### Will DoubleWiFi leave my system proxy or Linux routes broken if I close it?
No. DoubleWiFi backs up prior Windows registry / GNOME proxy settings and Linux default routes before changing them, restores them on graceful exit, and provides `doublewifi --restore` for instant recovery.

---

## Automated Tests

```bash
python3 -m unittest discover -s tests -v
```

---

## 🏦 Support This Project

If **DoubleWiFi** helps your daily workflow and you want to support open-source development by **Muheeb Bin Nadeem**, you can contribute below:

| Channel | Details |
|---|---|
| 🏦 **Bank Transfer** | **Askari Bank Limited** — Account No: **`02110200000209`** |
| 🐙 **GitHub** | **[github.com/Muheebbinnadeem](https://github.com/Muheebbinnadeem)** |

---

## 🏷️ SEO Keywords & Topics

`doublewifi` • `multi-wan-speed-combiner` • `combine-two-wifi-connections` • `combine-wifi-and-ethernet` • `windows-11-combine-wifi-ethernet` • `linux-multi-wan-load-balancer` • `linux-ecmp-multipath` • `socks5-load-balancing-proxy` • `multi-interface-downloader` • `ip-unicast-if` • `made-by-muheeb` • `muheeb-bin-nadeem`

---

<div align="center">
  <b>Engineered by <a href="https://github.com/Muheebbinnadeem">Muheeb Bin Nadeem</a> (<code>Made by Muheeb</code>)</b>
</div>
