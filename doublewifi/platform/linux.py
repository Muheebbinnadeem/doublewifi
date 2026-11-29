"""Linux networking backend using iproute2, /proc/net/dev, nmcli, iw, and gsettings."""

from __future__ import annotations

import ipaddress
import json
import os
import platform
import re
import shlex
import shutil
import socket
import subprocess
import time
from pathlib import Path

from ..config import AppConfig, get_config_dir
from ..models import NetworkInterface, PlatformDiagnostics, WifiNetwork
from .base import PlatformBackend

_IGNORED_IFACE_PREFIXES = (
    "lo",
    "docker",
    "veth",
    "br-",
    "virbr",
    "p2p-dev-",
    "dummy",
    "sit",
    "ip6tnl",
    "tunl",
)

_SAFE_IFNAME_RE = re.compile(r"^[a-zA-Z0-9_.@-]{1,32}$")


def split_nmcli_escaped(line: str) -> list[str]:
    """Split a terse nmcli line on unescaped ':' and unescape '\\:' / '\\\\'."""
    fields: list[str] = []
    buf: list[str] = []
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if ch == "\\" and i + 1 < n:
            nxt = line[i + 1]
            if nxt in (":", "\\"):
                buf.append(nxt)
                i += 2
                continue
        if ch == ":":
            fields.append("".join(buf))
            buf.clear()
        else:
            buf.append(ch)
        i += 1
    fields.append("".join(buf))
    return fields


def channel_to_band(channel_str: str) -> str:
    """Convert a Wi-Fi channel number string into human-readable frequency band."""
    try:
        ch = int(channel_str.strip())
    except (TypeError, ValueError):
        return ""
    if 1 <= ch <= 14:
        return "2.4 GHz"
    if 32 <= ch <= 177:
        return "5 GHz"
    if ch > 177:
        return "6 GHz"
    return ""


def parse_proc_net_dev(content: str) -> dict[str, tuple[int, int]]:
    """Parse /proc/net/dev content into {iface: (rx_bytes, tx_bytes)}."""
    counters: dict[str, tuple[int, int]] = {}
    for line in content.splitlines()[2:]:
        if ":" not in line:
            continue
        name, stats = line.split(":", 1)
        iface = name.strip()
        parts = stats.split()
        if len(parts) >= 9:
            try:
                rx_bytes = int(parts[0])
                tx_bytes = int(parts[8])
                counters[iface] = (rx_bytes, tx_bytes)
            except ValueError:
                continue
    return counters


