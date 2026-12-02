# UniFi port push (NetBox → UniFi)

Gegenrichtung zum Sync `unifi_switch_sync` (UniFi → NetBox, siehe Setup-Report vom 2026-12-02).

Ändert jemand in NetBox an einem Switch-Port den 802.1Q-Mode, das Untagged-VLAN, die Tagged-VLANs, «Aktiviert» oder die Beschreibung, startet eine Event Rule das Custom Script `unifi_port_push.py`. Es schreibt die Änderung als Port-Override in UniFi OS Server (VM 611). UniFi provisioniert danach den Switch selbst. Die Switches werden nie direkt angesprochen: UniFi bleibt die Stelle, die ihre Konfiguration verteilt. Würde man den Switch direkt ändern, würde UniFi die Änderung beim nächsten Provisioning wieder überschreiben.

Ansible wird dafür nicht gebraucht. Das Script läuft wie der Sync im netbox-worker und nutzt dieselbe Env-Datei.

## Ablauf

```
NetBox: Interface "Port N" geändert
  → Event Rule "UniFi port push" (Interface, Object updated, Name ^Port \d+$)
  → Custom Script "UniFi port push" im netbox-worker
      1. Device hat Tag unifi-sync? sonst Ende
      2. Login UniFi OS Server mit UNIFI_PUSH_USER (Session aus dem NetBox-Cache, sonst neuer Login)
      3. Switch per Serial/MAC suchen (wie der Sync), Netze per VLAN-ID zuordnen
      4. Zielzustand aus NetBox mit Ist-Zustand in UniFi vergleichen
      5. nur bei Unterschied: PUT rest/device/{id} mit der vollständigen port_overrides-Liste
  → UniFi provisioniert den Switch
  → nächster Sync (≤ 10 min) liest denselben Stand zurück, "No changes"
```

## Was übertragen wird

| NetBox (Interface «Port N») | UniFi Port-Override (port_idx N) |
| --- | --- |
| Untagged VLAN | Native Network (`native_networkconf_id`) |
| Mode «Untagged» (access) oder ohne Mode | Tagged VLAN Management «Block All» |
| Mode «Tagged» mit allen übrigen VLANs | «Allow All» (`auto`) |
| Mode «Tagged» mit einem Teil der VLANs | «Custom», nicht gewählte Netze in `excluded_networkconf_ids` |
| Mode «Tagged (Alle)» | «Allow All» |
| Aktiviert aus | Port State «Disabled» (`forward: disabled`) |
| Beschreibung (wenn gesetzt) | Port-Name |

`forward` setzt das Script wie die UniFi-Oberfläche: Block All → `native`, Allow All → `all`, Custom → `customize`, deaktiviert → `disabled`. Nach jedem Schreiben liest das Script die Overrides zurück. Hat UniFi einen Wert nicht übernommen, endet der Job mit einem Fehler.

## Aktivieren und Deaktivieren (UniFi 10.6)

UniFi 10.6 deaktiviert einen Port nicht allein über `forward: disabled`. Die Oberfläche sperrt ihn zusätzlich über Port Security mit leerer MAC-Liste und leert dabei die VLANs. Schickt man nur `forward`, nimmt UniFi den PUT ohne Fehler an, verwirft den Wert aber. Das Script schreibt deshalb dieselben Felder wie die Oberfläche:

| Feld | Deaktivieren | Aktivieren |
| --- | --- | --- |
| `forward` | `disabled` | `native` / `all` / `customize` je nach Tagged VLAN Management |
| `port_security_enabled` | `true` | `false` (nur wenn die MAC-Liste leer ist) |
| `port_security_mac_address` | `[]` | unverändert |
| `op_mode` | `switch` | entfernt |
| `voice_networkconf_id` | `""` | entfernt, wenn leer |
| `native_networkconf_id` | `""` | Untagged VLAN aus NetBox, sonst Default (VLAN 1) |
| `tagged_vlan_mgmt` | `block_all` | aus NetBox |

Folgen davon:

