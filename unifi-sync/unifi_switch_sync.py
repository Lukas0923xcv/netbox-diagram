"""NetBox Custom Script: UniFi switches -> NetBox.

Reads the switches, ports, port profiles and networks from UniFi OS Server (read-only
user) and writes them into NetBox: manufacturer, device type, role, tag, VLANs, one
device per switch, one interface per port (mode, untagged/tagged VLANs, UniFi port
name as description) and a virtual "mgmt" interface with the switch IP as primary IPv4.

Only differences are saved, so a run without changes leaves no changelog entry.
Nothing is deleted. Run it with "Commit changes" off for a dry run (NetBox rolls the
transaction back). Schedule it with "Recurs every: 10" minutes.

Environment (netbox and netbox-worker containers):
  UNIFI_SYNC_URL       default https://192.168.1.135:11443
  UNIFI_SYNC_USER      local UniFi user with Network role View Only
  UNIFI_SYNC_PASSWORD
"""

import http.cookiejar
import ipaddress
import json
import os
import ssl
import urllib.error
import urllib.parse
import urllib.request

import netaddr

from django.db.models import Q

from dcim.models import Device, DeviceRole, DeviceType, Interface, Manufacturer, Site
from extras.models import Tag
from extras.scripts import Script
from ipam.models import VLAN, IPAddress

# ---- settings -------------------------------------------------------------------
SETTINGS = {
    "unifi_site": "default",
    "netbox_site": "Zuhause",
    "manufacturer": "Ubiquiti",
    "device_role": "Switch",
    "tag": "unifi-sync",
    # UniFi model code -> readable model name; the first run logs the codes
    "model_names": {"USWED35": "USW Flex 2.5G 5"},
    "port_name_format": "Port {idx}",
    "default_prefix_length": 24,
}

# UniFi port "media" -> NetBox interface type
MEDIA_TYPES = {
    "FE": "100base-tx",
    "GE": "1000base-t",
    "2P5GE": "2.5gbase-t",
    "5GE": "5gbase-t",
    "10GE": "10gbase-t",
    "SFP": "1000base-x-sfp",
    "SFP+": "10gbase-x-sfpp",
    "SFP28": "25gbase-x-sfp28",
}


class SyncError(Exception):
    pass


class Http:
    """Tiny JSON client with cookies (UniFi session) and optional TLS check."""

    def __init__(self, base, verify, headers=None):
        self.base = base.rstrip("/")
        ctx = ssl.create_default_context()
        if not verify:
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPSHandler(context=ctx),
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
        )
        self.headers = dict(headers or {})

    def req(self, method, path, body=None):
        url = path if path.startswith("http") else self.base + path
        data = None if body is None else json.dumps(body).encode()
        headers = {"Accept": "application/json", **self.headers}
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with self.opener.open(request, timeout=30) as resp:
                raw = resp.read()
                return resp.headers, (json.loads(raw) if raw else None)
        except urllib.error.HTTPError as e:
            detail = e.read()[:400].decode(errors="replace")
            raise SyncError("%s %s -> HTTP %s: %s" % (method, url, e.code, detail))
        except urllib.error.URLError as e:
            raise SyncError("%s %s -> %s" % (method, url, e.reason))


# --------------------------------------------------------------------------- UniFi

def unifi_fetch(p):
    u = Http(p["unifi_url"], p["unifi_validate_certs"])
    hdr, _ = u.req("POST", "/api/auth/login", {
        "username": p["unifi_username"], "password": p["unifi_password"], "rememberMe": False})
    csrf = hdr.get("X-CSRF-Token") or hdr.get("X-Updated-Csrf-Token")
    if csrf:
        u.headers["X-CSRF-Token"] = csrf
    base = "/proxy/network/api/s/%s" % p["unifi_site"]
    try:
        devices = u.req("GET", base + "/stat/device")[1]["data"]
        networks = u.req("GET", base + "/rest/networkconf")[1]["data"]
        profiles = u.req("GET", base + "/rest/portconf")[1]["data"]
    finally:
        try:
            u.req("POST", "/api/auth/logout", {})
        except SyncError:
            pass
    return devices, networks, profiles


