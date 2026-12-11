# Systembeschreibung netbox-diagram

Dieses Dokument beschreibt das ganze System: was es tut, wie die Teile zusammenhängen, wie man es betreibt und wie man Änderungen macht. Es richtet sich an Menschen und an KI-Assistenten, die am Repo arbeiten. Die Detailanleitungen stehen in [`README.md`](README.md), [`unifi-sync/README.md`](unifi-sync/README.md) und [`opnsense-sync/README.md`](opnsense-sync/README.md).

## Regeln für Assistenten

**SVG-Anfragen:** Wenn jemand eine SVG für ein Gerät will, zuerst zurückfragen und nichts zeichnen, bevor die Antwort da ist:

1. Genauer Modellname mit Revision, z. B. «Sophos SG 135 Rev. 2» statt «Sophos Firewall».
2. Ein Foto oder Produktbild der Seite mit den Ports, Front oder Rückseite. Daran orientiert sich die Zeichnung, nicht an der eigenen Erinnerung.
3. Welches Betriebssystem läuft und wie die Interfaces in NetBox heissen, z. B. `eth0` unter Sophos oder `igb0` unter OPNsense. Davon hängt ab, ob die SVG `data-port` oder `data-interface` braucht (siehe Abschnitt SVG).

Hintergrund: Die erste SG-135-SVG war aus Herstellerangaben gezeichnet und passte nicht zum echten Gerät (Rev. 1/2 hat VGA und zwei Viererblöcke). Unter OPNsense liegen die Interfaces ausserdem in anderer Reihenfolge als die Beschriftung am Gehäuse.

**Weitere Regeln:**

- Keine Zugangsdaten ins Repo, in Logs oder in Doku. Passwörter liegen in Proton Pass, auf dem Server nur in der Env-Datei mit Rechten 600.
- Die Env-Datei nie mit `source` in die Shell laden. Zeichen wie `&` oder `#` im Passwort werden sonst als Shell-Befehle ausgeführt und landen im Terminal. Werte nur innerhalb der Container prüfen (`docker compose exec netbox-worker printenv NAME`).
- Commit-Messages und Doku auf Deutsch, Schweizer Rechtschreibung (ss statt ß).
- Vor Aussagen über den Ist-Zustand in NetBox, UniFi oder OPNsense nachschauen, nicht raten.

## Überblick

```
             UniFi OS Server (Network 10.6)                    OPNsense (FW-01, Sophos SG 135)
             https://192.168.1.135:11443                       REST API
                 │            ▲                                     │
     unifi_switch_sync      unifi_port_push                    opnsense_sync
     (lesen, alle 10 min)   (schreiben, per Event Rule)        (lesen, stündlich)
                 ▼            │                                     ▼
          ┌─────────────────────────────────────────────────────────────┐
          │ NetBox 4.7.5 (netbox-docker)                                │
          │   Devices, Interfaces, VLANs, IPs, Prefixe                  │
          │   Plugin netbox-port-vlan-view: Tab «Port VLANs»            │
          └─────────────────────────────────────────────────────────────┘
```

Das Repo enthält vier Teile:

| Teil | Ordner | Art | Aufgabe |
| --- | --- | --- | --- |
| Plugin `netbox-port-vlan-view` | `netbox_port_vlan_view/` | NetBox-Plugin (Python-Paket) | Zeigt Ports auf einem Gerätebild, eingefärbt nach VLAN oder Netz, mit Status und LEDs |
| UniFi-Sync | `unifi-sync/unifi_switch_sync.py` | Custom Script | UniFi → NetBox: Switches, Ports, VLANs, Link-Status |
| UniFi-Push | `unifi-sync/unifi_port_push.py` | Custom Script | NetBox → UniFi: Port-Änderungen in NetBox auf den Switch schreiben |
| OPNsense-Sync | `opnsense-sync/opnsense_sync.py` | Custom Script | OPNsense → NetBox: Interfaces, IPs, VLANs, CARP-VIPs, Link-Status |
| Beispiel-SVGs | `examples/` | Bilder | Gerätebilder mit Port-Markierungen zum Hochladen |

Die Custom Scripts sind kein Teil des Plugins. Sie werden separat nach NetBox kopiert und laufen im Container `netbox-worker`.

