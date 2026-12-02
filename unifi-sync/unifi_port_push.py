"""
UniFi port push: NetBox -> UniFi OS Server

Gegenrichtung zu unifi_switch_sync. Ändert jemand in NetBox an einem Switch-Port
(Interface "Port N") den 802.1Q-Mode, das Untagged-VLAN, die Tagged-VLANs, "Aktiviert"
oder die Beschreibung, schreibt dieses Script die Änderung als Port-Override in
UniFi OS Server. UniFi verteilt die Konfiguration danach selbst auf den Switch.

Auslöser: NetBox Event Rule (Interface aktualisiert) -> Action "Script".
Manuell: Customization -> Scripts -> UniFi port push, Device wählen, Run.
Ohne "Commit changes" wird nur angezeigt, was geschrieben würde (Dry Run).

Zugangsdaten aus der Umgebung (gleiche Datei wie der Sync, /root/unifi-sync.env):
  UNIFI_SYNC_URL       z. B. https://192.168.1.135:11443
  UNIFI_PUSH_USER      lokaler UniFi-User mit Schreibrecht im Network (nicht der View-Only-User)
  UNIFI_PUSH_PASSWORD

Nur Standardbibliothek und NetBox-Modelle.
"""
import http.cookiejar
import json
import os
import re
import ssl
import urllib.error
import urllib.request

from dcim.models import Device, Interface
from extras.scripts import BooleanVar, ObjectVar, Script
from utilities.exceptions import AbortScript

SETTINGS = {
    'unifi_site': 'default',
    # Nur Devices mit diesem Tag werden nach UniFi geschrieben (setzt der Sync)
    'device_tag': 'unifi-sync',
    # Interface-Name -> UniFi port_idx. Der Sync legt "Port 1" ... "Port 5" an.
    'port_name_re': r'^Port (\d+)$',
    # Beschreibung des Interfaces als Port-Name in UniFi übernehmen
    'push_port_name': True,
    'timeout': 15,
}


class UniFiError(Exception):
    pass


class UniFiClient:
    """
    Login-Session wird im NetBox-Cache (Redis) gehalten und von allen Jobs wiederverwendet.
    Sonst meldet sich jeder Job neu an, und UniFi OS sperrt nach einigen Logins (HTTP 429).
    """
    CACHE_KEY = 'unifi_port_push_session'
    CACHE_TTL = 3600

    def __init__(self, url, user, password, site, timeout):
        self.base = url.rstrip('/')
        self.site = site
        self.timeout = timeout
        self.user = user
        self.password = password
        self.csrf = None
        self.jar = http.cookiejar.CookieJar()
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE  # selbstsigniertes Zertifikat auf UniFi OS Server
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar),
            urllib.request.HTTPSHandler(context=ctx),
        )
        cached = self._cache_get()
        if cached and cached.get('base') == self.base and cached.get('user') == user:
            for c in cached.get('cookies', []):
                self.jar.set_cookie(c)
            self.csrf = cached.get('csrf')
        else:
            self.login()

    # Cache ist optional: ohne Django-Cache meldet sich der Client einfach jedes Mal an
    def _cache_get(self):
        try:
            from django.core.cache import cache
            return cache.get(self.CACHE_KEY)
        except Exception:
            return None

    def _cache_set(self, clear=False):
        try:
            from django.core.cache import cache
            if clear:
                cache.delete(self.CACHE_KEY)
            else:
                cache.set(self.CACHE_KEY, {'base': self.base, 'user': self.user, 'csrf': self.csrf,
                                           'cookies': list(self.jar)}, self.CACHE_TTL)
        except Exception:
            pass

    def login(self):
        self.jar.clear()
        self.csrf = None
        self._cache_set(clear=True)
        try:
            self._request('POST', '/api/auth/login',
                          {'username': self.user, 'password': self.password, 'remember': True}, retry=False)
        except UniFiError as e:
            if ' 429 ' in str(e):
                raise UniFiError('UniFi OS hat den Login vorübergehend gesperrt (zu viele Anmeldungen, HTTP 429). '
                                 'Ein paar Minuten warten, dann erneut versuchen.')
            raise
        self._cache_set()

    def _request(self, method, path, body=None, retry=True):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method)
        req.add_header('Content-Type', 'application/json')
        req.add_header('Accept', 'application/json')
        if self.csrf:
            req.add_header('X-Csrf-Token', self.csrf)
        try:
            with self.opener.open(req, timeout=self.timeout) as resp:
                token = resp.headers.get('X-Updated-Csrf-Token') or resp.headers.get('X-Csrf-Token')
                if token and token != self.csrf:
                    self.csrf = token
                    self._cache_set()
                raw = resp.read()
        except urllib.error.HTTPError as e:
            # Session abgelaufen oder CSRF ungültig: einmal neu anmelden und wiederholen
            if retry and e.code in (401, 403):
                self.login()
                return self._request(method, path, body, retry=False)
            detail = e.read()[:300].decode(errors='replace')
            raise UniFiError(f'{method} {path} -> HTTP {e.code} {detail}')
        except urllib.error.URLError as e:
            raise UniFiError(f'{method} {path} -> {e.reason}')
        return json.loads(raw) if raw else {}

    def net(self, method, path, body=None):
        result = self._request(method, f'/proxy/network/api/s/{self.site}/{path}', body)
        if isinstance(result, dict) and result.get('meta', {}).get('rc') not in (None, 'ok'):
            raise UniFiError(f'{method} {path} -> {result["meta"]}')
        return result.get('data', result) if isinstance(result, dict) else result