def vlan_networks(networks):
    """UniFi networks that are VLANs on the switches: id -> {vid, name}."""
    out = {}
    for n in networks:
        if n.get("purpose") not in ("corporate", "vlan-only"):
            continue
        vid = int(n["vlan"]) if n.get("vlan_enabled") and n.get("vlan") else 1
        out[n["_id"]] = {"vid": vid, "name": n.get("name") or "VLAN %d" % vid}
    return out


def port_vlans(override, profiles, nets):
    """Effective native + tagged networks of one port.

    Order: UniFi defaults (native = VLAN 1, all networks tagged) -> port profile
    (portconf_id) -> per-port override. Handles the current fields
    (tagged_vlan_mgmt + excluded_networkconf_ids) and the older "forward" field.
    """
    default_native = next((i for i, v in nets.items() if v["vid"] == 1), None)
    cfg = {"native": default_native, "mgmt": "auto", "excluded": [], "tagged": None,
           "disabled": False}
    layers = []
    if override.get("portconf_id") in profiles:
        layers.append(profiles[override["portconf_id"]])
    layers.append(override)
    for layer in layers:
        if "native_networkconf_id" in layer:
            cfg["native"] = layer["native_networkconf_id"] or None
        forward = layer.get("forward")
        if forward == "disabled":
            cfg["disabled"] = True
        elif forward in ("all", "native", "customize"):
            cfg["mgmt"] = {"all": "auto", "native": "block_all", "customize": "custom"}[forward]
        if layer.get("tagged_vlan_mgmt"):
            cfg["mgmt"] = layer["tagged_vlan_mgmt"]
        if "excluded_networkconf_ids" in layer:
            cfg["excluded"] = layer["excluded_networkconf_ids"] or []
        if "tagged_networkconf_ids" in layer:
            cfg["tagged"] = layer["tagged_networkconf_ids"] or []

    others = [i for i in nets if i != cfg["native"]]
    if cfg["mgmt"] == "block_all":
        tagged = []
    elif cfg["mgmt"] == "custom":
        tagged = [i for i in (cfg["tagged"] if cfg["tagged"] is not None else others)
                  if i in nets and i != cfg["native"] and i not in cfg["excluded"]]
    else:
        tagged = others
    native = nets.get(cfg["native"])
    tagged_vids = sorted(nets[i]["vid"] for i in tagged)
    return {"untagged": native["vid"] if native else None, "tagged": tagged_vids,
            "disabled": cfg["disabled"]}


def describe_switches(devices, networks, profiles, p):
    nets = vlan_networks(networks)
    profs = {x["_id"]: x for x in profiles}
    switches = []
    for d in devices:
        if d.get("type") != "usw":
            continue
        overrides = {o.get("port_idx"): o for o in d.get("port_overrides", [])}
        ports = []
        for port in sorted(d.get("port_table", []), key=lambda x: x.get("port_idx", 0)):
            idx = port.get("port_idx")
            vl = port_vlans(overrides.get(idx, {}), profs, nets)
            unifi_name = overrides.get(idx, {}).get("name") or port.get("name") or ""
            ports.append({
                "name": p["port_name_format"].format(idx=idx),
                "type": MEDIA_TYPES.get(port.get("media", ""), "other"),
                "description": "" if unifi_name == "Port %s" % idx else unifi_name,
                "enabled": not vl["disabled"],
                "up": bool(port.get("up")),
                "untagged": vl["untagged"],
                "tagged": vl["tagged"],
            })
        cfgnet = d.get("config_network") or {}
        prefix = p["default_prefix_length"]
        if cfgnet.get("netmask"):
            prefix = ipaddress.IPv4Network("0.0.0.0/" + cfgnet["netmask"]).prefixlen
        mac = d.get("mac", "")
        switches.append({
            "name": d.get("name") or mac,
            "serial": d.get("serial") or mac.replace(":", "").upper(),
            "mac": mac,
            "model": d.get("model", "unknown"),
            "version": d.get("version", ""),
            "online": d.get("state") == 1,
            "ip": ("%s/%d" % (d["ip"], prefix)) if d.get("ip") else None,
            "ports": ports,
        })
    return switches, nets