class LinuxPlatformBackend(PlatformBackend):
    """Linux implementation of Multi-WAN discovery, Wi-Fi management, and routing."""

    def __init__(self, config: AppConfig) -> None:
        super().__init__(config)
        self._iw_cache: tuple[float, bool] | None = None

    def is_admin(self) -> bool:
        return os.geteuid() == 0

    @staticmethod
    def _run(cmd: list[str], timeout: float = 10.0) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )

    @staticmethod
    def _is_ignored(ifname: str) -> bool:
        return any(
            ifname == p or ifname.startswith(p) for p in _IGNORED_IFACE_PREFIXES
        )

    @staticmethod
    def _detect_iface_type(ifname: str) -> str:
        sys_net = Path(f"/sys/class/net/{ifname}")
        if (sys_net / "wireless").exists() or (sys_net / "phy80211").exists():
            return "wifi"
        uevent_path = sys_net / "device" / "uevent"
        if uevent_path.exists():
            try:
                uevent = uevent_path.read_text(encoding="utf-8", errors="ignore").lower()
                if any(
                    k in uevent
                    for k in ("rndis", "cdc_ether", "cdc_ncm", "cdc_mbim", "ipheth", "usb")
                ):
                    return "usb_tether"
            except OSError:
                pass
        if ifname.startswith(("wl", "ath", "ra")):
            return "wifi"
        if ifname.startswith(("usb", "rndis", "wwan")):
            return "usb_tether"
        if ifname.startswith(("eth", "enp", "eno", "ens", "enx", "em")):
            return "ethernet"
        return "other"

    def _get_active_wifi_map(self) -> dict[str, tuple[str, int | None]]:
        """Return {device: (ssid, signal_percent)} for active Wi-Fi interfaces."""
        result: dict[str, tuple[str, int | None]] = {}
        if shutil.which("nmcli"):
            proc = self._run(
                ["nmcli", "-t", "-e", "yes", "-f", "DEVICE,ACTIVE,SSID,SIGNAL", "dev", "wifi"],
                timeout=5.0,
            )
            if proc.returncode == 0:
                for line in proc.stdout.splitlines():
                    parts = split_nmcli_escaped(line)
                    if len(parts) >= 4 and parts[1].strip().lower() == "yes":
                        dev = parts[0].strip()
                        ssid = parts[2].strip()
                        try:
                            sig = int(parts[3].strip())
                        except ValueError:
                            sig = None
                        result[dev] = (ssid, sig)
        if not result and shutil.which("iw"):
            for net_dir in Path("/sys/class/net").iterdir():
                if (net_dir / "wireless").exists():
                    dev = net_dir.name
                    proc = self._run(["iw", "dev", dev, "link"], timeout=3.0)
                    if proc.returncode == 0 and "Connected to" in proc.stdout:
                        ssid_match = re.search(r"^\s*SSID:\s*(.+)$", proc.stdout, re.M)
                        sig_match = re.search(r"^\s*signal:\s*(-?\d+)\s*dBm", proc.stdout, re.M)
                        ssid = ssid_match.group(1).strip() if ssid_match else ""
                        sig_pct = None
                        if sig_match:
                            dbm = int(sig_match.group(1))
                            sig_pct = max(0, min(100, 2 * (dbm + 100)))
                        result[dev] = (ssid, sig_pct)
        return result

    def _check_single_card_multi_sta(self) -> bool:
        now = time.monotonic()
        if self._iw_cache and (now - self._iw_cache[0]) < 30.0:
            return self._iw_cache[1]
        supported = False
        if shutil.which("iw"):
            proc = self._run(["iw", "list"], timeout=4.0)
            if proc.returncode == 0:
                for m in re.finditer(r"#\{\s*managed[^}]*\}\s*<=\s*(\d+)", proc.stdout):
                    if int(m.group(1)) >= 2:
                        supported = True
                        break
        self._iw_cache = (now, supported)
        return supported

    def list_interfaces(self) -> list[NetworkInterface]:
        addr_proc = self._run(["ip", "-j", "addr", "show"], timeout=5.0)
        route_proc = self._run(["ip", "-j", "route", "show"], timeout=5.0)
        rule_proc = self._run(["ip", "-j", "rule", "show"], timeout=5.0)

        try:
            addrs = json.loads(addr_proc.stdout or "[]")
        except json.JSONDecodeError:
            addrs = []
        try:
            routes = json.loads(route_proc.stdout or "[]")
        except json.JSONDecodeError:
            routes = []
        try:
            rules = json.loads(rule_proc.stdout or "[]")
        except json.JSONDecodeError:
            rules = []

        # Map dev -> (gateway, metric) from default routes (including multipath nexthops)
        gateway_map: dict[str, tuple[str, int]] = {}
        for rt in routes:
            if rt.get("dst") != "default":
                continue
            metric = int(rt.get("metric", 0))
            if "nexthops" in rt:
                for nh in rt["nexthops"]:
                    dev = nh.get("dev")
                    gw = nh.get("gateway")
                    if dev and gw and dev not in gateway_map:
                        gateway_map[dev] = (gw, metric)
            else:
                dev = rt.get("dev")
                gw = rt.get("gateway")
                if dev and gw and dev not in gateway_map:
                    gateway_map[dev] = (gw, metric)

        # Check custom policy rules keyed by source IP
        policy_src_ips: set[str] = set()
        for rule in rules:
            src = rule.get("src")
            table = str(rule.get("table", ""))
            if src and table not in ("local", "main", "default", "unspec", ""):
                policy_src_ips.add(src.split("/")[0])

        wifi_map = self._get_active_wifi_map()
        io_map = self.get_io_counters()
        multi_sta = self._check_single_card_multi_sta()

        interfaces: list[NetworkInterface] = []
        for entry in addrs:
            ifname = entry.get("ifname", "")
            if not ifname or self._is_ignored(ifname):
                continue

            iface_type = self._detect_iface_type(ifname)
            flags = set(entry.get("flags", []))
            operstate = str(entry.get("operstate", "")).upper()
            is_up = ("UP" in flags and "LOWER_UP" in flags) or operstate == "UP"

            ipv4 = None
            prefix_len = None
            for ai in entry.get("addr_info", []):
                if ai.get("family") == "inet" and ai.get("scope") == "global":
                    ipv4 = ai.get("local")
                    prefix_len = ai.get("prefixlen")
                    break

            gw, metric = gateway_map.get(ifname, (None, None))
            ssid, sig = wifi_map.get(ifname, (None, None))
            rx_tot, tx_tot = io_map.get(ifname, (0, 0))
            pref = self.config.get_interface_pref(ifname)
            policy_routed = bool(ipv4 and ipv4 in policy_src_ips)

            note = None
            if iface_type == "wifi" and not multi_sta:
                note = "Single-radio STA (1 SSID per adapter)"

            interfaces.append(
                NetworkInterface(
                    id=ifname,
                    display_name=f"{ifname} ({ssid})" if ssid else ifname,
                    ifindex=int(entry.get("ifindex", 0)),
                    iface_type=iface_type,  # type: ignore[arg-type]
                    is_up=is_up,
                    has_internet=bool(is_up and ipv4 and gw),
                    ipv4=ipv4,
                    prefix_len=prefix_len,
                    gateway=gw,
                    mac=entry.get("address"),
                    ssid=ssid,
                    signal_percent=sig,
                    metric=metric,
                    policy_routed=policy_routed,
                    role=pref.role,
                    weight=pref.weight,
                    rx_bytes_total=rx_tot,
                    tx_bytes_total=tx_tot,
                    driver_note=note,
                )
            )

        # Sort active up interfaces first, then wifi/ethernet/usb_tether
        interfaces.sort(key=lambda i: (not i.is_routable, i.iface_type, i.id))
        return interfaces

    def get_io_counters(self) -> dict[str, tuple[int, int]]:
        try:
            content = Path("/proc/net/dev").read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return {}
        return parse_proc_net_dev(content)

    def scan_wifi(self, iface_id: str) -> list[WifiNetwork]:
        if not _SAFE_IFNAME_RE.fullmatch(iface_id):
            return []
        if not shutil.which("nmcli"):
            return []
        proc = self._run(
            [
                "nmcli",
                "--wait",
                "10",
                "-t",
                "-e",
                "yes",
                "-f",
                "IN-USE,SSID,BSSID,CHAN,SIGNAL,SECURITY",
                "dev",
                "wifi",
                "list",
                "ifname",
                iface_id,
                "--rescan",
                "yes",
            ],
            timeout=15.0,
        )
        if proc.returncode != 0:
            # Retry without --rescan yes in case NetworkManager disallows non-root rescan
            proc = self._run(
                [
                    "nmcli",
                    "-t",
                    "-e",
                    "yes",
                    "-f",
                    "IN-USE,SSID,BSSID,CHAN,SIGNAL,SECURITY",
                    "dev",
                    "wifi",
                    "list",
                    "ifname",
                    iface_id,
                ],
                timeout=8.0,
            )
            if proc.returncode != 0:
                return []

        best_by_ssid: dict[str, WifiNetwork] = {}
        for line in proc.stdout.splitlines():
            parts = split_nmcli_escaped(line)
            if len(parts) < 6:
                continue
            in_use = parts[0].strip() == "*"
            ssid = parts[1].strip()
            if not ssid:
                continue
            bssid = parts[2].strip()
            chan = parts[3].strip()
            try:
                signal = int(parts[4].strip())
            except ValueError:
                signal = 0
            security = parts[5].strip() or "Open"
            net = WifiNetwork(
                ssid=ssid,
                bssid=bssid,
                signal_percent=signal,
                security=security,
                channel=chan,
                band=channel_to_band(chan),
                in_use=in_use,
            )
            prev = best_by_ssid.get(ssid)
            if prev is None or (net.in_use and not prev.in_use) or (
                not prev.in_use and net.signal_percent > prev.signal_percent
            ):
                best_by_ssid[ssid] = net

        return sorted(
            best_by_ssid.values(),
            key=lambda n: (not n.in_use, -n.signal_percent, n.ssid.lower()),
        )

    def connect_wifi(
        self, iface_id: str, ssid: str, password: str | None = None
    ) -> tuple[bool, str]:
        if not _SAFE_IFNAME_RE.fullmatch(iface_id):
            return False, f"Invalid interface name: {iface_id}"
        if not shutil.which("nmcli"):
            return False, "NetworkManager (nmcli) is required on Linux to connect Wi-Fi from UI."
        cmd = ["nmcli", "--wait", "20", "dev", "wifi", "connect", ssid, "ifname", iface_id]
        if password:
            cmd.extend(["password", password])
        proc = self._run(cmd, timeout=25.0)
        if proc.returncode == 0:
            return True, f"Connected {iface_id} to '{ssid}'."
        err = (proc.stderr or proc.stdout or "Failed to connect").strip()
        return False, err

    def disconnect_wifi(self, iface_id: str) -> tuple[bool, str]:
        if not _SAFE_IFNAME_RE.fullmatch(iface_id):
            return False, f"Invalid interface name: {iface_id}"
        if not shutil.which("nmcli"):
            return False, "nmcli not found."
        proc = self._run(["nmcli", "dev", "disconnect", iface_id], timeout=10.0)
        if proc.returncode == 0:
            return True, f"Disconnected {iface_id}."
        return False, (proc.stderr or proc.stdout or "Disconnect failed").strip()

    def bind_socket_to_interface(
        self, sock: socket.socket, iface: NetworkInterface
    ) -> None:
        so_bindtodevice = getattr(socket, "SO_BINDTODEVICE", 25)
        if iface.id and _SAFE_IFNAME_RE.fullmatch(iface.id):
            try:
                sock.setsockopt(
                    socket.SOL_SOCKET, so_bindtodevice, iface.id.encode("utf-8") + b"\0"
                )
            except OSError:
                # Non-root users rely on source-IP binding + policy routing rules
                pass
        if iface.ipv4:
            sock.bind((iface.ipv4, 0))

    def _is_ecmp_active(self) -> bool:
        proc = self._run(["ip", "-j", "route", "show", "default"], timeout=3.0)
        try:
            routes = json.loads(proc.stdout or "[]")
        except json.JSONDecodeError:
            return False
        return any(len(r.get("nexthops", [])) >= 2 for r in routes)

    def get_diagnostics(
        self, interfaces: list[NetworkInterface]
    ) -> PlatformDiagnostics:
        routable = [i for i in interfaces if i.is_routable and i.role != "disabled"]
        wifi_count = sum(1 for i in interfaces if i.iface_type == "wifi")
        multi_sta = self._check_single_card_multi_sta()
        ecmp_active = self._is_ecmp_active()
        policy_ready = len(routable) <= 1 or all(i.policy_routed for i in routable)
        proxy_enabled, proxy_addr = self.get_system_proxy_status()

        notes: list[str] = []
        if wifi_count == 1 and not multi_sta and len(routable) < 2:
            notes.append(
                "Detected 1 Wi-Fi adapter (driver limits to 1 managed SSID at a time). "
                "Plug in a USB Wi-Fi dongle, Ethernet cable, or phone USB tethering for 2nd/3rd link."
            )
        if len(routable) >= 2 and not policy_ready and not self.is_admin():
            notes.append(
                "2+ WAN interfaces detected without Linux policy routing rules. "
                "Click 'Apply Multi-WAN Policy Routing' so outbound proxy sockets route via each interface's own gateway."
            )

        return PlatformDiagnostics(
            os_name="Linux",
            os_release=platform.release(),
            is_admin=self.is_admin(),
            wifi_adapter_count=wifi_count,
            active_wan_count=len(routable),
            single_card_multi_sta_supported=multi_sta,
            policy_routing_ready=policy_ready,
            ecmp_multipath_active=ecmp_active,
            system_proxy_enabled=proxy_enabled,
            system_proxy_address=proxy_addr,
            notes=notes,
        )

    def _build_policy_script(
        self, interfaces: list[NetworkInterface], enable_ecmp: bool
    ) -> tuple[bool, str]:
        cmds: list[str] = [
            "set -e",
            # Clear prior DoubleWiFi rules (priority 10100..10199)
            "for p in $(ip rule show | awk -F: '/^101[0-9]{2}:/ {print $1}'); do ip rule del pref \"$p\" 2>/dev/null || true; done",
            "for t in $(seq 101 130); do ip route flush table \"$t\" 2>/dev/null || true; done",
            "sysctl -q -w net.ipv4.conf.all.rp_filter=2 || true",
        ]

        valid_ifaces: list[NetworkInterface] = []
        for idx, iface in enumerate(interfaces, start=1):
            if not (iface.is_routable and iface.ipv4 and iface.gateway):
                continue
            if not _SAFE_IFNAME_RE.fullmatch(iface.id):
                continue
            try:
                ip_obj = ipaddress.IPv4Address(iface.ipv4)
                gw_obj = ipaddress.IPv4Address(iface.gateway)
                plen = int(iface.prefix_len or 24)
                net = ipaddress.IPv4Network(f"{ip_obj}/{plen}", strict=False)
            except ValueError:
                continue

            table_id = 100 + idx
            prio = 10100 + idx
            dev_q = shlex.quote(iface.id)
            cmds.extend(
                [
                    f"sysctl -q -w net.ipv4.conf.{dev_q}.rp_filter=2 || true",
                    f"ip route replace {net.with_prefixlen} dev {dev_q} src {ip_obj} table {table_id}",
                    f"ip route replace default via {gw_obj} dev {dev_q} src {ip_obj} table {table_id}",
                    f"ip rule add from {ip_obj}/32 table {table_id} priority {prio}",
                ]
            )
            valid_ifaces.append(iface)

        if not valid_ifaces:
            return False, "No interfaces with both an IPv4 address and default gateway found."

        if enable_ecmp and len(valid_ifaces) >= 2:
            # Backup current main default route once before overwriting
            cmds.append(
                "if [ ! -f /tmp/doublewifi-default-route.bak ]; then ip route show default > /tmp/doublewifi-default-route.bak; fi"
            )
            nexthops = " ".join(
                f"nexthop via {ipaddress.IPv4Address(i.gateway)} dev {shlex.quote(i.id)} weight {max(1, min(10, i.weight))}"
                for i in valid_ifaces
            )
            cmds.extend(
                [
                    "sysctl -q -w net.ipv4.fib_multipath_hash_policy=1 || true",
                    f"ip route replace default {nexthops}",
                ]
            )

        return True, "\n".join(cmds)

    def _run_privileged_bash(self, script: str) -> tuple[bool, str]:
        if self.is_admin():
            proc = self._run(["/bin/bash", "-c", script], timeout=20.0)
        elif shutil.which("sudo") and self._run(["sudo", "-n", "true"], timeout=2.0).returncode == 0:
            proc = self._run(["sudo", "/bin/bash", "-c", script], timeout=20.0)
        elif shutil.which("pkexec") and (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            proc = self._run(["pkexec", "/bin/bash", "-c", script], timeout=45.0)
        else:
            return (
                False,
                "Root privileges needed. Run DoubleWiFi with sudo or execute: sudo ./scripts/linux/setup-policy-routing.sh apply",
            )

        if proc.returncode == 0:
            return True, "Applied Linux Multi-WAN policy routing rules."
        err = (proc.stderr or proc.stdout or "Privileged command cancelled or failed").strip()
        return False, err

    def apply_multi_wan_routing(
        self, interfaces: list[NetworkInterface], enable_ecmp: bool = False
    ) -> tuple[bool, str]:
        ok, payload = self._build_policy_script(interfaces, enable_ecmp)
        if not ok:
            return False, payload
        return self._run_privileged_bash(payload)

    def restore_routing(self) -> tuple[bool, str]:
        script = "\n".join(
            [
                "set -e",
                "for p in $(ip rule show | awk -F: '/^101[0-9]{2}:/ {print $1}'); do ip rule del pref \"$p\" 2>/dev/null || true; done",
                "for t in $(seq 101 130); do ip route flush table \"$t\" 2>/dev/null || true; done",
                "if [ -f /tmp/doublewifi-default-route.bak ]; then",
                "  ip route del default 2>/dev/null || true",
                "  while IFS= read -r line; do [ -n \"$line\" ] && ip route replace $line || true; done < /tmp/doublewifi-default-route.bak",
                "  rm -f /tmp/doublewifi-default-route.bak",
                "fi",
            ]
        )
        ok, msg = self._run_privileged_bash(script)
        if ok:
            return True, "Restored default Linux routing tables."
        return ok, msg

    def set_interface_metric(self, iface_id: str, metric: int) -> tuple[bool, str]:
        if not _SAFE_IFNAME_RE.fullmatch(iface_id):
            return False, f"Invalid interface name: {iface_id}"
        metric = max(1, min(9999, int(metric)))
        if not shutil.which("nmcli"):
            return False, "nmcli is required to persist interface route metrics on Linux."
        # Find active connection on device
        proc = self._run(
            ["nmcli", "-t", "-f", "GENERAL.CONNECTION", "dev", "show", iface_id],
            timeout=5.0,
        )
        conn_name = ""
        for line in proc.stdout.splitlines():
            if ":" in line:
                conn_name = line.split(":", 1)[1].strip()
                break
        if not conn_name or conn_name == "--":
            return False, f"No active NetworkManager profile found on {iface_id}."
        mod = self._run(
            ["nmcli", "connection", "modify", conn_name, "ipv4.route-metric", str(metric)],
            timeout=5.0,
        )
        if mod.returncode != 0:
            return False, (mod.stderr or mod.stdout).strip()
        self._run(["nmcli", "device", "reapply", iface_id], timeout=5.0)
        return True, f"Set metric for {iface_id} ({conn_name}) to {metric}."

    def get_system_proxy_status(self) -> tuple[bool, str | None]:
        if not shutil.which("gsettings"):
            return False, None
        mode_proc = self._run(
            ["gsettings", "get", "org.gnome.system.proxy", "mode"], timeout=3.0
        )
        if mode_proc.returncode != 0:
            return False, None
        mode = mode_proc.stdout.strip().strip("'")
        if mode != "manual":
            return False, None
        host_proc = self._run(
            ["gsettings", "get", "org.gnome.system.proxy.socks", "host"], timeout=3.0
        )
        port_proc = self._run(
            ["gsettings", "get", "org.gnome.system.proxy.socks", "port"], timeout=3.0
        )
        host = host_proc.stdout.strip().strip("'") or "127.0.0.1"
        port = port_proc.stdout.strip() or str(self.config.socks_port)
        return True, f"socks5://{host}:{port}"

    def set_system_proxy(
        self,
        enable: bool,
        socks_host: str = "127.0.0.1",
        socks_port: int = 1080,
        http_port: int = 8080,
    ) -> tuple[bool, str]:
        if not shutil.which("gsettings"):
            return (
                False,
                "GNOME gsettings not found on this desktop. Use 'Launch Browser with DoubleWiFi' "
                f"or export ALL_PROXY=socks5h://{socks_host}:{socks_port}",
            )

        if enable:
            if "linux_gnome_proxy" not in self.config.system_state_backup:
                prev_mode = self._run(
                    ["gsettings", "get", "org.gnome.system.proxy", "mode"], timeout=3.0
                ).stdout.strip().strip("'")
                self.config.system_state_backup["linux_gnome_proxy"] = {
                    "mode": prev_mode or "none"
                }
                self.config.save()

            cmds = [
                ["gsettings", "set", "org.gnome.system.proxy", "mode", "manual"],
                ["gsettings", "set", "org.gnome.system.proxy.socks", "host", socks_host],
                ["gsettings", "set", "org.gnome.system.proxy.socks", "port", str(socks_port)],
                ["gsettings", "set", "org.gnome.system.proxy.http", "host", socks_host],
                ["gsettings", "set", "org.gnome.system.proxy.http", "port", str(http_port)],
                ["gsettings", "set", "org.gnome.system.proxy.https", "host", socks_host],
                ["gsettings", "set", "org.gnome.system.proxy.https", "port", str(http_port)],
            ]
            for cmd in cmds:
                p = self._run(cmd, timeout=3.0)
                if p.returncode != 0:
                    return False, (p.stderr or "Failed to update GNOME proxy").strip()
            return True, f"Enabled Linux desktop proxy ({socks_host}:{socks_port} / {http_port})."

        backup = self.config.system_state_backup.pop("linux_gnome_proxy", None)
        restore_mode = backup.get("mode", "none") if isinstance(backup, dict) else "none"
        p = self._run(
            ["gsettings", "set", "org.gnome.system.proxy", "mode", restore_mode],
            timeout=3.0,
        )
        self.config.save()
        if p.returncode == 0:
            return True, f"Restored Linux desktop proxy mode to '{restore_mode}'."
        return False, (p.stderr or "Failed to restore GNOME proxy").strip()

    def launch_browser_with_proxy(
        self, socks_port: int, http_port: int, url: str = ""
    ) -> tuple[bool, str]:
        chromium_bins = [
            "google-chrome",
            "chromium",
            "chromium-browser",
            "brave-browser",
            "microsoft-edge",
            "vivaldi",
        ]
        profile_dir = get_config_dir() / "browser-profile"
        for binary in chromium_bins:
            path = shutil.which(binary)
            if path:
                profile_dir.mkdir(parents=True, exist_ok=True)
                args = [
                    path,
                    f"--user-data-dir={profile_dir}",
                    f"--proxy-server=socks5://127.0.0.1:{socks_port}",
                    "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1",
                    "--no-first-run",
                ]
                if url:
                    args.append(url)
                subprocess.Popen(
                    args,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                return True, f"Launched {binary} routed through DoubleWiFi SOCKS5 (:{socks_port})."

        ff = shutil.which("firefox")
        if ff:
            ff_profile = get_config_dir() / "firefox-profile"
            ff_profile.mkdir(parents=True, exist_ok=True)
            user_js = (
                'user_pref("network.proxy.type", 1);\n'
                'user_pref("network.proxy.socks", "127.0.0.1");\n'
                f'user_pref("network.proxy.socks_port", {int(socks_port)});\n'
                'user_pref("network.proxy.socks_version", 5);\n'
                'user_pref("network.proxy.socks_remote_dns", true);\n'
            )
            (ff_profile / "user.js").write_text(user_js, encoding="utf-8")
            args = [ff, "--no-remote", "--profile", str(ff_profile)]
            if url:
                args.append(url)
            subprocess.Popen(
                args,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return True, f"Launched Firefox routed through DoubleWiFi SOCKS5 (:{socks_port})."

        return False, "No supported browser (Chrome/Chromium/Brave/Edge/Firefox) found in PATH."

    def fix_simultaneous_connections(self) -> tuple[bool, str]:
        return (
            True,
            "Linux supports simultaneous Wi-Fi, Ethernet, and USB tethering natively; "
            "use 'Apply Policy Routing' if 2+ interfaces are connected.",
        )