- **Deaktivieren löscht die VLANs des Ports in UniFi.** Das macht die Oberfläche genauso. Beim nächsten Sync verliert der Port die VLANs auch in NetBox.
- **Aktivieren ohne Untagged VLAN setzt Default (VLAN 1).** Ohne Native-Netz lehnt UniFi «aktiv» ab. Das Log meldet dann «kein Native-Netz gesetzt, verwende Default (VLAN 1)». Soll der Port in ein anderes Netz, in NetBox beim Aktivieren gleich das Untagged VLAN setzen.
- **Deaktivierte Ports werden nur beim Namen verglichen.** Sonst würde der Push bei jedem Event versuchen, die gelöschten VLANs wieder zu schreiben.
- Port Security mit eingetragenen MAC-Adressen bleibt beim Aktivieren unverändert.

Hinweis für den Sync (UniFi → NetBox): In UniFi 10.x bleibt `port_table[].enable` auch bei deaktivierten Ports `true`. Ob ein Port deaktiviert ist, steht in `port_table[].enabled` (false) bzw. `forward == "disabled"`.

Nicht übertragen werden PoE, Geschwindigkeit, Q-in-Q und alle anderen Felder. Ein Lauf ohne Unterschied schreibt nichts nach UniFi und endet mit «Keine Änderung». Die übrigen Ports eines Switches bleiben unverändert, weil immer die vollständige Override-Liste geschickt wird.

Ports, die UniFi als Uplink des Switches meldet (`is_uplink`), werden nicht geändert. Das Script meldet nur, was es schreiben würde. Mit «force» bei einem manuellen Lauf werden sie trotzdem geschrieben.

Meldet UniFi für einen Port kein Native-Netz, gilt das als Default-Netz (VLAN 1), wie UniFi es selbst behandelt.

Hat ein Port in UniFi ein Port-Profil, hat das Profil Vorrang vor dem Override. Das Script schreibt dann nichts und meldet einen Fehler. Mit «force» bei einem manuellen Lauf entfernt es das Profil von den geänderten Ports.

## Login-Session und HTTP 429

UniFi OS sperrt den Login für einige Minuten, wenn sich ein User zu oft anmeldet (HTTP 429, `AUTHENTICATION_FAILED_LIMIT_REACHED`). Weil jeder Sync mit Port-Änderung weitere Push-Jobs auslöst, kam das anfangs schnell vor. Das Script hält die UniFi-Session deshalb eine Stunde im NetBox-Cache (Redis, Schlüssel `unifi_port_push_session`). Alle Push-Jobs nutzen sie gemeinsam. Antwortet UniFi mit 401 oder 403, meldet sich das Script einmal neu an und wiederholt die Anfrage.

Die Session liegt nur im Redis-Cache von NetBox, nicht in einer Datei. Nach einem Neustart von Redis meldet sich der nächste Job einfach neu an. Der Sync (`unifi_switch_sync`) nutzt einen eigenen User und meldet sich weiterhin bei jedem Lauf an.

## Einrichtung

Diese Schritte sind nicht im Repo und werden durch `git pull` nicht erledigt.

### Ausserhalb von NetBox

**1. UniFi-User mit Schreibrecht anlegen** (UniFi OS Server auf 611)

Der bestehende User `netbox-sync` ist absichtlich View Only und bleibt so. Für den Push braucht es einen eigenen User:

- UniFi OS → Admins & Users → neuen Admin anlegen
- Name `netbox-push`, «Restrict to local access only», ohne 2FA
- Network: Rolle mit Schreibrecht (Admin / Site Admin, je nach Version). Für die übrigen Apps keine Rechte
- Passwort in Proton Pass ablegen

**2. Zugangsdaten auf 604 ergänzen** (als root, jeden Befehl einzeln)

```bash
read -s -p "UniFi password for netbox-push: " UP; echo
```

Passwort eintippen, Enter. Erst dann:

```bash
printf 'UNIFI_PUSH_USER=netbox-push\nUNIFI_PUSH_PASSWORD=%s\n' "$UP" >> /root/unifi-sync.env; unset UP
chmod 600 /root/unifi-sync.env
cd /root/netbox-docker && docker compose up -d --force-recreate netbox netbox-worker
docker compose exec netbox-worker printenv UNIFI_PUSH_USER
```

Die letzte Zeile muss `netbox-push` ausgeben. `>>` hängt an, die Zeilen für den Sync bleiben erhalten. Das `env_file` in der Override-Datei ist schon da, eine Änderung an der Compose-Konfiguration braucht es nicht.

**3. Netzwerkweg prüfen:** 604 erreicht 611 schon für den Sync (Port 11443). Für den Push gilt derselbe Weg, an OPNsense ist nichts zu tun.