## Das Plugin

### Was es anzeigt

- **Tab «Port VLANs» am Device:** Das Bild des Gerätetyps mit einem Marker pro Port. Darüber eine Legende, ein VLAN-Filter und eine Stilwahl, darunter eine Tabelle mit allen VLANs und Netzen des Geräts.
- **Tab «Port Layout» am Gerätetyp:** Die hinterlegten Bilder (Front, Rear) und der Link zum Editor.
- **Editor:** Bild hochladen, Ports per Klick platzieren oder aus einer SVG übernehmen, Grösse und Position anpassen.
- **Menü «Port VLAN Panels»:** Liste aller Layouts.

### Darstellung (Stil B, Standard)

Ein Port zeigt drei Dinge gleichzeitig: welches VLAN oder Netz, welcher Typ und welcher Zustand.

| Fall | Aussehen |
| --- | --- |
| Access-Port, verbunden | Gefüllt in VLAN-Farbe, VID als Zahl |
| Trunk (Mode Tagged / Tagged All), verbunden | Dunkel gefüllt (`#1F2937`), Symbol ≡ |
| Nicht verbunden | Hell schraffiert, nur Rahmen in VLAN-Farbe |
| Deaktiviert | Hellgrau mit rotem X |
| Kein VLAN, keine IP | Hellgrau mit – |
| Kein VLAN, aber IPv4 (gerouteter Port) | Farbe des Netzes, Text = letztes Oktett, z. B. `.150` |
| LED links (grün) | Link, also verbunden |
| LED rechts (orange) | PoE aktiv |

«Verbunden» heisst in NetBox: Das Interface hat ein Kabel oder «Als verbunden markieren». Die Syncs setzen «Als verbunden markieren» aus dem Link-Status von UniFi bzw. OPNsense.

**Farben:**
- VLANs bekommen eine feste Farbe aus einer Palette mit 23 Farben ohne Grün und Rot (VID modulo 23).
- Netze ohne VLAN bekommen ihre Farbe aus der Netzadresse.
- Feste Farben pro VLAN oder Netz setzt man in `vlan_colors`.

**Netze ohne VLAN:** Ein Port ohne Mode und ohne VLAN, aber mit IPv4, wird nach dem kleinsten Prefix gefärbt, das die IP enthält. Der Name kommt aus der Prefix-Beschreibung, sonst aus der Interface-Beschreibung ohne den Teil in Klammern («IOT (opt4)» wird zu «IOT»). Gedacht für Firewalls, wo geroutete Ports normal sind.

### Aufbau des Codes

| Datei | Inhalt |
| --- | --- |
| `__init__.py` | PluginConfig, Standard-Einstellungen, `base_url = port-vlan-view`, `min_version = 4.7.0` |
| `models.py` | `PanelImage` (Bild pro Gerätetyp und Seite front/rear, Standardgrösse der Marker) und `PortPosition` (Interface-Name oder `#N`, x/y/Breite/Höhe in Prozent) |
| `migrations/` | `0001_initial`, `0002_port_size` |
| `svg_import.py` | Liest `<rect data-port>` / `<rect data-interface>` aus einer SVG, rechnet Transformationen ein, gibt Prozentwerte zurück. Lehnt DOCTYPE/ENTITY und Dateien über 5 MB ab |
| `utils.py` | Farben, `interface_data()` (Daten pro Port fürs Frontend inkl. Netz-Fallback), `panel_dict()`, Zuordnung `#N` → N-tes physisches Interface |
| `views.py` | Tabs, Editor, Speichern der Positionen, Sync-Knopf (startet ein Custom Script als Job), Job-Status, fehlende Interfaces anlegen |
| `urls.py` | Routen unter `/plugins/port-vlan-view/` |
| `navigation.py` | Menüeintrag |
| `templates/netbox_port_vlan_view/` | HTML mit eingebettetem CSS und JS. `_styles.html` (Stile A/B/C), `_view_js.html` (Anzeige), `_editor_js.html` (Editor), `device_tab.html`, `devicetype_tab.html`, `editor.html`, `panel_list.html`, `sync_interfaces.html` |

CSS und JS stehen direkt in den Templates. Das Plugin hat keine statischen Dateien, `collectstatic` ist nie nötig.

### Zuordnung Marker → Interface

