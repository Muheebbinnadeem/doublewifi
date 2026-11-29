"""Windows networking backend using netsh, PowerShell NetTCPIP, winreg, and IP_UNICAST_IF."""

from __future__ import annotations

import ctypes
import json
import os
import platform
import re
import shutil
import socket
import struct
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape

from ..config import AppConfig, get_config_dir
from ..models import NetworkInterface, PlatformDiagnostics, WifiNetwork
from .base import PlatformBackend

IP_UNICAST_IF = getattr(socket, "IP_UNICAST_IF", 31)

_IGNORED_DESC_KEYWORDS = (
    "loopback",
    "hyper-v virtual",
    "vmware virtual",
    "virtualbox",
    "npcap",
    "kernel debug",
    "wan miniport",
    "bluetooth device (personal area network)",
    "teredo",
    "6to4",
    "ip-https",
)

_USB_TETHER_KEYWORDS = (
    "rndis",
    "remote ndis",
    "usb",
    "apple mobile device",
    "samsung",
    "android",
    "mobile broadband",
    "tether",
)


def parse_netsh_wlan_interfaces(output: str) -> dict[str, dict[str, Any]]:
    """Parse `netsh wlan show interfaces` into {adapter_name: {ssid, signal, mac, state}}."""
    adapters: dict[str, dict[str, Any]] = {}
    current_name: str | None = None
    current: dict[str, Any] = {}

    def flush() -> None:
        nonlocal current_name, current
        if current_name:
            adapters[current_name] = dict(current)
        current_name = None
        current = {}

    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if ":" not in line:
            continue
        key, val = line.split(":", 1)
        key_l = key.strip().lower()
        val_s = val.strip()

        if key_l == "name":
            flush()
            current_name = val_s
        elif current_name:
            if key_l == "state":
                current["state"] = val_s.lower()
            elif key_l == "ssid":
                current["ssid"] = val_s
            elif key_l == "physical address":
                current["mac"] = val_s
            elif key_l == "signal":
                m = re.search(r"(\d+)\s*%", val_s)
                if m:
                    current["signal"] = int(m.group(1))
    flush()
    return adapters


def parse_netsh_wlan_networks(
    output: str, active_ssid: str | None = None
) -> list[WifiNetwork]:
    """Parse `netsh wlan show networks mode=bssid` output into deduplicated WifiNetwork list."""
    best: dict[str, WifiNetwork] = {}
    cur_ssid: str | None = None
    cur_auth = ""
    cur_enc = ""
    cur_bssid = ""
    cur_sig = 0
    cur_chan = ""
    cur_band = ""

    def commit_bssid() -> None:
        if not cur_ssid:
            return
        sec = cur_auth or "Open"
        if cur_enc and cur_enc.lower() != "none":
            sec = f"{cur_auth} ({cur_enc})" if cur_auth else cur_enc
        in_use = bool(active_ssid and cur_ssid == active_ssid)
        net = WifiNetwork(
            ssid=cur_ssid,
            bssid=cur_bssid,
            signal_percent=cur_sig,
            security=sec,
            channel=cur_chan,
            band=cur_band,
            in_use=in_use,
        )
        prev = best.get(cur_ssid)
        if prev is None or net.signal_percent > prev.signal_percent:
            best[cur_ssid] = net

    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line or ":" not in line:
            continue
        key, val = line.split(":", 1)
        k = key.strip().lower()
        v = val.strip()

        if re.match(r"^ssid\s+\d+$", k):
            commit_bssid()
            cur_ssid = v if v else None
            cur_auth = ""
            cur_enc = ""
            cur_bssid = ""
            cur_sig = 0
            cur_chan = ""
            cur_band = ""
        elif k == "authentication":
            cur_auth = v
        elif k == "encryption":
            cur_enc = v
        elif re.match(r"^bssid\s+\d+$", k):
            if cur_bssid:
                commit_bssid()
            cur_bssid = v
            cur_sig = 0
            cur_chan = ""
            cur_band = ""
        elif k == "signal":
            m = re.search(r"(\d+)\s*%", v)
            cur_sig = int(m.group(1)) if m else 0
        elif k == "channel":
            cur_chan = v
            try:
                ch = int(v)
                cur_band = "2.4 GHz" if ch <= 14 else ("5 GHz" if ch <= 177 else "6 GHz")
            except ValueError:
                cur_band = ""
        elif k == "band" and not cur_band:
            cur_band = v

    commit_bssid()
    return sorted(
        best.values(),
        key=lambda n: (not n.in_use, -n.signal_percent, n.ssid.lower()),
    )


