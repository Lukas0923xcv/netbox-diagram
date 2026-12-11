"""
OPNsense -> NetBox sync (read-only on the OPNsense side).

Reads interfaces, IPv4 addresses, VLANs and CARP VIPs from the OPNsense REST API
and writes them into NetBox as one device (FW-01). Only differences are saved,
nothing is deleted. Runs as a NetBox Custom Script (netbox-worker), no NetBox
API token needed.

Environment (netbox and netbox-worker, e.g. via /root/unifi-sync.env):
  OPNSENSE_URL     https://<OPNsense LAN address>
  OPNSENSE_KEY     API key of the OPNsense user netbox-read
  OPNSENSE_SECRET  API secret of that key

OPNsense privileges of netbox-read:
  Status: Interfaces, Interfaces: Virtual IPs: Settings, Interfaces: VLAN
"""

import base64
import ipaddress
import json
import os
import re
import ssl
import urllib.error
import urllib.request

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ObjectDoesNotExist
from django.db import transaction

from dcim.models import (
    Device, DeviceRole, DeviceType, Interface, Manufacturer, Site,
)
from extras.models import Tag
from extras.scripts import BooleanVar, Script
from ipam.models import FHRPGroup, FHRPGroupAssignment, IPAddress, Prefix, VLAN

try:  # NetBox >= 4.2
    from dcim.models import MACAddress
except ImportError:  # pragma: no cover
    MACAddress = None


# ---------------------------------------------------------------- settings
DEVICE_NAME = "FW-01"
SITE_NAME = "Zuhause"
MANUFACTURER = "Sophos"
DEVICE_TYPE = "SG135"
ROLE = "Firewall"
TAG = "opnsense-sync"
FHRP_PRIORITY = 100            # NetBox needs a value; no second CARP node exists
TIMEOUT = 15

# OPNsense pseudo interfaces that don't belong into NetBox
SKIP_IF = re.compile(r"^(lo|enc|pflog|pfsync|ovpn|wg|tun|tap|gif|gre)\d*$")


def slugify(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


class OPNsenseClient:
    def __init__(self, url, key, secret):
        self.url = url.rstrip("/")
        token = base64.b64encode(f"{key}:{secret}".encode()).decode()
        self.headers = {"Authorization": f"Basic {token}", "Accept": "application/json"}
        # The GUI certificate is issued for the firewall's host name, not for the IP.
        self.ctx = ssl.create_default_context()
        self.ctx.check_hostname = False
        self.ctx.verify_mode = ssl.CERT_NONE

    def get(self, path):
        req = urllib.request.Request(f"{self.url}/api/{path}", headers=self.headers)
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT, context=self.ctx) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"GET /api/{path} -> HTTP {e.code}") from None


def rows(data):
    """Grid answers are {"rows": [...]}, some endpoints return a plain list or dict."""
    if isinstance(data, dict) and "rows" in data:
        return data["rows"]
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        return [dict(v, _key=k) if isinstance(v, dict) else v for k, v in data.items()]
    return []


SECRET_KEYS = re.compile(r"pass|secret|psk|key$", re.I)


def redact(data):
    """Drop passwords and keys before anything is logged (CARP VIPs carry their password)."""
    if isinstance(data, dict):
        return {k: ("***" if SECRET_KEYS.search(k) else redact(v)) for k, v in data.items()}
    if isinstance(data, list):
        return [redact(v) for v in data]
    return data


def selected(value):
    """MVC option fields come as {"key": {"value": .., "selected": 1}} or as text."""
    if isinstance(value, dict):
        for k, v in value.items():
            if isinstance(v, dict) and str(v.get("selected")) == "1":
                return k
        return ""
    return str(value or "")


