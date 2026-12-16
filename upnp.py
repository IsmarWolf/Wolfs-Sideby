"""Optional: asks the home router (UPnP) to forward the room's port, so a
friend in another city can connect without you opening the port by hand.
Only runs when the host ticks the box. Many Brazilian ISPs use CGNAT; in
that case no port forward can work and we say so."""
from __future__ import annotations

import ipaddress
import re
import socket
import urllib.parse as up
import urllib.request
import xml.etree.ElementTree as ET

SSDP_ADDR = ("239.255.255.250", 1900)
SEARCH_TARGETS = (
    "urn:schemas-upnp-org:device:InternetGatewayDevice:1",
    "urn:schemas-upnp-org:service:WANIPConnection:1",
    "urn:schemas-upnp-org:service:WANIPConnection:2",
    "urn:schemas-upnp-org:service:WANPPPConnection:1",
)


def is_public_ip(ip: str | None) -> bool:
    try:
        a = ipaddress.ip_address(ip or "")
    except ValueError:
        return False
    cgnat = ipaddress.ip_network("100.64.0.0/10")
    return a.is_global and a not in cgnat


def _discover(timeout: float = 2.5) -> list[str]:
    found: list[str] = []
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    sock.settimeout(timeout)
    sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
    try:
        for st in SEARCH_TARGETS:
            msg = (
                "M-SEARCH * HTTP/1.1\r\n"
                f"HOST: {SSDP_ADDR[0]}:{SSDP_ADDR[1]}\r\n"
                'MAN: "ssdp:discover"\r\nMX: 2\r\n'
                f"ST: {st}\r\n\r\n"
            )
            sock.sendto(msg.encode(), SSDP_ADDR)
        while True:
            try:
                data, _ = sock.recvfrom(4096)
            except socket.timeout:
                break
            m = re.search(rb"(?im)^location:\s*(\S+)", data)
            if m:
                loc = m.group(1).decode(errors="ignore")
                if loc not in found:
                    found.append(loc)
    finally:
        sock.close()
    return found


def _control_url(location: str) -> tuple[str, str] | None:
    with urllib.request.urlopen(location, timeout=4) as r:
        xml = r.read()
    root = ET.fromstring(xml)
    ns = {"d": root.tag.split("}")[0].strip("{")} if root.tag.startswith("{") else {}
    pre = "d:" if ns else ""
    base_el = root.find(f"{pre}URLBase", ns)
    base = base_el.text.strip() if base_el is not None and base_el.text else location
    for svc in root.iter(f"{{{ns['d']}}}service" if ns else "service"):
        st = svc.find(f"{pre}serviceType", ns)
        cu = svc.find(f"{pre}controlURL", ns)
        if st is None or cu is None or not st.text or not cu.text:
            continue
        if "WANIPConnection" in st.text or "WANPPPConnection" in st.text:
            return up.urljoin(base, cu.text.strip()), st.text.strip()
    return None


def _soap(url: str, service: str, action: str, args: dict) -> str:
    body_args = "".join(f"<{k}>{v}</{k}>" for k, v in args.items())
    body = (
        '<?xml version="1.0"?>'
        '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
        's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
        f'<u:{action} xmlns:u="{service}">{body_args}</u:{action}>'
        "</s:Body></s:Envelope>"
    ).encode()
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": 'text/xml; charset="utf-8"',
            "SOAPAction": f'"{service}#{action}"',
        },
    )
    with urllib.request.urlopen(req, timeout=5) as r:
        return r.read().decode(errors="ignore")


def _local_ip_towards(host: str) -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((host, 1900))
        return s.getsockname()[0]
    finally:
        s.close()


class PortMapping:
    def __init__(self) -> None:
        self.url = self.service = None
        self.port: int | None = None
        self.external_ip: str | None = None

    def open(self, port: int) -> dict:
        """Blocking. Returns {"ok": bool, "text": str, "external_ip": str|None}."""
        locations = _discover()
        if not locations:
            return {"ok": False, "text": "O roteador não respondeu ao UPnP (pode estar desligado nele).",
                    "external_ip": None}
        last_err = ""
        for loc in locations:
            try:
                ctl = _control_url(loc)
                if not ctl:
                    continue
                url, service = ctl
                host = up.urlparse(url).hostname or ""
                internal = _local_ip_towards(host)
                try:
                    xml = _soap(url, service, "GetExternalIPAddress", {})
                    m = re.search(r"<NewExternalIPAddress>([^<]*)<", xml)
                    self.external_ip = m.group(1).strip() if m else None
                except Exception:
                    self.external_ip = None
                for lease in (0, 86400):
                    try:
                        _soap(url, service, "AddPortMapping", {
                            "NewRemoteHost": "",
                            "NewExternalPort": port,
                            "NewProtocol": "TCP",
                            "NewInternalPort": port,
                            "NewInternalClient": internal,
                            "NewEnabled": 1,
                            "NewPortMappingDescription": "Synko",
                            "NewLeaseDuration": lease,
                        })
                        self.url, self.service, self.port = url, service, port
                        if self.external_ip and not is_public_ip(self.external_ip):
                            return {"ok": False, "external_ip": self.external_ip,
                                    "text": "Porta aberta no roteador, mas sua internet usa CGNAT "
                                            "(IP compartilhado da operadora). Use o Radmin VPN, "
                                            "Tailscale ou ZeroTier (veja o LEIA-ME)."}
                        return {"ok": True, "external_ip": self.external_ip,
                                "text": f"Porta {port} aberta no roteador."}
                    except Exception as e:
                        last_err = str(e)
            except Exception as e:
                last_err = str(e)
        return {"ok": False, "external_ip": self.external_ip,
                "text": "O roteador recusou abrir a porta" + (f" ({last_err[:80]})" if last_err else "") + "."}

    def close(self) -> None:
        if not (self.url and self.port):
            return
        try:
            _soap(self.url, self.service, "DeletePortMapping",
                  {"NewRemoteHost": "", "NewExternalPort": self.port, "NewProtocol": "TCP"})
        except Exception:
            pass
        self.url = None