Eine `PortPosition` hat als Namen entweder einen Interface-Namen (`igb4`, `Port 2`) oder `#N`.

- `#N` heisst: das N-te **physische** Interface des Devices in NetBox-Reihenfolge. Virtuelle Interfaces, LAGs und WLAN zählen nicht mit. Das macht ein Layout für alle Devices eines Typs nutzbar, auch wenn die Interfaces je nach Device anders heissen.
- Ein fester Name passt nur, wenn das Interface genau so heisst. Das braucht man, wenn die Reihenfolge der Interfaces nicht der Reihenfolge am Gehäuse entspricht (OPNsense auf der SG 135).

### Sync-Knopf im Tab

«Von UniFi aktualisieren» startet das Script aus `refresh_script` (Standard `unifi_switch_sync.UniFiSwitchSync`) mit «Commit changes» als Job. Die Seite fragt den Job-Status ab und lädt neu, sobald er fertig ist. Bei einem Fehler erscheint ein Link zum Job-Log. Der Knopf erscheint nur bei Devices mit dem Tag aus `refresh_tag` (`unifi-sync`) und für User mit `extras.run_script`.

### Einstellungen

In `configuration/plugins.py` unter `PLUGINS_CONFIG["netbox_port_vlan_view"]`:

| Einstellung | Standard | Bedeutung |
| --- | --- | --- |
| `style` | `b` | Standardstil: `a` gerätenah, `b` flach, `c` Netzwerkplan |
| `vlan_colors` | `{}` | Feste Farben, Schlüssel VID (`100`) oder Netz (`"10.0.150.0/24"`) |
| `refresh_script` | `unifi_switch_sync.UniFiSwitchSync` | Script für den Sync-Knopf, leer = kein Knopf |
| `refresh_tag` | `unifi-sync` | Knopf nur bei Devices mit diesem Tag |
| `no_vlan_color` | `#111111` | Farbe für Ports ohne VLAN |
| `default_port_width` / `default_port_height` | `3.0` / `12.0` | Startgrösse neuer Marker in Prozent |

## Die Custom Scripts

### UniFi-Sync (`unifi_switch_sync.py`, UniFi → NetBox)

- Liest Switches, Ports, Port-Profile und Netze mit einem **View-Only-User** (`netbox-sync`).
- Schreibt Hersteller, Gerätetyp, VLANs, ein Device pro Switch, ein Interface «Port N» pro Port, Mode und VLANs, den Port-Namen als Beschreibung, eine IP am virtuellen Interface `mgmt`, Tag `unifi-sync` und den Link-Status als «Als verbunden markieren».
- Speichert nur Unterschiede und löscht nichts.
- Läuft geplant alle 10 Minuten, zusätzlich per Knopf im Tab.
- Env: `UNIFI_SYNC_URL`, `UNIFI_SYNC_USER`, `UNIFI_SYNC_PASSWORD`.

### UniFi-Push (`unifi_port_push.py`, NetBox → UniFi)

- Wird von der Event Rule «UniFi port push» ausgelöst: Interface, Object updated, Bedingung Name `^Port \d+$`.
- Gilt nur für Devices mit Tag `unifi-sync`.
- Schreibt Untagged VLAN, Tagged VLANs, Mode, Aktiviert und Beschreibung als Port-Override in UniFi. UniFi provisioniert danach den Switch.
- Schickt immer die vollständige `port_overrides`-Liste und liest sie danach zurück. Hat UniFi einen Wert verworfen, endet der Job mit «nicht übernommen».
- Uplinks und Ports mit Port-Profil werden nur mit «force» geändert.
- Nutzt einen eigenen User mit Schreibrecht (`netbox-push`). Die Login-Session liegt eine Stunde im Redis-Cache, sonst sperrt UniFi nach vielen Logins mit HTTP 429.
- Env: `UNIFI_SYNC_URL`, `UNIFI_PUSH_USER`, `UNIFI_PUSH_PASSWORD`.

