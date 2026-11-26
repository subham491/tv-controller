#!/usr/bin/env python3
"""
Samsung TV Finder
-----------------
Finds Samsung TVs on your local Wi-Fi / LAN. Python 3.8+, standard library only.

How it looks:
  1. SSDP/UPnP discovery  - asks the network "any Samsung TVs here?"
  2. Subnet scan          - probes every address on your /24 for Samsung's
                            TV API (port 8001/8002) and the legacy port 55000

Usage:
  python3 samsung_tv_finder.py                  # auto-detect your network
  python3 samsung_tv_finder.py --subnet 192.168.1.0/24
  python3 samsung_tv_finder.py --json           # machine-readable output
"""
import argparse
import concurrent.futures as cf
import ipaddress
import json
import re
import socket
import sys
import threading
import time
import urllib.request
import xml.etree.ElementTree as ET

SSDP_ADDR = ("239.255.255.250", 1900)
SSDP_TARGETS = [
    "urn:samsung.com:device:RemoteControlReceiver:1",
    "urn:dial-multiscreen-org:service:dial:1",
    "urn:schemas-upnp-org:device:MediaRenderer:1",
]
TV_PORTS = {8001: "Tizen API (http)", 8002: "Tizen API (https)", 55000: "Legacy remote"}

# Never route LAN requests through an HTTP proxy
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def http_get(url, timeout):
    req = urllib.request.Request(url, headers={"User-Agent": "samsung-tv-finder/1.0"})
    with _opener.open(req, timeout=timeout) as r:
        return r.read()


def local_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))  # no packet is actually sent
        return s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()


def port_open(ip, port, timeout):
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return True
    except OSError:
        return False


# ---------------------------------------------------------------- SSDP
def ssdp_discover(wait=3.0):
    found = {}  # ip -> location url
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
    sock.settimeout(0.5)
    for st in SSDP_TARGETS:
        msg = (
            "M-SEARCH * HTTP/1.1\r\n"
            "HOST: 239.255.255.250:1900\r\n"
            'MAN: "ssdp:discover"\r\n'
            "MX: 2\r\n"
            f"ST: {st}\r\n\r\n"
        ).encode()
        try:
            sock.sendto(msg, SSDP_ADDR)
        except OSError:
            pass
    end = time.time() + wait
    while time.time() < end:
        try:
            data, addr = sock.recvfrom(65507)
        except socket.timeout:
            continue
        except OSError:
            break
        m = re.search(r"^location:\s*(\S+)", data.decode(errors="ignore"), re.I | re.M)
        if m:
            found.setdefault(addr[0], set()).add(m.group(1))
    sock.close()
    return found


def parse_upnp_description(xml_bytes):
    root = ET.fromstring(xml_bytes)
    info = {}
    for el in root.iter():
        tag = el.tag.split("}")[-1]
        if tag in ("friendlyName", "manufacturer", "modelName", "modelNumber", "deviceType") \
                and tag not in info and el.text:
            info[tag] = el.text.strip()
    return info


def check_ssdp_device(ip, locations, timeout):
    for loc in locations:
        try:
            info = parse_upnp_description(http_get(loc, timeout))
        except Exception:
            continue
        if "samsung" in info.get("manufacturer", "").lower():
            return info
    return None


# ---------------------------------------------------------------- Subnet probe
def probe_tv_api(ip, timeout):
    """Samsung Tizen TVs (2016+) answer GET http://IP:8001/api/v2/ with JSON."""
    try:
        data = json.loads(http_get(f"http://{ip}:8001/api/v2/", timeout))
    except Exception:
        return None
    dev = data.get("device", {}) or {}
    blob = json.dumps(data).lower()
    if "samsung" not in blob and dev.get("OS", "").lower() != "tizen":
        return None
    return {
        "name": dev.get("name") or data.get("name"),
        "model": dev.get("modelName") or dev.get("model"),
        "mac": dev.get("wifiMac"),
        "power": dev.get("PowerState"),
        "os": dev.get("OS"),
        "network": dev.get("networkType"),
        "resolution": dev.get("resolution"),
    }