### In NetBox

**4. Script hochladen**

- Datei `unifi-sync/unifi_port_push.py` aus diesem Repo herunterladen (GitHub → Datei → «Download raw file»)
- Customization → Scripts → Hinzufügen → Datei hochladen → Speichern
- Es erscheint das Modul `unifi_port_push` mit dem Script «UniFi port push»

**5. Dry Run**

- Customization → Scripts → UniFi port push
- Device leer lassen (prüft alle Switches mit Tag `unifi-sync`) oder einen Switch wählen, «Commit changes» **aus**, Run Script
- Erwartet pro Switch: «UniFi entspricht bereits NetBox, keine Änderung», weil der Sync NetBox an UniFi angeglichen hat
- Zeigt der Lauf Unterschiede an, steht im Log pro Port, was geschrieben würde. Diese Unterschiede vor Schritt 6 klären, sonst schreibt die erste Änderung sie mit nach UniFi

**6. Event Rule anlegen**

Operations → Event Rules → Hinzufügen:

| Feld | Wert |
| --- | --- |
| Name | UniFi port push |
| Object types | DCIM > Interface |
| Event types | Object updated |
| Enabled | an |
| Conditions | `{"attr": "name", "value": "^Port \\d+$", "op": "regex"}` |
| Action type | Script |
| Script | unifi_port_push › UniFi port push |

Die Condition beschränkt die Rule auf die Ports, die der Sync anlegt. Ob das Device zu UniFi gehört (Tag `unifi-sync`), prüft das Script selbst.

**7. Erster echter Test** an einem unkritischen Port, nicht an einem Uplink:

- Interface bearbeiten, z. B. Tagged VLANs ändern, speichern
- Operations → Jobs: «UniFi port push» muss «Completed» zeigen, im Log steht die Änderung
- UniFi → Switch → Ports: Der Port hat den neuen Stand
- Nach dem nächsten Sync-Lauf bleibt NetBox gleich, der Sync endet mit «No changes»

## Wichtig

- **Uplinks nicht unbedacht ändern.** Wer das Native-VLAN oder die Tagged-VLANs eines Uplinks ändert (Switch_FW Port 2 zur Firewall, Port 5 zu Switch_RP, Switch_RP Port 1), kann den Switch von UniFi trennen. Dann kann UniFi ihn nicht mehr provisionieren, und die Korrektur geht nur noch am Gerät oder per Reset.
- **UniFi bleibt bei Fehlern führend.** Schlägt der Push fehl (Job «Errored» oder «Failed»), holt der nächste Sync den alten Stand aus UniFi zurück nach NetBox. Die Änderung in NetBox ist dann nach spätestens 10 Minuten wieder weg. Den Job-Log prüfen, Ursache beheben, Änderung wiederholen.
- **Jeder Sync-Lauf mit Port-Änderung startet auch den Push.** Ändert der Sync z. B. «Als verbunden markieren», feuert die Event Rule ebenfalls. Der Push findet keinen Unterschied und endet mit «Keine Änderung», er schreibt nichts nach UniFi. Unter Jobs erscheinen diese Läufe trotzdem.
- **VLANs müssen in UniFi existieren.** Ein Untagged- oder Tagged-VLAN, das in UniFi kein Netz mit dieser VLAN-ID hat, wird nicht übertragen. Der Job meldet es als Fehler.

## Sync sofort starten

Im Tab «Port VLANs» eines Switches gibt es den Knopf «Von UniFi aktualisieren». Er startet `unifi_switch_sync` sofort und lädt die Seite neu, sobald der Job fertig ist. Schlägt er fehl, erscheint ein Hinweis mit Link zum Job-Log. Der Knopf erscheint nur, wenn das Device den Tag `unifi-sync` hat und der User Scripts ausführen darf. Welches Script er startet, steht in der Plugin-Einstellung `refresh_script` (Standard `unifi_switch_sync.UniFiSwitchSync`).

## Script aktualisieren

Auf 604 als root:

```bash
cd /root/netbox-docker/plugins/netbox-port-vlan-view && git pull
cd /root/netbox-docker && docker compose cp plugins/netbox-port-vlan-view/unifi-sync/unifi_port_push.py netbox:/opt/netbox/netbox/scripts/unifi_port_push.py
```