**Eigenheiten von UniFi 10.6**, die der Push berücksichtigt:
- `port_table[].enable` bleibt auch bei deaktivierten Ports `true`. Entscheidend sind `port_table[].enabled` und `forward == "disabled"`.
- Deaktivieren braucht `forward: disabled`, Port Security an mit leerer MAC-Liste, `op_mode: switch` sowie leere Native- und Voice-Netze. Nur `forward` allein verwirft UniFi ohne Fehlermeldung.
- Aktivieren braucht ein Native-Netz. Fehlt eins, setzt der Push Default (VLAN 1). Port Security, `op_mode` und ein leeres Voice-Netz werden dabei entfernt.
- `forward` je nach Tagged VLAN Management: Block All → `native`, Allow All → `all`, Custom → `customize`.

Ablauf und Folgen: Scheitert ein Push, holt der nächste Sync den Stand aus UniFi zurück nach NetBox. Jede Änderung durch den Sync löst wieder einen Push aus, der dann «keine Änderung» meldet. Beim Fehlersuchen deshalb den **fehlgeschlagenen** Job ansehen, nicht den neusten.

### OPNsense-Sync (`opnsense_sync.py`, OPNsense → NetBox)

- Liest Interfaces, IPv4, VLANs und CARP-VIPs über die OPNsense-API (Key/Secret, nur lesend).
- Schreibt Device FW-01 (Site Zuhause, Gerätetyp SG135, Rolle Firewall, Tag `opnsense-sync`), Interfaces mit Beschreibung «Name (Kennung)», IPs und Prefixe.
- VLAN-Interfaces (`vlan01` …) werden virtuell, bekommen den Parent und das Untagged VLAN. Der Parent wird Tagged mit diesen VLANs.
- Nimmt den Link-Status (`status` = `up`) als «Als verbunden markieren» für physische Interfaces ohne Kabel.
- CARP-VIPs werden FHRP-Gruppen.
- Einstellungen oben im Script (Device-Name, Site, Typ). Env: `OPNSENSE_URL`, `OPNSENSE_KEY`, `OPNSENSE_SECRET`.
- Läuft stündlich. «Show raw» loggt die API-Antworten mit maskierten Geheimnissen.

## Betrieb auf dem NetBox-Host

### Pfade

| Was | Wo |
| --- | --- |
| netbox-docker | `/root/netbox-docker` |
| Plugin-Quelle für das Image | Pfad im `COPY` von `/root/netbox-docker/Dockerfile-Plugins`, Ziel `/opt/netbox-plugins/netbox-port-vlan-view` |
| Clone dieses Repos | `/root/netbox-docker/netbox-diagram` |
| Plugin-Konfiguration | `/root/netbox-docker/configuration/plugins.py` |
| Image mit Plugin | `netbox:latest-plugins` (Override-Datei, `pull_policy: never`) |
| Custom Scripts im Container | `/opt/netbox/netbox/scripts/` (Volume, von netbox und netbox-worker geteilt) |
| Zugangsdaten | `/root/unifi-sync.env`, über `env_file` an netbox und netbox-worker |
| Hochgeladene Gerätebilder | Media-Volume unter `port-vlan-view/` |

Den tatsächlichen Plugin-Pfad zeigt `grep -n COPY /root/netbox-docker/Dockerfile-Plugins`. Er muss auf einen Ordner zeigen, in dem `pyproject.toml` und `netbox_port_vlan_view/` liegen.

### Plugin aktualisieren

Bei Änderungen am Plugin muss das Image neu gebaut werden:

```bash
cd <Plugin-Quelle aus dem COPY> && git pull
cd /root/netbox-docker && docker compose build --no-cache netbox && docker compose up -d
```

Neue Migrationen laufen beim Start automatisch. Prüfen: `docker compose exec netbox /opt/netbox/netbox/manage.py showmigrations netbox_port_vlan_view`.

### Scripts aktualisieren

Scripts brauchen keinen Neubau, nur Kopieren in den Container:

```bash
cd /root/netbox-docker/netbox-diagram && git pull
cd /root/netbox-docker
docker compose cp netbox-diagram/unifi-sync/unifi_port_push.py   netbox:/opt/netbox/netbox/scripts/unifi_port_push.py
docker compose cp netbox-diagram/unifi-sync/unifi_switch_sync.py netbox:/opt/netbox/netbox/scripts/unifi_switch_sync.py
docker compose cp netbox-diagram/opnsense-sync/opnsense_sync.py  netbox:/opt/netbox/netbox/scripts/opnsense_sync.py
docker compose restart netbox-worker
```

