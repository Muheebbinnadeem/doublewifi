"""Tests for Linux & Windows platform parsers, socket binding, and policy script generation."""

from __future__ import annotations

import socket
import struct
import unittest
from unittest.mock import MagicMock

from doublewifi.config import AppConfig
from doublewifi.models import NetworkInterface
from doublewifi.platform.linux import (
    LinuxPlatformBackend,
    channel_to_band,
    parse_proc_net_dev,
    split_nmcli_escaped,
)
from doublewifi.platform.windows import (
    IP_UNICAST_IF,
    WindowsPlatformBackend,
    parse_netsh_wlan_interfaces,
    parse_netsh_wlan_networks,
)


class TestPlatformParsers(unittest.TestCase):
    def test_split_nmcli_escaped(self) -> None:
        line = r"*:My\:Home WiFi:44\:A1\:91\:CB\:12\:71:149:82:WPA2"
        parts = split_nmcli_escaped(line)
        self.assertEqual(
            parts,
            ["*", "My:Home WiFi", "44:A1:91:CB:12:71", "149", "82", "WPA2"],
        )

    def test_channel_to_band(self) -> None:
        self.assertEqual(channel_to_band("6"), "2.4 GHz")
        self.assertEqual(channel_to_band("149"), "5 GHz")
        self.assertEqual(channel_to_band("195"), "6 GHz")
        self.assertEqual(channel_to_band("invalid"), "")

    def test_parse_proc_net_dev(self) -> None:
        sample = (
            "Inter-|   Receive                                                |  Transmit\n"
            " face |bytes    packets errs drop fifo frame compressed multicast|bytes    packets errs drop\n"
            "    lo: 12345  10 0 0 0 0 0 0 67890 10 0 0\n"
            "  wlan0: 987654321 5000 0 0 0 0 0 0 123456789 4000 0 0\n"
        )
        res = parse_proc_net_dev(sample)
        self.assertEqual(res["lo"], (12345, 67890))
        self.assertEqual(res["wlan0"], (987654321, 123456789))

    def test_parse_netsh_wlan_interfaces(self) -> None:
        sample = """
There are 2 interfaces on the system:

    Name                   : Wi-Fi
    Description            : Intel(R) Wi-Fi 6 AX201
    Physical address       : aa:bb:cc:dd:ee:01
    State                  : connected
    SSID                   : Office_5G
    Signal                 : 88%

    Name                   : Wi-Fi 2
    Description            : TP-Link USB Adapter
    Physical address       : aa:bb:cc:dd:ee:02
    State                  : connected
    SSID                   : PhoneHotspot
    Signal                 : 74%
"""
        parsed = parse_netsh_wlan_interfaces(sample)
        self.assertIn("Wi-Fi", parsed)
        self.assertIn("Wi-Fi 2", parsed)
        self.assertEqual(parsed["Wi-Fi"]["ssid"], "Office_5G")
        self.assertEqual(parsed["Wi-Fi"]["signal"], 88)
        self.assertEqual(parsed["Wi-Fi 2"]["ssid"], "PhoneHotspot")
        self.assertEqual(parsed["Wi-Fi 2"]["signal"], 74)

    def test_parse_netsh_wlan_networks(self) -> None:
        sample = """
SSID 1 : FiberHome
    Network type            : Infrastructure
    Authentication          : WPA2-Personal
    Encryption              : CCMP
    BSSID 1                 : 11:22:33:44:55:66
         Signal             : 92%
         Channel            : 36

SSID 2 : NeighborNet
    Network type            : Infrastructure
    Authentication          : WPA3-Personal
    Encryption              : GCMP
    BSSID 1                 : aa:bb:cc:11:22:33
         Signal             : 45%
         Channel            : 6
"""
        nets = parse_netsh_wlan_networks(sample, active_ssid="FiberHome")
        self.assertEqual(len(nets), 2)
        self.assertEqual(nets[0].ssid, "FiberHome")
        self.assertTrue(nets[0].in_use)
        self.assertEqual(nets[0].band, "5 GHz")
        self.assertEqual(nets[1].ssid, "NeighborNet")
        self.assertEqual(nets[1].band, "2.4 GHz")

    def test_windows_bind_socket_uses_ip_unicast_if_network_order(self) -> None:
        cfg = AppConfig()
        win = WindowsPlatformBackend(cfg)
        sock = MagicMock()
        iface = NetworkInterface(
            id="Wi-Fi 2",
            display_name="Wi-Fi 2",
            ifindex=14,
            ipv4="192.168.43.25",
            is_up=True,
        )
        win.bind_socket_to_interface(sock, iface)
        sock.setsockopt.assert_called_once_with(
            socket.IPPROTO_IP, IP_UNICAST_IF, struct.pack("!I", 14)
        )
        sock.bind.assert_called_once_with(("192.168.43.25", 0))

    def test_linux_policy_script_generation(self) -> None:
        cfg = AppConfig()
        lin = LinuxPlatformBackend(cfg)
        ifaces = [
            NetworkInterface(
                id="wlan0",
                display_name="wlan0",
                ifindex=2,
                is_up=True,
                ipv4="192.168.1.50",
                prefix_len=24,
                gateway="192.168.1.1",
                weight=6,
            ),
            NetworkInterface(
                id="eth0",
                display_name="eth0",
                ifindex=3,
                is_up=True,
                ipv4="10.0.0.12",
                prefix_len=24,
                gateway="10.0.0.1",
                weight=4,
            ),
        ]
        ok, script = lin._build_policy_script(ifaces, enable_ecmp=True)
        self.assertTrue(ok)
        self.assertIn("ip rule add from 192.168.1.50/32 table 101", script)
        self.assertIn("ip rule add from 10.0.0.12/32 table 102", script)
        self.assertIn("nexthop via 192.168.1.1 dev wlan0 weight 6", script)
        self.assertIn("nexthop via 10.0.0.1 dev eth0 weight 4", script)


if __name__ == "__main__":
    unittest.main()