Das Modul in NetBox bleibt bestehen, der nächste Lauf nutzt die neue Version. Kein Upload im Browser nötig (der Browser benennt doppelte Downloads um, z. B. `unifi_port_push (1).py`, und NetBox legt dann ein zweites Modul an).

## Diagnose

Zeigt die Port-Overrides, die UniFi für einen Switch gespeichert hat. Der Befehl liest nur und gibt keine Passwörter aus. `Switch_RP` durch den Namen in UniFi ersetzen:

```bash
cd /root/netbox-docker && docker compose exec -T netbox-worker /opt/netbox/netbox/manage.py shell <<'EOF'
import os, json
from scripts.unifi_port_push import UniFiClient
c = UniFiClient(os.environ['UNIFI_SYNC_URL'], os.environ['UNIFI_PUSH_USER'], os.environ['UNIFI_PUSH_PASSWORD'], 'default', 15)
for d in c.net('GET', 'stat/device'):
    if d.get('name') == 'Switch_RP':
        print(json.dumps(sorted(d.get('port_overrides', []), key=lambda o: o['port_idx']), indent=1))
EOF
```

Am schnellsten findet man einen Fehler, indem man einen Port, der in UniFi funktioniert, mit dem Port vergleicht, den der Push nicht schreiben kann. Was die Oberfläche selbst schickt, zeigen die Browser-DevTools: F12 → Network, in UniFi einen Port ändern, den Request auf `rest/device/…` öffnen, unter Payload den Eintrag mit der passenden `port_idx` ansehen.

**Beim Testen den Sync nicht dazwischen laufen lassen.** Scheitert ein Push, setzt der nächste Sync NetBox auf den Stand von UniFi zurück. Diese Änderung löst einen weiteren Push aus, der «keine Änderung» meldet. Der Job mit dem eigentlichen Fehler ist dann der **fehlgeschlagene** davor, nicht der neuste. Am besten zuerst den Sync-Knopf drücken, dann den Port in NetBox ändern. So bleiben bis zum nächsten geplanten Sync 10 Minuten.

## Fehlerbilder

| Meldung im Job-Log | Ursache | Lösung |
| --- | --- | --- |
| UNIFI_SYNC_URL / UNIFI_PUSH_USER / UNIFI_PUSH_PASSWORD sind nicht gesetzt | Schritt 2 fehlt oder Container nicht neu erstellt | Env-Datei prüfen, `docker compose up -d --force-recreate netbox netbox-worker` |
| Login bei UniFi fehlgeschlagen: … HTTP 401 | Falsches Passwort | Zeilen in `/root/unifi-sync.env` neu schreiben |
| Login vorübergehend gesperrt (zu viele Anmeldungen, HTTP 429) | UniFi OS hat zu viele Logins gezählt | 5 bis 10 Minuten warten, dann erneut. Mit der Session im Cache sollte das nicht mehr vorkommen |
| UniFi hat die Änderung nicht übernommen: Port N: forward geschickt 'native', in UniFi 'disabled' | Port war deaktiviert, Script älter als `1e7843e` | Script aktualisieren |
| UniFi hat die Änderung nicht übernommen: Port N: forward geschickt 'disabled', in UniFi 'native' | Script älter als `79dceab` | Script aktualisieren |
| UniFi hat die Änderung nicht übernommen: … (andere Felder) | UniFi verwirft einen Wert ohne Fehler | Abschnitt «Diagnose»: Overrides ausgeben und mit einem funktionierenden Port vergleichen |
| PUT rest/device/… -> HTTP 403 | User hat kein Schreibrecht im Network | Rolle von `netbox-push` prüfen |
| … wurde in UniFi nicht gefunden | Serial in NetBox passt zu keinem Switch | Serial am Device prüfen (der Sync setzt sie) |
| hat in UniFi das Port-Profil … | Port nutzt ein Profil | Profil in UniFi entfernen oder manuell mit «force» laufen lassen |
| VLAN N gibt es in UniFi nicht als Netz | VLAN nur in NetBox | Netz in UniFi anlegen oder VLAN in NetBox entfernen |

## Abschalten

1. Operations → Event Rules → «UniFi port push» → Enabled aus. Ab dann wird nichts mehr nach UniFi geschrieben.
2. Optional Script-Modul `unifi_port_push` löschen.
3. Optional die Zeilen `UNIFI_PUSH_*` aus `/root/unifi-sync.env` entfernen, Container neu erstellen, User `netbox-push` in UniFi löschen.