Prüfen, ob die neue Version drin ist: `docker compose exec netbox grep -c "<neuer Text>" /opt/netbox/netbox/scripts/<datei>.py`.

Nur beim ersten Mal wird ein Script im Browser hochgeladen (Customization → Scripts → Hinzufügen). Danach nie mehr per Browser: Der Browser benennt doppelte Downloads um (`datei (1).py`), und NetBox legt dann ein zweites Modul an.

### Wenn `git pull` «divergent branches» meldet

Die Historie auf GitHub wurde umgeschrieben. Lokale Änderungen sichern und auf GitHub-Stand setzen:

```bash
git status -s
git fetch origin
git branch backup-vor-reset
git reset --hard origin/main
```

## Änderungen machen

### Entwicklungsablauf

1. Repo klonen, Änderung machen.
2. Lokal testen. Für das Plugin eine Test-NetBox 4.7 mit dem Plugin als Editable-Install (`pip install -e .`). Testdaten so anlegen, dass sie dem echten Fall entsprechen, zum Beispiel ein Device wie FW-01 mit den gleichen Interfaces und IPs. Ergebnis per Screenshot prüfen, dabei auf JavaScript-Fehler achten.
3. Scripts mindestens mit `python3 -m py_compile` prüfen. Für UniFi-Logik gegen einen nachgebauten Server testen, der sich wie UniFi verhält. Zum Beispiel verwirft er Werte, die UniFi verwirft.
4. Commit mit deutscher Message, Push auf `main`.
5. Auf dem Host einspielen (siehe oben) und dort mit echten Daten testen.
6. Doku im passenden README nachführen.

### Typische Änderungen

| Ziel | Wo |
| --- | --- |
| Aussehen der Ports, Farben, Schraffur, LEDs | `templates/.../_styles.html` |
| Was ein Port anzeigt, Tooltip, Legende, Filter | `templates/.../_view_js.html` |
| Welche Daten pro Port ans Frontend gehen | `utils.py` → `interface_data()`, Queryset in `views.py` → `DevicePortVlanView` |
| Editor | `templates/.../_editor_js.html`, `views.py` → `PanelEditorView` |
| Neue Felder am Layout | `models.py` und neue Migration (`manage.py makemigrations netbox_port_vlan_view`) |
| Was der UniFi-Push schreibt | `unifi_port_push.py` → `_apply()`, Vergleich in `_effective()` und `_desired()` |
| Was der OPNsense-Sync schreibt | `opnsense_sync.py` → `sync()` |
| Neue Einstellung | `__init__.py` → `default_settings`, Tabelle in README und hier |

### Fehler in UniFi untersuchen

UniFi verwirft unbekannte oder unpassende Werte oft ohne Fehler. Vorgehen:

1. Gespeicherte Overrides ausgeben (Befehl im Abschnitt «Diagnose» in `unifi-sync/README.md`).
2. Einen Port, der in UniFi funktioniert, mit dem fehlerhaften vergleichen.
3. Mitschneiden, was die UniFi-Oberfläche schickt: F12 → Network → Port ändern → Request `rest/device/…` → Payload.
4. `_apply()` so anpassen, dass es genau diese Felder schreibt.

Beim Testen nicht den Sync dazwischen laufen lassen. Am besten zuerst den Sync-Knopf drücken, dann bleiben 10 Minuten bis zum nächsten geplanten Lauf.

## SVG-Gerätebilder

### Vor dem Zeichnen

Siehe «Regeln für Assistenten» oben: Modell mit Revision, Foto, Betriebssystem und Interface-Namen klären. Danach das Foto möglichst genau nachzeichnen: Reihenfolge, Gruppierung (Viererblöcke, Abstände), Beschriftungen, weitere Anschlüsse (Strom, USB, COM, VGA, Reset). Alles, was kein Netzwerkport ist, bekommt kein `data-`-Attribut.

### Aufbau

```xml
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1500 320" width="1500" height="320">
  <!-- Gehäuse, Anschlüsse, Beschriftungen ... -->

  <!-- Port-Quadrate für netbox-port-vlan-view -->
  <g fill="none" stroke="none">
    <rect data-port="1" x="462" y="110" width="96" height="80"/>
    <rect data-port="2" x="562" y="110" width="96" height="80"/>
  </g>
</svg>
```