class OPNsenseSync(Script):
    class Meta:
        name = "OPNsense sync"
        description = "Reads FW-01 (interfaces, IPv4, VLANs, CARP VIPs) from OPNsense into NetBox"

    show_raw = BooleanVar(
        description="Log the raw API answers for debugging (passwords and keys shown as ***)",
        default=False, required=False,
    )

    # ------------------------------------------------------------ helpers
    @staticmethod
    def current(obj, field):
        try:
            return getattr(obj, field)
        except ObjectDoesNotExist:
            return None

    def save_if_changed(self, obj, fields, label):
        is_new = obj.pk is None
        changed = [f for f, v in fields.items() if self.current(obj, f) != v]
        if not is_new and not changed:
            return obj
        for f, v in fields.items():
            setattr(obj, f, v)
        obj.full_clean()
        obj.save()
        self.changes += 1
        if is_new:
            self.log_success(f"{label} created")
        else:
            self.log_success(f"{label} updated ({', '.join(changed)})")
        return obj

    def tag(self, obj):
        if not obj.tags.filter(pk=self.tag_obj.pk).exists():
            obj.tags.add(self.tag_obj)

    @staticmethod
    def get_or_new(cls, lookup, **defaults):
        obj = cls.objects.filter(**lookup).first()
        return obj or cls(**lookup, **defaults)

    # ------------------------------------------------------------ run
    def run(self, data, commit):
        url, key, secret = (os.environ.get(v) for v in ("OPNSENSE_URL", "OPNSENSE_KEY", "OPNSENSE_SECRET"))
        if not (url and key and secret):
            self.log_failure("OPNSENSE_URL / OPNSENSE_KEY / OPNSENSE_SECRET are not set in netbox-worker")
            return
        api = OPNsenseClient(url, key, secret)

        # ---- read OPNsense
        ifaces = rows(api.get("interfaces/overview/interfaces_info"))
        try:
            vips = rows(api.get("interfaces/vip_settings/search_item"))
        except RuntimeError as e:
            vips = []
            self.log_warning(f"CARP VIPs skipped: {e} (privilege Interfaces: Virtual IPs: Settings?)")
        try:
            vlans = rows(api.get("interfaces/vlan_settings/search_item"))
        except RuntimeError as e:
            vlans = []
            self.log_warning(f"VLANs skipped: {e} (privilege Interfaces: VLAN?)")

        if data.get("show_raw"):
            for name, d in (("interfaces", ifaces), ("vips", vips), ("vlans", vlans)):
                self.log_info(f"raw {name}: {json.dumps(redact(d))[:4000]}")

        self.changes = 0
        self.log_info(f"read {len(ifaces)} interfaces, {len(vips)} VIPs, {len(vlans)} VLANs from OPNsense")
        with transaction.atomic():
            self.sync(ifaces, vips, vlans)
        self.log_info(f"done: {self.changes} objects created or changed, {len(self.nb_if)} interfaces on {DEVICE_NAME}")

    # ------------------------------------------------------------ write NetBox
    def sync(self, ifaces, vips, vlans):
        site = Site.objects.filter(name=SITE_NAME).first()
        if not site:
            raise RuntimeError(f"Site {SITE_NAME} not found in NetBox")

        self.tag_obj = self.get_or_new(Tag, {"slug": TAG}, name=TAG)
        if not self.tag_obj.pk:
            self.tag_obj.save()

        mfr = self.get_or_new(Manufacturer, {"slug": slugify(MANUFACTURER)}, name=MANUFACTURER)
        if not mfr.pk:
            self.save_if_changed(mfr, {"name": MANUFACTURER}, f"Manufacturer {MANUFACTURER}")
        dtype = self.get_or_new(DeviceType, {"manufacturer": mfr, "slug": slugify(DEVICE_TYPE)}, model=DEVICE_TYPE)
        if not dtype.pk:
            self.save_if_changed(dtype, {"model": DEVICE_TYPE}, f"Device type {DEVICE_TYPE}")
        role = self.get_or_new(DeviceRole, {"slug": slugify(ROLE)}, name=ROLE)
        if not role.pk:
            self.save_if_changed(role, {"name": ROLE, "color": "f44336"}, f"Role {ROLE}")

        dev = Device.objects.filter(name=DEVICE_NAME, site=site).first() or Device(name=DEVICE_NAME, site=site)
        dev = self.save_if_changed(
            dev, {"device_type": dtype, "role": role, "status": "active"} if not dev.pk
            else {"role": role}, f"Device {DEVICE_NAME}",
        )
        self.tag(dev)

        # identifier (wan, lan, opt1 ...) and description (LAN2 ...) -> device name (igb0, vlan01 ...)
        by_ident, nb_if = {}, {}
        self.nb_if = nb_if
        vlan_parent = {}
        for r in vlans:
            vif = (r.get("vlanif") or "").split(" ")[0]
            if vif:
                vlan_parent[vif] = (selected(r.get("if")).split(" ")[0], int(r.get("tag") or 0), r.get("descr", ""))

        # VIP addresses also show up in the interface overview; they belong to the FHRP group
        vip_hosts = {str(r.get("subnet")) for r in vips if r.get("subnet")}

        # ---- interfaces + interface IPs
        for r in ifaces:
            name = r.get("device") or r.get("if") or ""
            if not name or SKIP_IF.match(name):
                self.log_debug(f"interface {name!r} skipped") if hasattr(self, "log_debug") else None
                continue
            ident = r.get("identifier") or r.get("_key") or ""
            descr = r.get("description") or ""
            for k in (ident, descr, descr.lower()):
                if k:
                    by_ident[k] = name
            is_vlan = name in vlan_parent or name.startswith("vlan")
            iface = Interface.objects.filter(device=dev, name=name).first() or Interface(device=dev, name=name)
            fields = {
                "type": "virtual" if is_vlan else (iface.type if iface.pk else "1000base-t"),
                "enabled": str(r.get("enabled", "1")).lower() not in ("0", "false"),
                "description": f"{descr} ({ident})" if descr and ident else descr or ident,
            }
            # Link-Status -> "Als verbunden markieren" (nur physische Ports, für netbox-port-vlan-view)
            link = str(r.get("status") or "").strip().lower()
            if not is_vlan and link and not iface.cable_id:
                fields["mark_connected"] = link in ("up", "active", "associated")
            nb_if[name] = self.save_if_changed(iface, fields, f"Interface {name}")
            self.set_mac(nb_if[name], r.get("macaddr") or r.get("macaddr_hw"))

            for cidr in self.ipv4_of(r):
                if str(ipaddress.ip_interface(cidr).ip) in vip_hosts:
                    continue
                self.assign_ip(cidr, nb_if[name], role="", descr=f"{DEVICE_NAME} {descr or name}")
                self.ensure_prefix(cidr, descr or name)

        # ---- VLANs: parent + untagged VLAN on vlanXX, tagged on the parent
        for vif, (parent, vid, vdescr) in vlan_parent.items():
            if vif not in nb_if or not vid:
                continue
            vlan = VLAN.objects.filter(vid=vid).order_by("pk").first()
            if not vlan:
                vlan = VLAN(vid=vid, name=vdescr or f"VLAN {vid}", status="active")
                self.save_if_changed(vlan, {"name": vlan.name}, f"VLAN {vid}")
            parent_if = nb_if.get(parent)
            self.save_if_changed(nb_if[vif], {"parent": parent_if, "mode": "access", "untagged_vlan": vlan},
                                 f"Interface {vif}")
            if parent_if:
                if parent_if.mode != "tagged":
                    self.save_if_changed(parent_if, {"mode": "tagged"}, f"Interface {parent}")
                if not parent_if.tagged_vlans.filter(pk=vlan.pk).exists():
                    parent_if.tagged_vlans.add(vlan)
                    self.log_success(f"Interface {parent}: VLAN {vid} tagged")

        # ---- CARP VIPs as FHRP groups
        for r in vips:
            if selected(r.get("mode")).lower() not in ("carp", ""):
                continue
            ifkey = selected(r.get("interface"))
            name = by_ident.get(ifkey) or by_ident.get(ifkey.lower())
            vhid = int(r.get("vhid") or 0)
            if not name or name not in nb_if or not vhid:
                self.log_warning(f"VIP {r.get('subnet')} skipped (interface {ifkey!r}, vhid {vhid})")
                continue
            cidr = f"{r.get('subnet')}/{r.get('subnet_bits') or 32}"
            grp = FHRPGroup.objects.filter(protocol="carp", group_id=vhid).first() or FHRPGroup(protocol="carp", group_id=vhid)
            grp = self.save_if_changed(grp, {"name": r.get("descr") or f"CARP {vhid}"}, f"FHRP CARP {vhid}")
            self.tag(grp)
            if not FHRPGroupAssignment.objects.filter(
                group=grp, interface_type=ContentType.objects.get_for_model(Interface),
                interface_id=nb_if[name].pk,
            ).exists():
                FHRPGroupAssignment(group=grp, interface=nb_if[name], priority=FHRP_PRIORITY).save()
                self.log_success(f"CARP {vhid} assigned to {name}")
            self.assign_ip(cidr, grp, role="carp", descr=f"{DEVICE_NAME} CARP VIP {r.get('descr') or ''}".strip())

        # ---- primary IPv4 = WAN interface address
        wan = nb_if.get(by_ident.get("wan", ""))
        if wan:
            ip = IPAddress.objects.filter(assigned_object_id=wan.pk, assigned_object_type__model="interface").first()
            if ip and dev.primary_ip4_id != ip.pk:
                self.save_if_changed(dev, {"primary_ip4": ip}, f"Device {DEVICE_NAME} primary IPv4 {ip}")

    # ------------------------------------------------------------ small parts
    @staticmethod
    def ipv4_of(r):
        found = []
        for e in r.get("ipv4") or []:
            v = e.get("ipaddr") if isinstance(e, dict) else e
            if v and "/" in v:
                found.append(v)
        if not found and r.get("addr4") and "/" in r["addr4"]:
            found.append(r["addr4"])
        return [c for c in found if ipaddress.ip_interface(c).version == 4]

    def set_mac(self, iface, mac):
        if not mac or MACAddress is None or mac == "00:00:00:00:00:00":
            return
        mac = mac.upper()
        if iface.primary_mac_address and str(iface.primary_mac_address.mac_address).upper() == mac:
            return
        m = MACAddress.objects.filter(mac_address=mac, assigned_object_id=iface.pk).first()
        if not m:
            m = MACAddress(mac_address=mac, assigned_object=iface)
            m.full_clean()
            m.save()
        self.save_if_changed(iface, {"primary_mac_address": m}, f"Interface {iface.name} MAC {mac}")

    def assign_ip(self, cidr, target, role, descr):
        host = str(ipaddress.ip_interface(cidr).ip)
        ip = IPAddress.objects.filter(address__net_host=host).first()
        if ip and ip.assigned_object and ip.assigned_object != target:
            owner = getattr(ip.assigned_object, "parent_object", None) or ip.assigned_object
            if not (isinstance(owner, Device) and owner.name == DEVICE_NAME) and not isinstance(ip.assigned_object, FHRPGroup):
                self.log_warning(f"{cidr} belongs to {owner} / {ip.assigned_object}, not changed")
                return
        ip = ip or IPAddress(address=cidr)
        self.save_if_changed(ip, {"status": "active", "role": role, "assigned_object": target,
                                  "description": descr}, f"IP {cidr}")
        self.tag(ip)

    def ensure_prefix(self, cidr, descr):
        net = str(ipaddress.ip_interface(cidr).network)
        if not Prefix.objects.filter(prefix=net).exists():
            p = Prefix(prefix=net, status="active", description=descr)
            p.full_clean()
            p.save()
            self.tag(p)
            self.log_success(f"Prefix {net} created")