# ---- NetBox side ------------------------------------------------------------------

def _same(current, wanted):
    if current in ("", None) and wanted in ("", None):
        return True
    return current == wanted


def slugify(text):
    import re
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


class UniFiSwitchSync(Script):

    class Meta:
        name = "UniFi switch sync"
        description = "Switches, ports, VLANs and management IPs from UniFi OS Server"
        commit_default = True
        scheduling_enabled = True
        job_timeout = 120

    # -- helpers ----------------------------------------------------------------
    def _save(self, obj, wanted, label):
        """Create obj or apply only the fields in `wanted` that differ."""
        if obj.pk is None:
            for k, v in wanted.items():
                setattr(obj, k, v)
            obj.full_clean()
            obj.save()
            self.changes.append("create %s" % label)
            self.log_success("Created %s" % label, obj)
            return obj
        diff = [k for k, v in wanted.items() if not _same(getattr(obj, k), v)]
        if diff:
            obj.snapshot()
            for k in diff:
                setattr(obj, k, wanted[k])
            obj.full_clean()
            obj.save()
            self.changes.append("update %s: %s" % (label, ", ".join(diff)))
            self.log_info("Updated %s: %s" % (label, ", ".join(diff)), obj)
        return obj

    def _ensure(self, model, lookup, wanted, label, create_extra=None):
        found = list(model.objects.filter(**lookup)[:2])
        if len(found) > 1:
            raise SyncError("%s: more than one object matches %s" % (label, lookup))
        obj = found[0] if found else model(**(create_extra or {}))
        return self._save(obj, dict(lookup, **wanted), label)

    def _tag(self, obj):
        if not obj.tags.filter(pk=self.tag.pk).exists():
            obj.tags.add(self.tag)

    # -- main -------------------------------------------------------------------
    def run(self, data, commit):
        p = dict(SETTINGS)
        p["unifi_url"] = os.environ.get("UNIFI_SYNC_URL", "https://192.168.1.135:11443")
        p["unifi_username"] = os.environ.get("UNIFI_SYNC_USER", "")
        p["unifi_password"] = os.environ.get("UNIFI_SYNC_PASSWORD", "")
        p["unifi_validate_certs"] = False
        if not p["unifi_username"] or not p["unifi_password"]:
            raise SyncError("UNIFI_SYNC_USER / UNIFI_SYNC_PASSWORD are not set in the worker container")

        devices, networks, profiles = unifi_fetch(p)
        switches, nets = describe_switches(devices, networks, profiles, p)
        self.changes = []

        site = Site.objects.filter(name=p["netbox_site"]).first()
        if site is None:
            raise SyncError("NetBox site '%s' not found" % p["netbox_site"])
        # Manufacturer, role and tag: created when missing, never renamed.
        self.tag = self._ensure(Tag, {"slug": slugify(p["tag"])}, {}, "tag %s" % p["tag"],
                                {"name": p["tag"], "color": "0d6efd",
                                 "description": "Written by the UniFi switch sync script"})
        mfr = self._ensure(Manufacturer, {"slug": slugify(p["manufacturer"])}, {},
                           "manufacturer %s" % p["manufacturer"], {"name": p["manufacturer"]})
        role = self._ensure(DeviceRole, {"slug": slugify(p["device_role"])}, {},
                            "role %s" % p["device_role"], {"name": p["device_role"], "color": "2196f3"})

        # VLANs: reuse one with the same VID (site-scoped first, then global), else create.
        vlans = {}
        for net in sorted(nets.values(), key=lambda n: n["vid"]):
            found = list(VLAN.objects.filter(vid=net["vid"]).filter(Q(site=site) | Q(site__isnull=True)))
            scoped = [v for v in found if v.site_id == site.pk]
            pick = scoped or found
            if len(pick) > 1:
                raise SyncError("VLAN %d exists %d times; tidy it up first" % (net["vid"], len(pick)))
            if pick:
                vlans[net["vid"]] = pick[0]
            else:
                vlan = self._save(VLAN(), {"vid": net["vid"], "name": net["name"], "site": site,
                                           "status": "active"}, "VLAN %d %s" % (net["vid"], net["name"]))
                self._tag(vlan)
                vlans[net["vid"]] = vlan

        for sw in switches:
            model_name = p["model_names"].get(sw["model"], sw["model"])
            if model_name == sw["model"]:
                self.log_info("Model code %s has no entry in model_names" % sw["model"])
            dtype = self._ensure(DeviceType, {"slug": slugify("%s %s" % (p["manufacturer"], model_name))},
                                 {"manufacturer": mfr, "model": model_name, "part_number": sw["model"]},
                                 "device type %s" % model_name)
            device = (Device.objects.filter(serial=sw["serial"]).first()
                      or Device.objects.filter(name=sw["name"], site=site).first()
                      or Device())
            device = self._save(device, {
                "name": sw["name"], "device_type": dtype, "role": role, "site": site,
                "serial": sw["serial"], "status": "active" if sw["online"] else "offline",
                "description": "UniFi %s, firmware %s, MAC %s" % (model_name, sw["version"], sw["mac"]),
            }, "device %s" % sw["name"])
            self._tag(device)

            for port in sw["ports"]:
                untagged = vlans.get(port["untagged"]) if port["untagged"] else None
                tagged = [vlans[v] for v in port["tagged"] if v in vlans]
                mode = "tagged" if tagged else ("access" if untagged else None)
                label = "%s %s" % (sw["name"], port["name"])
                iface = self._ensure(Interface, {"device": device, "name": port["name"]}, {
                    "type": port["type"], "enabled": port["enabled"],
                    "description": port["description"], "mode": mode, "untagged_vlan": untagged,
                }, label)
                # Link up in UniFi -> "Mark connected" in NetBox. Skipped when a real cable
                # is attached (NetBox doesn't allow both).
                if iface.cable_id is None:
                    iface = self._save(iface, {"mark_connected": port["up"]}, label)
                if set(iface.tagged_vlans.all()) != set(tagged):
                    iface.snapshot()
                    iface.tagged_vlans.set(tagged)
                    self.changes.append("update %s: tagged_vlans" % label)
                    self.log_info("Updated %s: tagged VLANs %s" % (label, sorted(v.vid for v in tagged)), iface)

            if sw["ip"]:
                mgmt = self._ensure(Interface, {"device": device, "name": "mgmt"},
                                    {"type": "virtual", "mgmt_only": True}, "%s mgmt" % sw["name"])
                ip = IPAddress.objects.filter(address__net_host=sw["ip"].split("/")[0]).first() or IPAddress()
                ip = self._save(ip, {"address": netaddr.IPNetwork(sw["ip"]), "status": "active",
                                     "assigned_object": mgmt}, "IP %s" % sw["ip"])
                self._tag(ip)
                device = self._save(device, {"primary_ip4": ip}, "device %s primary IPv4" % sw["name"])

        summary = ", ".join("%s (%s, %d ports)" % (s["name"], s["ip"], len(s["ports"])) for s in switches)
        self.log_info("UniFi: %s; VLANs %s" % (summary, sorted(n["vid"] for n in nets.values())))
        if self.changes:
            self.log_success("%d change(s)" % len(self.changes))
        else:
            self.log_info("No changes")
        return "\n".join(self.changes) or "No changes"