- Pro Netzwerkport ein `<rect>` in einer Gruppe mit `fill="none" stroke="none"`. Die Rechtecke sind unsichtbar, das Plugin zeichnet seine Marker an ihre Stelle.
- `data-port="N"` → N-tes physisches Interface (wird zu `#N`). Passt, wenn die Interface-Reihenfolge in NetBox der Reihenfolge am Gehäuse entspricht, z. B. UniFi «Port 1…5» oder Sophos `eth0…eth7`.
- `data-interface="igb4"` → genau dieses Interface. Nötig, wenn die Reihenfolge abweicht, z. B. OPNsense auf der SG 135 (eth0–3 = igb4–7, eth4–7 = igb0–3).
- Rechteck etwa so gross wie die Buchse, damit Marker und Buchse übereinander liegen.
- `viewBox` eng ums Gerät, wenig Rand. Die Prozentwerte werden genauer und die Ansicht grösser.
- Kein DOCTYPE, keine ENTITY, keine Skripte, unter 5 MB. Schriften als einfache Familie (`Arial, sans-serif`).
- Gruppen mit `transform` sind erlaubt, der Import rechnet sie ein.

### Ablage und Prüfung

- Datei als `examples/<hersteller>-<modell>-<seite>.svg`, Varianten mit Zusatz, z. B. `sophos-sg135-rear-opnsense.svg`.
- Kommentar oben in der SVG: Modell, Revision, Seite und Zuordnung der Ports.
- Vor dem Commit den Import prüfen: `parse_svg_ports()` aus `svg_import.py` muss alle Ports ohne Warnung finden. Die SVG als PNG rendern (z. B. mit cairosvg) und mit dem Foto vergleichen.
- Hochladen: Gerätetyp → Tab «Port Layout» → Front/Rear → SVG hochladen. Ein vorhandenes Bild wird ersetzt.

### Vorhandene SVGs

| Datei | Gerät | Zuordnung |
| --- | --- | --- |
| `usw-flex-2.5g-5-ports.svg` | UniFi USW-Flex-2.5G-5, Front | `data-port` 1–5 = Port 1–5 |
| `pve-z890-ud-wifi6e-rear.svg` | Inter-Tech IPC 4U-4129L mit Gigabyte Z890 UD WIFI6E, Rückseite | `data-port` 1 = RJ45 |
| `sophos-sg135-rear.svg` | Sophos SG 135 Rev. 1/2, Rückseite, Sophos-Firmware | `data-port` 1–8 = eth0–eth7 |
| `sophos-sg135-rear-opnsense.svg` | dieselbe Hardware unter OPNsense | `data-interface`: eth0–3 = igb4–7, eth4–7 = igb0–3 |

## Fehlerbilder

| Symptom | Ursache | Lösung |
| --- | --- | --- |
| Tab zeigt das Bild, aber alles hell schraffiert | Kein Port gilt als verbunden | Sync mit Link-Status laufen lassen oder Kabel / «Als verbunden markieren» setzen |
| Port gefüllt, aber grau mit – | Kein VLAN und keine IPv4 am Interface | VLAN zuweisen oder IP setzen |
| Ports an falscher Stelle | Interface-Reihenfolge passt nicht zu `data-port` | SVG mit `data-interface` verwenden oder Marker im Editor verschieben |
| Marker grau gestrichelt und leer | Interface mit diesem Namen gibt es am Device nicht | Interface anlegen (Knopf «Fehlende Interfaces anlegen» im Tab) oder Layout anpassen |
| Plugin-Änderung nicht sichtbar | Image nicht neu gebaut oder `COPY` zeigt auf alten Ordner | `Dockerfile-Plugins` prüfen, `docker compose build --no-cache netbox` |
| Script-Änderung nicht wirksam | `git pull` fehlgeschlagen oder falscher Pfad beim `cp` | Ausgabe von `git pull` prüfen, mit `grep -c` im Container kontrollieren |
| Push: «nicht übernommen» | UniFi verwirft Felder | Abschnitt «Fehler in UniFi untersuchen» |
| Push/Sync: HTTP 429 | Zu viele Logins bei UniFi OS | 5–10 Minuten warten |