def scan_host(ip, timeout):
    open_ports = [p for p in TV_PORTS if port_open(ip, p, timeout)]
    if not open_ports:
        return None
    result = {"ip": ip, "ports": open_ports, "found_by": ["subnet scan"]}
    if 8001 in open_ports:
        api = probe_tv_api(ip, timeout * 3)
        if api:
            result.update(api)
            result["confidence"] = "confirmed"
            return result
    if 55000 in open_ports:
        result["confidence"] = "likely (older Samsung TV)"
        return result
    result["confidence"] = "possible"
    return result


def hosts_for(subnet):
    net = ipaddress.ip_network(subnet, strict=False)
    return [str(h) for h in net.hosts()] or [str(net.network_address)]


# ---------------------------------------------------------------- Main
def main():
    ap = argparse.ArgumentParser(description="Find Samsung TVs on your local network.")
    ap.add_argument("--subnet", help="e.g. 192.168.1.0/24 (default: your network's /24)")
    ap.add_argument("--timeout", type=float, default=0.6, help="per-connection timeout, seconds")
    ap.add_argument("--workers", type=int, default=128)
    ap.add_argument("--no-ssdp", action="store_true", help="skip UPnP discovery")
    ap.add_argument("--json", action="store_true", help="print JSON")
    args = ap.parse_args()

    if args.subnet:
        subnet = args.subnet
    else:
        ip = local_ip()
        if not ip or ip.startswith("127."):
            sys.exit("Couldn't detect your network. Are you on Wi-Fi? Try --subnet 192.168.1.0/24")
        subnet = str(ipaddress.ip_network(f"{ip}/24", strict=False))

    log = (lambda *a: None) if args.json else (lambda *a: print(*a, file=sys.stderr))
    log(f"Scanning {subnet} for Samsung TVs...")

    tvs = {}
    ssdp_hits = {}
    t = None
    if not args.no_ssdp:
        t = threading.Thread(target=lambda: ssdp_hits.update(ssdp_discover()))
        t.start()

    hosts = hosts_for(subnet)
    with cf.ThreadPoolExecutor(max_workers=args.workers) as ex:
        for res in ex.map(lambda h: scan_host(h, args.timeout), hosts):
            if res and res["confidence"] != "possible":
                tvs[res["ip"]] = res
            elif res:
                tvs.setdefault(res["ip"], res)

    if t:
        t.join()
        for ip, locs in ssdp_hits.items():
            info = check_ssdp_device(ip, locs, 2)
            if not info:
                continue
            entry = tvs.setdefault(ip, {"ip": ip, "ports": [], "found_by": []})
            entry["found_by"].append("UPnP")
            entry.setdefault("name", None)
            entry["name"] = entry.get("name") or info.get("friendlyName")
            entry["model"] = entry.get("model") or info.get("modelName")
            is_tv = "[tv]" in (info.get("friendlyName") or "").lower() \
                or "remotecontrolreceiver" in info.get("deviceType", "").lower()
            if entry.get("confidence") != "confirmed":
                entry["confidence"] = "confirmed" if is_tv else "Samsung device (maybe not a TV)"

    # Drop "possible" hosts (port open, nothing Samsung-specific) unless UPnP backed them
    results = sorted(
        (v for v in tvs.values() if v.get("confidence") != "possible"),
        key=lambda v: tuple(int(x) for x in v["ip"].split(".")),
    )

    if args.json:
        print(json.dumps(results, indent=2))
        return

    if not results:
        print("\nNo Samsung TV found.")
        print("  - Make sure the TV is ON (not standby) and on the same Wi-Fi as this device.")
        print("  - Guest networks and 'AP isolation' on the router block discovery.")
        print("  - If your network isn't a /24, pass it explicitly: --subnet 192.168.0.0/22")
        return

    print(f"\nFound {len(results)} Samsung TV(s):\n")
    for r in results:
        print(f"  {r.get('name') or 'Samsung TV'}")
        print(f"    IP address : {r['ip']}")
        if r.get("model"):
            print(f"    Model      : {r['model']}")
        if r.get("mac"):
            print(f"    Wi-Fi MAC  : {r['mac']}")
        if r.get("power"):
            print(f"    Power      : {r['power']}")
        if r.get("ports"):
            print(f"    Open ports : {', '.join(f'{p} ({TV_PORTS[p]})' for p in r['ports'])}")
        print(f"    Status     : {r['confidence']}  (via {', '.join(r['found_by'])})")
        if 8001 in r.get("ports", []):
            print(f"    Check it   : http://{r['ip']}:8001/api/v2/")
        print()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