def network_vid(net):
    """VLAN-ID eines UniFi-Netzes. Das Default-Netz hat kein VLAN gesetzt und ist VLAN 1."""
    if net.get('vlan_enabled') and net.get('vlan'):
        return int(net['vlan'])
    return 1


class UniFiPortPush(Script):
    device = ObjectVar(
        model=Device, required=False,
        description='Für einen manuellen Lauf: alle Ports dieses Switches nach UniFi schreiben',
    )
    force = BooleanVar(
        required=False, default=False,
        description='Auch Uplink-Ports schreiben und Port-Profile (portconf) von geänderten Ports entfernen',
    )

    class Meta:
        name = 'UniFi port push'
        description = 'Schreibt VLAN/Mode/Status von NetBox-Interfaces als Port-Override nach UniFi'
        job_timeout = 60
        commit_default = True

    # ---------------------------------------------------------------- Einstieg

    def run(self, data, commit):
        targets = self._targets(data)
        if not targets:
            return 'Kein passendes Device, nichts zu tun.'
        force = bool(data.get('force'))
        client = None
        results = []
        for device, only_iface in targets:
            if not device.tags.filter(slug=SETTINGS['device_tag']).exists():
                self.log_info(f'{device} hat den Tag {SETTINGS["device_tag"]} nicht, wird nicht nach UniFi geschrieben.')
                results.append(f'{device}: übersprungen')
                continue
            client = client or self._client()
            results.append(f'{device}: {self._push_device(client, device, only_iface, force, commit)}')
        return '\n'.join(results)

    def _push_device(self, client, device, only_iface, force, commit):
        unifi_dev = self._find_unifi_device(client, device)
        networks = [n for n in client.net('GET', 'rest/networkconf') if n.get('purpose') in ('corporate', 'vlan-only')]
        nets_by_vid = {}
        for n in networks:
            nets_by_vid.setdefault(network_vid(n), n)
        all_ids = {n['_id'] for n in networks}
        # UniFi lässt native_networkconf_id bei Ports im Standard teilweise leer: das ist das Default-Netz (VLAN 1)
        default_id = nets_by_vid[1]['_id'] if 1 in nets_by_vid else None

        ifaces = Interface.objects.filter(device=device).select_related('untagged_vlan').prefetch_related('tagged_vlans')
        if only_iface is not None:
            ifaces = ifaces.filter(pk=only_iface)

        port_table = {p['port_idx']: p for p in unifi_dev.get('port_table', [])}
        overrides = [dict(o) for o in unifi_dev.get('port_overrides', [])]
        ov_by_idx = {o['port_idx']: o for o in overrides}
        changed = []

        for iface in ifaces:
            m = re.match(SETTINGS['port_name_re'], iface.name)
            if not m:
                continue
            idx = int(m.group(1))
            if idx not in port_table:
                self.log_warning(f'{iface.name}: Port {idx} gibt es auf {unifi_dev.get("name")} nicht.', iface)
                continue
            want = self._desired(iface, nets_by_vid, all_ids)
            if want is None:
                continue
            have = self._effective(port_table[idx], ov_by_idx.get(idx), all_ids, default_id)
            # "Allow All" und "alle übrigen VLANs einzeln getaggt" sind gleichwertig
            for state in (have, want):
                nat = state['native'] if state['native'] is not None else have['native']
                if state['tagged'] == 'all':
                    state['tagged'] = frozenset(all_ids - {nat})
            diff = {k: (have[k], want[k]) for k in want if want[k] is not None and have.get(k) != want[k]}
            if not want['enabled'] and not have['enabled']:
                # Deaktivierter Port: UniFi löscht dabei die VLANs, also nur noch den Namen vergleichen
                diff = {k: v for k, v in diff.items() if k == 'name'}
            if not diff:
                continue
            if port_table[idx].get('is_uplink') and not force:
                self.log_warning(
                    f'{iface.name}: ist laut UniFi der Uplink des Switches und wird nicht geändert '
                    f'(gewünscht: {", ".join(diff)}). Bei Bedarf manuell mit "force" laufen lassen.', iface)
                continue

            ov = ov_by_idx.get(idx)
            if ov is None:
                ov = {'port_idx': idx}
                overrides.append(ov)
                ov_by_idx[idx] = ov
            if ov.get('portconf_id'):
                if not force:
                    self.log_failure(
                        f'{iface.name}: hat in UniFi das Port-Profil {ov["portconf_id"]}. Das Profil hat Vorrang, '
                        f'deshalb wird nichts geschrieben. Profil in UniFi entfernen oder Script mit "force" laufen lassen.',
                        iface)
                    continue
                ov['portconf_id'] = ''
            self._apply(ov, want, all_ids, default_id, iface)
            changed.append(iface.name)
            text = ', '.join(f'{k}: {self._fmt(a, networks)} -> {self._fmt(b, networks)}' for k, (a, b) in diff.items())
            self.log_info(f'{iface.name} (Port {idx}): {text}', iface)

        if not changed:
            self.log_success(f'{device}: UniFi entspricht bereits NetBox, keine Änderung.')
            return 'Keine Änderung'
        if not commit:
            self.log_warning('Dry Run: nichts nach UniFi geschrieben ("Commit changes" ist aus).')
            return f'Dry Run, {len(changed)} Ports würden geändert'

        # Immer die vollständige port_overrides-Liste schicken, sonst setzt UniFi die übrigen Ports zurück
        client.net('PUT', f'rest/device/{unifi_dev["_id"]}', {'port_overrides': overrides})

        # Kontrolle: hat UniFi die Werte wirklich übernommen? (UniFi verwirft unbekannte Werte ohne Fehler)
        sent = {o['port_idx']: o for o in overrides}
        stored = {}
        for d in client.net('GET', 'stat/device'):
            if d.get('_id') == unifi_dev['_id']:
                stored = {o['port_idx']: o for o in d.get('port_overrides', [])}
        problems = []
        for name in changed:
            idx = int(re.match(SETTINGS['port_name_re'], name).group(1))
            for key in ('forward', 'native_networkconf_id', 'tagged_vlan_mgmt'):
                if key in sent[idx] and stored.get(idx, {}).get(key) != sent[idx][key]:
                    problems.append(f'{name}: {key} geschickt {sent[idx][key]!r}, in UniFi {stored.get(idx, {}).get(key)!r}')
        if problems:
            for p in problems:
                self.log_failure(f'UniFi hat die Änderung nicht übernommen: {p}')
            raise AbortScript(f'{device}: UniFi hat {len(problems)} Werte nicht übernommen, siehe Log.')

        self.log_success(f'{device}: {len(changed)} Ports nach UniFi geschrieben und geprüft ({", ".join(changed)}). '
                         f'UniFi provisioniert den Switch selbst.')
        return f'{len(changed)} Ports geschrieben'

    # ---------------------------------------------------------------- Hilfen

    def _targets(self, data):
        """
        Liste von (Device, Interface-ID oder None).
        - Event Rule: data ist das serialisierte Interface (hat 'id' und 'device')
        - manueller Lauf mit Device: nur dieses Device
        - manueller Lauf ohne Device: alle Devices mit dem Tag unifi-sync
        """
        dev = data.get('device')
        if isinstance(dev, Device):
            return [(dev, None)]
        if data.get('id') and dev not in (None, ''):
            iface = Interface.objects.filter(pk=data['id']).select_related('device').first()
            return [(iface.device, iface.pk)] if iface else []
        devices = Device.objects.filter(tags__slug=SETTINGS['device_tag']).order_by('name')
        self.log_info(f'Kein Device gewählt: prüfe alle {devices.count()} Devices mit Tag {SETTINGS["device_tag"]}.')
        return [(d, None) for d in devices]

    def _client(self):
        url = os.environ.get('UNIFI_SYNC_URL')
        user = os.environ.get('UNIFI_PUSH_USER')
        password = os.environ.get('UNIFI_PUSH_PASSWORD')
        if not (url and user and password):
            raise AbortScript('UNIFI_SYNC_URL / UNIFI_PUSH_USER / UNIFI_PUSH_PASSWORD sind nicht gesetzt.')
        try:
            return UniFiClient(url, user, password, SETTINGS['unifi_site'], SETTINGS['timeout'])
        except UniFiError as e:
            raise AbortScript(f'Login bei UniFi fehlgeschlagen: {e}')

    def _find_unifi_device(self, client, device):
        devices = [d for d in client.net('GET', 'stat/device') if d.get('type') == 'usw']
        norm = lambda v: re.sub(r'[^0-9a-f]', '', (v or '').lower())  # noqa: E731
        serial = norm(device.serial)
        for d in devices:
            if serial and serial in (norm(d.get('serial')), norm(d.get('mac'))):
                return d
        for d in devices:
            if d.get('name') == device.name:
                return d
        raise AbortScript(f'{device} (Serial {device.serial or "-"}) wurde in UniFi nicht gefunden.')

    def _desired(self, iface, nets_by_vid, all_ids):
        """Zielzustand aus NetBox. None = Feld nicht anfassen."""
        def net_id(vlan):
            n = nets_by_vid.get(vlan.vid)
            if n is None:
                self.log_failure(f'{iface.name}: VLAN {vlan.vid} gibt es in UniFi nicht als Netz.', iface)
            return n['_id'] if n else False

        native = None
        if iface.untagged_vlan:
            native = net_id(iface.untagged_vlan)
            if native is False:
                return None

        if iface.mode == 'tagged-all':
            tagged = 'all'
        elif iface.mode == 'tagged':
            ids = [net_id(v) for v in iface.tagged_vlans.all()]
            if False in ids:
                return None
            tagged = frozenset(ids)
        elif iface.mode in ('access', '', None):
            tagged = frozenset()
        else:
            self.log_warning(f'{iface.name}: Mode {iface.mode} wird nicht nach UniFi geschrieben.', iface)
            return None

        return {
            'native': native,
            'tagged': tagged,
            'enabled': iface.enabled,
            'name': (iface.description.strip() or None) if SETTINGS['push_port_name'] else None,
        }

    def _effective(self, port, ov, all_ids, default_id=None):
        """Aktueller Zustand eines Ports in UniFi (Override vor port_table)."""
        src = dict(port)
        if ov:
            src.update({k: v for k, v in ov.items() if v not in (None, '')})
        native = src.get('native_networkconf_id') or default_id
        mgmt = src.get('tagged_vlan_mgmt') or 'auto'
        if mgmt == 'auto':
            tagged = 'all'
        elif mgmt == 'block_all':
            tagged = frozenset()
        else:
            tagged = frozenset(all_ids - set(src.get('excluded_networkconf_ids') or []) - {native})
        return {
            'native': native,
            'tagged': tagged,
            # UniFi 10.x: "forward": "disabled" bzw. port_table "enabled": false. "enable" bleibt auch bei
            # deaktivierten Ports true und ist kein Kriterium.
            'enabled': src.get('forward') != 'disabled' and port.get('enabled', True) is not False,
            'name': src.get('name'),
        }

    def _apply(self, ov, want, all_ids, default_id=None, iface=None):
        if want['native'] is not None:
            ov['native_networkconf_id'] = want['native']
        elif want['enabled'] and not ov.get('native_networkconf_id') and default_id:
            # UniFi leert das Native-Netz beim Deaktivieren und nimmt "aktiv" ohne Netz nicht an
            ov['native_networkconf_id'] = default_id
            self.log_info(f'{iface.name if iface else "Port"}: kein Native-Netz gesetzt, verwende Default (VLAN 1).', iface)
        native = ov.get('native_networkconf_id')
        tagged = want['tagged']
        if tagged == 'all' or (tagged and tagged == all_ids - {native}):
            ov['tagged_vlan_mgmt'] = 'auto'
            ov['excluded_networkconf_ids'] = []
        elif not tagged:
            ov['tagged_vlan_mgmt'] = 'block_all'
            ov['excluded_networkconf_ids'] = []
        else:
            ov['tagged_vlan_mgmt'] = 'custom'
            ov['excluded_networkconf_ids'] = sorted(all_ids - set(tagged) - {native})
        # forward so setzen, wie die UniFi-Oberfläche es tut:
        # Block All -> native, Allow All -> all, Custom -> customize, deaktiviert -> disabled
        if not want['enabled']:
            # So deaktiviert die UniFi-Oberfläche (10.6) einen Port. Nur forward=disabled verwirft UniFi.
            ov['forward'] = 'disabled'
            ov['port_security_enabled'] = True
            ov['port_security_mac_address'] = []
            ov['op_mode'] = 'switch'
            ov['native_networkconf_id'] = ''
            ov['voice_networkconf_id'] = ''
            ov['tagged_vlan_mgmt'] = 'block_all'
            ov.pop('excluded_networkconf_ids', None)
        else:
            ov['forward'] = {'block_all': 'native', 'auto': 'all', 'custom': 'customize'}[ov['tagged_vlan_mgmt']]
            # UniFi 10.6 sperrt einen deaktivierten Port zusätzlich über Port Security mit leerer MAC-Liste
            # und setzt op_mode / voice_networkconf_id. Solange das drin ist, verwirft UniFi die übrigen Werte.
            if ov.get('port_security_enabled') and not ov.get('port_security_mac_address'):
                ov['port_security_enabled'] = False
            ov.pop('op_mode', None)
            if not ov.get('voice_networkconf_id'):
                ov.pop('voice_networkconf_id', None)
        if want['name']:
            ov['name'] = want['name']

    @staticmethod
    def _fmt(value, networks):
        names = {n['_id']: f'{n.get("name")} ({network_vid(n)})' for n in networks}
        if isinstance(value, frozenset):
            return '[' + ', '.join(sorted(names.get(v, v) for v in value)) + ']' if value else 'keine'
        if isinstance(value, str) and value in names:
            return names[value]
        if value == 'all':
            return 'alle'
        return str(value)