class WindowsPlatformBackend(PlatformBackend):
    """Windows implementation for multi-Wi-Fi/Ethernet combining and Wi-Fi management."""

    def __init__(self, config: AppConfig) -> None:
        super().__init__(config)
        self._ps_lock = threading.Lock()
        self._ps_proc: subprocess.Popen[str] | None = None
        try:
            import psutil  # type: ignore

            self._psutil = psutil
        except ImportError:
            self._psutil = None

    def close(self) -> None:
        with self._ps_lock:
            if self._ps_proc is not None:
                try:
                    self._ps_proc.kill()
                except OSError:
                    pass
                self._ps_proc = None

    def is_admin(self) -> bool:
        try:
            return bool(ctypes.windll.shell32.IsUserAnAdmin())  # type: ignore[attr-defined]
        except Exception:
            return False

    @staticmethod
    def _no_window_flags() -> int:
        return getattr(subprocess, "CREATE_NO_WINDOW", 0)

    def _run_ps(self, script: str, timeout: float = 12.0) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                script,
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
            creationflags=self._no_window_flags(),
            check=False,
        )

    def _run_cmd(self, cmd: list[str], timeout: float = 12.0) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            creationflags=self._no_window_flags(),
            check=False,
        )

    def _ensure_ps_worker(self) -> subprocess.Popen[str]:
        if self._ps_proc is not None and self._ps_proc.poll() is None:
            return self._ps_proc
        self._ps_proc = subprocess.Popen(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                "-",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            creationflags=self._no_window_flags(),
        )
        return self._ps_proc

    def get_io_counters(self) -> dict[str, tuple[int, int]]:
        if self._psutil is not None:
            try:
                raw = self._psutil.net_io_counters(pernic=True)
                return {k: (int(v.bytes_recv), int(v.bytes_sent)) for k, v in raw.items()}
            except Exception:
                pass

        with self._ps_lock:
            try:
                proc = self._ensure_ps_worker()
                assert proc.stdin and proc.stdout
                marker = "__DW_END__"
                cmd = (
                    "$s = @(Get-NetAdapterStatistics | Select-Object Name,ReceivedBytes,SentBytes);"
                    "$s | ConvertTo-Json -Compress;"
                    f"Write-Output '{marker}'\n"
                )
                proc.stdin.write(cmd)
                proc.stdin.flush()
                lines: list[str] = []
                while True:
                    line = proc.stdout.readline()
                    if not line:
                        break
                    s = line.strip()
                    if s == marker:
                        break
                    if s:
                        lines.append(s)
                if not lines:
                    return {}
                data = json.loads("".join(lines))
                if isinstance(data, dict):
                    data = [data]
                result: dict[str, tuple[int, int]] = {}
                for row in data:
                    name = row.get("Name")
                    if name:
                        result[name] = (
                            int(row.get("ReceivedBytes") or 0),
                            int(row.get("SentBytes") or 0),
                        )
                return result
            except Exception:
                self.close()
                return {}

    def list_interfaces(self) -> list[NetworkInterface]:
        ps_script = r"""
$adapters = Get-NetAdapter | Where-Object { $_.Status -ne 'Not Present' }
$ips = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue
$routes = Get-NetRoute -DestinationPrefix '0.0.0.0/0' -AddressFamily IPv4 -ErrorAction SilentlyContinue
$ifaces = Get-NetIPInterface -AddressFamily IPv4 -ErrorAction SilentlyContinue

$out = foreach ($a in $adapters) {
    $ip = $ips | Where-Object { $_.InterfaceIndex -eq $a.ifIndex -and $_.IPAddress -notlike '169.254.*' -and $_.IPAddress -ne '127.0.0.1' } | Select-Object -First 1
    $rt = $routes | Where-Object { $_.InterfaceIndex -eq $a.ifIndex } | Sort-Object RouteMetric | Select-Object -First 1
    $ni = $ifaces | Where-Object { $_.InterfaceIndex -eq $a.ifIndex } | Select-Object -First 1
    [PSCustomObject]@{
        Name = $a.Name
        Description = $a.InterfaceDescription
        ifIndex = [int]$a.ifIndex
        Status = [string]$a.Status
        MacAddress = [string]$a.MacAddress
        MediaType = [string]$a.MediaType
        PhysicalMediaType = [string]$a.PhysicalMediaType
        IPv4 = if ($ip) { [string]$ip.IPAddress } else { $null }
        PrefixLength = if ($ip) { [int]$ip.PrefixLength } else { $null }
        Gateway = if ($rt) { [string]$rt.NextHop } else { $null }
        Metric = if ($ni) { [int]$ni.InterfaceMetric } else { $null }
    }
}
@($out) | ConvertTo-Json -Compress
"""
        proc = self._run_ps(ps_script, timeout=12.0)
        try:
            items = json.loads(proc.stdout or "[]")
        except json.JSONDecodeError:
            items = []
        if isinstance(items, dict):
            items = [items]

        wlan_proc = self._run_cmd(["netsh", "wlan", "show", "interfaces"], timeout=6.0)
        wlan_map = (
            parse_netsh_wlan_interfaces(wlan_proc.stdout)
            if wlan_proc.returncode == 0
            else {}
        )
        io_map = self.get_io_counters()

        result: list[NetworkInterface] = []
        for item in items:
            name = str(item.get("Name") or "")
            desc = str(item.get("Description") or "")
            if not name:
                continue
            desc_l = desc.lower()
            name_l = name.lower()
            if any(k in desc_l or k in name_l for k in _IGNORED_DESC_KEYWORDS):
                continue

            phys = str(item.get("PhysicalMediaType") or "").lower()
            media = str(item.get("MediaType") or "").lower()
            if (
                name in wlan_map
                or "802.11" in media
                or "wireless" in phys
                or "wi-fi" in name_l
                or "wifi" in name_l
            ):
                iface_type = "wifi"
            elif any(k in desc_l or k in name_l for k in _USB_TETHER_KEYWORDS):
                iface_type = "usb_tether"
            elif "802.3" in media or "802.3" in phys or "ethernet" in name_l:
                iface_type = "ethernet"
            else:
                iface_type = "other"

            is_up = str(item.get("Status") or "").lower() == "up"
            ipv4 = item.get("IPv4")
            gw = item.get("Gateway")
            if gw == "0.0.0.0":
                gw = None

            w_info = wlan_map.get(name, {})
            ssid = w_info.get("ssid") if w_info.get("state") == "connected" else None
            sig = w_info.get("signal")
            rx_tot, tx_tot = io_map.get(name, (0, 0))
            pref = self.config.get_interface_pref(name)
            ifindex = int(item.get("ifIndex") or 0)

            result.append(
                NetworkInterface(
                    id=name,
                    display_name=f"{name} ({ssid})" if ssid else name,
                    ifindex=ifindex,
                    iface_type=iface_type,  # type: ignore[arg-type]
                    is_up=is_up,
                    has_internet=bool(is_up and ipv4 and gw),
                    ipv4=ipv4,
                    prefix_len=item.get("PrefixLength"),
                    gateway=gw,
                    mac=item.get("MacAddress") or w_info.get("mac"),
                    ssid=ssid,
                    signal_percent=sig,
                    metric=item.get("Metric"),
                    policy_routed=bool(ifindex > 0 and ipv4),
                    role=pref.role,
                    weight=pref.weight,
                    rx_bytes_total=rx_tot,
                    tx_bytes_total=tx_tot,
                    driver_note=desc[:64] if desc else None,
                )
            )

        result.sort(key=lambda i: (not i.is_routable, i.iface_type, i.id))
        return result

    def scan_wifi(self, iface_id: str) -> list[WifiNetwork]:
        wlan_info = self._run_cmd(["netsh", "wlan", "show", "interfaces"], timeout=5.0)
        active_ssid = None
        if wlan_info.returncode == 0:
            active_ssid = parse_netsh_wlan_interfaces(wlan_info.stdout).get(iface_id, {}).get("ssid")

        proc = self._run_cmd(
            ["netsh", "wlan", "show", "networks", "mode=bssid", f"interface={iface_id}"],
            timeout=10.0,
        )
        if proc.returncode != 0:
            return []
        return parse_netsh_wlan_networks(proc.stdout, active_ssid=active_ssid)

    def _detect_security_for_ssid(self, iface_id: str, ssid: str) -> tuple[str, str]:
        for net in self.scan_wifi(iface_id):
            if net.ssid == ssid:
                sec_l = net.security.lower()
                if "wpa3" in sec_l:
                    return "WPA3SAE", "AES"
                if "open" in sec_l:
                    return "open", "none"
                if "wpa" in sec_l:
                    return "WPA2PSK", "AES"
        return "WPA2PSK", "AES"

    def connect_wifi(
        self, iface_id: str, ssid: str, password: str | None = None
    ) -> tuple[bool, str]:
        if password is None:
            # Try connecting using existing saved Windows WLAN profile
            proc = self._run_cmd(
                ["netsh", "wlan", "connect", f"name={ssid}", f"interface={iface_id}"],
                timeout=15.0,
            )
            if proc.returncode == 0:
                return True, f"Connected {iface_id} to '{ssid}'."

        auth, enc = self._detect_security_for_ssid(iface_id, ssid)
        ssid_xml = xml_escape(ssid)
        ssid_hex = ssid.encode("utf-8").hex().upper()

        if auth == "open":
            security_block = """
            <authEncryption>
                <authentication>open</authentication>
                <encryption>none</encryption>
                <useOneX>false</useOneX>
            </authEncryption>"""
        else:
            pw_xml = xml_escape(password or "")
            security_block = f"""
            <authEncryption>
                <authentication>{auth}</authentication>
                <encryption>{enc}</encryption>
                <useOneX>false</useOneX>
            </authEncryption>
            <sharedKey>
                <keyType>passPhrase</keyType>
                <protected>false</protected>
                <keyMaterial>{pw_xml}</keyMaterial>
            </sharedKey>"""

        profile_xml = f"""<?xml version="1.0"?>
<WLANProfile xmlns="http://www.microsoft.com/networking/WLAN/profile/v1">
    <name>{ssid_xml}</name>
    <SSIDConfig>
        <SSID>
            <hex>{ssid_hex}</hex>
            <name>{ssid_xml}</name>
        </SSID>
    </SSIDConfig>
    <connectionType>ESS</connectionType>
    <connectionMode>auto</connectionMode>
    <MSM>
        <security>{security_block}
        </security>
    </MSM>
</WLANProfile>"""

        tmp_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                "w", suffix=".xml", delete=False, encoding="utf-8"
            ) as tf:
                tf.write(profile_xml)
                tmp_path = tf.name

            add_proc = self._run_cmd(
                [
                    "netsh",
                    "wlan",
                    "add",
                    "profile",
                    f"filename={tmp_path}",
                    f"interface={iface_id}",
                    "user=current",
                ],
                timeout=10.0,
            )
            if add_proc.returncode != 0:
                return False, (add_proc.stderr or add_proc.stdout or "Failed to add profile").strip()

            conn_proc = self._run_cmd(
                ["netsh", "wlan", "connect", f"name={ssid}", f"interface={iface_id}"],
                timeout=15.0,
            )
            if conn_proc.returncode == 0:
                return True, f"Connected {iface_id} to '{ssid}'."
            return False, (conn_proc.stderr or conn_proc.stdout or "Failed to connect").strip()
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

    def disconnect_wifi(self, iface_id: str) -> tuple[bool, str]:
        proc = self._run_cmd(
            ["netsh", "wlan", "disconnect", f"interface={iface_id}"], timeout=8.0
        )
        if proc.returncode == 0:
            return True, f"Disconnected {iface_id}."
        return False, (proc.stderr or proc.stdout or "Disconnect failed").strip()

    def bind_socket_to_interface(
        self, sock: socket.socket, iface: NetworkInterface
    ) -> None:
        if iface.ifindex > 0:
            try:
                sock.setsockopt(
                    socket.IPPROTO_IP,
                    IP_UNICAST_IF,
                    struct.pack("!I", iface.ifindex),
                )
            except OSError:
                pass
        if iface.ipv4:
            sock.bind((iface.ipv4, 0))

    def _check_minimize_connections_blocking(self) -> bool | None:
        try:
            import winreg  # type: ignore

            key_path = r"SOFTWARE\Policies\Microsoft\Windows\WcmSvc\GroupPolicy"
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path) as k:
                val, _ = winreg.QueryValueEx(k, "fMinimizeConnections")
                return int(val) != 0
        except FileNotFoundError:
            # Default Windows behavior without policy override often minimizes simultaneous links
            return True
        except Exception:
            return None

    def get_diagnostics(
        self, interfaces: list[NetworkInterface]
    ) -> PlatformDiagnostics:
        routable = [i for i in interfaces if i.is_routable and i.role != "disabled"]
        wifi_count = sum(1 for i in interfaces if i.iface_type == "wifi")
        proxy_enabled, proxy_addr = self.get_system_proxy_status()
        blocking = self._check_minimize_connections_blocking()

        notes: list[str] = []
        if wifi_count == 1 and len(routable) < 2:
            notes.append(
                "1 Windows Wi-Fi adapter detected. Plug in a USB Wi-Fi dongle (Wi-Fi 2), "
                "Ethernet cable, or phone USB tethering to combine multiple connections."
            )
        if blocking:
            notes.append(
                "Windows 'Minimize simultaneous connections' policy is not disabled. "
                "Click 'Enable Simultaneous Wi-Fi + Ethernet' if Windows drops Wi-Fi when Ethernet connects."
            )

        return PlatformDiagnostics(
            os_name="Windows",
            os_release=platform.release(),
            is_admin=self.is_admin(),
            wifi_adapter_count=wifi_count,
            active_wan_count=len(routable),
            single_card_multi_sta_supported=False,
            policy_routing_ready=all(i.policy_routed for i in routable) if routable else True,
            ecmp_multipath_active=False,
            system_proxy_enabled=proxy_enabled,
            system_proxy_address=proxy_addr,
            windows_minimize_connections_blocking=blocking,
            notes=notes,
        )

    def apply_multi_wan_routing(
        self, interfaces: list[NetworkInterface], enable_ecmp: bool = False
    ) -> tuple[bool, str]:
        return self.fix_simultaneous_connections()

    def restore_routing(self) -> tuple[bool, str]:
        ok, msg = self.set_system_proxy(False)
        return True, f"Windows routing uses per-socket IP_UNICAST_IF (no kernel table edits needed). {msg}"

    def set_interface_metric(self, iface_id: str, metric: int) -> tuple[bool, str]:
        metric = max(1, min(9999, int(metric)))
        safe_id = iface_id.replace("'", "''")
        ps_cmd = (
            f"Set-NetIPInterface -InterfaceAlias '{safe_id}' -AddressFamily IPv4 "
            f"-AutomaticMetric Disabled -InterfaceMetric {metric}"
        )
        if self.is_admin():
            proc = self._run_ps(ps_cmd, timeout=10.0)
            if proc.returncode == 0:
                return True, f"Set metric of {iface_id} to {metric}."
            return False, (proc.stderr or proc.stdout).strip()

        elev = self._run_ps(
            f'Start-Process powershell -Verb RunAs -Wait -ArgumentList "-NoProfile -Command {ps_cmd}"',
            timeout=30.0,
        )
        if elev.returncode == 0:
            return True, f"Requested UAC elevation to set metric of {iface_id} to {metric}."
        return False, "Administrator privileges are required to change Windows adapter metrics."

    def get_system_proxy_status(self) -> tuple[bool, str | None]:
        try:
            import winreg  # type: ignore

            subkey = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey) as k:
                enabled, _ = winreg.QueryValueEx(k, "ProxyEnable")
                try:
                    server, _ = winreg.QueryValueEx(k, "ProxyServer")
                except FileNotFoundError:
                    server = None
                return bool(int(enabled)), str(server) if server else None
        except Exception:
            return False, None

    @staticmethod
    def _refresh_wininet() -> None:
        try:
            wininet = ctypes.WinDLL("wininet.dll")  # type: ignore[attr-defined]
            wininet.InternetSetOptionW(0, 39, 0, 0)  # INTERNET_OPTION_SETTINGS_CHANGED
            wininet.InternetSetOptionW(0, 37, 0, 0)  # INTERNET_OPTION_REFRESH
        except Exception:
            pass

    def set_system_proxy(
        self,
        enable: bool,
        socks_host: str = "127.0.0.1",
        socks_port: int = 1080,
        http_port: int = 8080,
    ) -> tuple[bool, str]:
        try:
            import winreg  # type: ignore

            subkey = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, subkey, 0, winreg.KEY_READ | winreg.KEY_WRITE
            ) as k:
                if enable:
                    if "win_proxy" not in self.config.system_state_backup:
                        try:
                            prev_en, _ = winreg.QueryValueEx(k, "ProxyEnable")
                        except FileNotFoundError:
                            prev_en = 0
                        try:
                            prev_srv, _ = winreg.QueryValueEx(k, "ProxyServer")
                        except FileNotFoundError:
                            prev_srv = ""
                        self.config.system_state_backup["win_proxy"] = {
                            "ProxyEnable": int(prev_en),
                            "ProxyServer": str(prev_srv),
                        }
                        self.config.save()

                    proxy_str = f"{socks_host}:{http_port}"
                    winreg.SetValueEx(k, "ProxyEnable", 0, winreg.REG_DWORD, 1)
                    winreg.SetValueEx(k, "ProxyServer", 0, winreg.REG_SZ, proxy_str)
                    self._refresh_wininet()
                    return True, f"Enabled Windows System Proxy ({proxy_str})."

                backup = self.config.system_state_backup.pop("win_proxy", None)
                prev_en = int(backup.get("ProxyEnable", 0)) if isinstance(backup, dict) else 0
                prev_srv = str(backup.get("ProxyServer", "")) if isinstance(backup, dict) else ""
                winreg.SetValueEx(k, "ProxyEnable", 0, winreg.REG_DWORD, prev_en)
                if prev_srv:
                    winreg.SetValueEx(k, "ProxyServer", 0, winreg.REG_SZ, prev_srv)
                self.config.save()
                self._refresh_wininet()
                return True, "Restored previous Windows System Proxy settings."
        except Exception as exc:
            return False, f"Failed to update Windows proxy registry: {exc}"

    def launch_browser_with_proxy(
        self, socks_port: int, http_port: int, url: str = ""
    ) -> tuple[bool, str]:
        local_app = os.environ.get("LOCALAPPDATA", "")
        prog_files = os.environ.get("ProgramFiles", r"C:\Program Files")
        prog_files_x86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")

        candidates = [
            Path(prog_files) / "Google/Chrome/Application/chrome.exe",
            Path(prog_files_x86) / "Google/Chrome/Application/chrome.exe",
            Path(local_app) / "Google/Chrome/Application/chrome.exe",
            Path(prog_files_x86) / "Microsoft/Edge/Application/msedge.exe",
            Path(prog_files) / "Microsoft/Edge/Application/msedge.exe",
            Path(prog_files) / "BraveSoftware/Brave-Browser/Application/brave.exe",
            Path(local_app) / "BraveSoftware/Brave-Browser/Application/brave.exe",
        ]
        profile_dir = get_config_dir() / "browser-profile"

        for exe in candidates:
            if exe.exists():
                profile_dir.mkdir(parents=True, exist_ok=True)
                args = [
                    str(exe),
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
                    creationflags=self._no_window_flags(),
                )
                return True, f"Launched {exe.name} with DoubleWiFi SOCKS5 proxy (:{socks_port})."

        for name in ("chrome", "msedge", "brave"):
            found = shutil.which(name)
            if found:
                profile_dir.mkdir(parents=True, exist_ok=True)
                args = [
                    found,
                    f"--user-data-dir={profile_dir}",
                    f"--proxy-server=socks5://127.0.0.1:{socks_port}",
                ]
                if url:
                    args.append(url)
                subprocess.Popen(args)
                return True, f"Launched {name} with DoubleWiFi proxy."

        return False, "Chrome, Edge, or Brave was not found. Use 'Enable Windows System Proxy' instead."

    def fix_simultaneous_connections(self) -> tuple[bool, str]:
        ps_fix = (
            "$path = 'HKLM:\\SOFTWARE\\Policies\\Microsoft\\Windows\\WcmSvc\\GroupPolicy';"
            "if (!(Test-Path $path)) { New-Item -Path $path -Force | Out-Null };"
            "Set-ItemProperty -Path $path -Name 'fMinimizeConnections' -Value 0 -Type DWord;"
            "Set-ItemProperty -Path $path -Name 'fBlockNonDomain' -Value 0 -Type DWord;"
        )
        if self.is_admin():
            proc = self._run_ps(ps_fix, timeout=10.0)
            if proc.returncode == 0:
                return True, "Enabled simultaneous Wi-Fi + Ethernet connections (fMinimizeConnections = 0)."
            return False, (proc.stderr or proc.stdout).strip()

        encoded_cmd = ps_fix.replace('"', '\\"')
        elev = self._run_ps(
            f'Start-Process powershell -Verb RunAs -Wait -ArgumentList "-NoProfile -ExecutionPolicy Bypass -Command {encoded_cmd}"',
            timeout=35.0,
        )
        if elev.returncode == 0:
            return True, "Updated Windows policy to keep Wi-Fi + Ethernet connected simultaneously."
        return False, "UAC elevation declined or failed. Run scripts\\windows\\enable-multi-wifi.ps1 as Administrator."
