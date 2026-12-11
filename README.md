# netbox-port-vlan-view

> **Nicht mehr verwendet.** Plugin, Scripts und Doku liegen seit 2026-12-04 im Repo Homelab unter `netbox/`. Änderungen nur noch dort.

Wie das ganze System zusammenhängt (Plugin, Syncs, Push, Betrieb, SVG-Regeln): [`SYSTEM.md`](SYSTEM.md).

NetBox-Plugin, das auf einem Bild der Front- oder Rückseite eines Geräts zeigt, welcher Port in welchem VLAN ist.

Getestet mit NetBox 4.7.5 (netbox-docker 5.1.2). Mindestversion ist 4.7.0.

## Darstellung (Standard: Stil B · flach)

- **Access-Port**: Füllfarbe = VLAN, VLAN-ID als Label
- **Trunk** (Mode `tagged` / `tagged-all`): dunkel gefüllt mit weissem ≡
- **Kein VLAN**: hellgrau mit –
- **Netz ohne VLAN** (gerouteter Port, z. B. an einer Firewall): Hat ein Port weder Mode noch VLAN, aber eine IPv4-Adresse, färbt ihn das Plugin nach dem Netz der IP. Auf dem Port steht das letzte Oktett des Netzes (z. B. `.150`), der Name kommt aus der Prefix-Beschreibung, sonst aus der Interface-Beschreibung. Netze erscheinen in der Legende und in der Tabelle in einem eigenen Bereich und lassen sich wie VLANs filtern
- **Port-LEDs** oben: links grün = aktiviert und verbunden, rechts orange = PoE, grau = aus
- **Nicht verbunden**: Port «leer»: hell schraffiert, nur Rahmen und Zahl in VLAN-Farbe, Link-LED aus. Verbunden heisst: Kabel in NetBox oder «Als verbunden markieren», das der UniFi-Sync aus dem Link-Status setzt
- **Deaktiviert**: grau mit rotem Kreuz
- **VLAN-Filter**: U = untagged (gefüllt), T = tagged (weiss mit Rand in VLAN-Farbe), andere Ports ausgegraut

Im Tab lässt sich über «Stil» auf A (gerätenah) oder C (Netzwerkplan) umschalten. Der Standard wird mit `"style": "a" | "b" | "c"` in `PLUGINS_CONFIG` gesetzt.

## Funktionen

- Neuer Tab **Port VLANs** auf jedem Device
- **Farbübersicht**: Access-Ports werden in der Farbe ihres VLANs gefüllt. **O = Trunk** (Mode `tagged` oder `tagged-all`): weisser Port mit schwarzem Ring. Schwarz bedeutet, dass kein VLAN gesetzt ist.
- **Port-LEDs** oben: links grün = aktiviert und verbunden, rechts orange = PoE (PSE oder PD) gesetzt, grau = aus.
- **X = Port nicht aktiv**: schwarzes X = nicht verbunden (kein Kabel und nicht «als verbunden markiert»), rotes X = deaktiviert. Die VLAN-Farbe bleibt darunter sichtbar.
- **VLAN-Filter**: Wählt man ein VLAN aus, werden alle Ports in diesem VLAN hervorgehoben (gefüllt = untagged, mit O = tagged). Alle anderen Ports werden ausgegraut. Der Filter steht auch in der URL (`?vlan=<id>`), so lässt sich die Ansicht als Link teilen.
- Tooltip pro Port mit Mode, Untagged-VLAN, Tagged-VLANs und Status. Ein Klick öffnet das Interface.
- Tabelle mit allen VLANs auf dem Gerät und der Anzahl untagged/tagged Ports. Ein Klick auf eine Zeile setzt den Filter.
- **Tab «Port Layout» am Device-Type**: zeigt das hinterlegte Layout und wie viele Devices es nutzen. Das Layout gilt automatisch für alle Devices dieses Typs.
- **SVG mit Port-Quadraten**: Enthält ein hochgeladenes SVG `<rect data-port="N">` oder `<rect data-interface="Name">`, werden die Ports automatisch platziert (inkl. Grösse). Beispiel: `examples/usw-flex-2.5g-5-ports.svg`
- **Von UniFi aktualisieren**: Button im Tab, der das Sync-Script sofort startet (mit «Commit changes») und die Seite neu lädt, sobald der Lauf fertig ist. Schlägt er fehl, erscheint ein Hinweis mit Link zum Log. Erscheint nur bei Devices mit Tag `unifi-sync`, wenn das Script hochgeladen ist und der User `extras.run_script` hat.
- **Fehlende Interfaces anlegen**: Fehlen auf einem Device Interfaces, die im Device-Type als Template definiert sind (z. B. weil der Device-Type nachträglich gesetzt wurde), zeigt der Tab einen Hinweis mit Button. Nach einer Vorschau werden nur die fehlenden Interfaces angelegt, nichts wird gelöscht oder umbenannt. Braucht die Berechtigung `dcim.add_interface`. Die Änderungen landen normal im Changelog und lösen Events/Webhooks aus.
- **Klick-Editor** pro Device-Type und Seite: Bild hochladen (SVG, PNG, JPG, WebP) oder das Front-/Rear-Bild des Device-Types verwenden, dann die Ports der Reihe nach anklicken. Die Positionen gelten für alle Devices dieses Typs.

Die Zuordnung läuft über den Interface-Namen oder über die Position: `data-port="3"` bzw. `#3` ist das 3. physische Interface des Devices in NetBox-Reihenfolge (virtuelle und WLAN-Interfaces werden nicht gezählt). Mit `#N` funktioniert ein Layout auch dann, wenn die Interfaces auf verschiedenen Devices unterschiedlich heissen.

Bei Namen gilt: Wenn ein Device eines Typs anders benannte Interfaces hat, erscheinen diese unter «Nicht platzierte Interfaces».

## Berechtigungen

- Tab anzeigen: `dcim.view_device` und `dcim.view_interface`
- Layout bearbeiten: `dcim.change_devicetype`

Das Plugin hat keine eigenen Berechtigungen und keine REST-API.

## Installation in netbox-docker

Im netbox-docker-Verzeichnis:

1. Repo in den Plugin-Ordner klonen:

   ```bash
   git clone https://github.com/Lukas0923xcv/netbox-diagram.git plugins/netbox-port-vlan-view
   ```

2. `Dockerfile-Plugins` anlegen:

   ```dockerfile
   FROM netboxcommunity/netbox:v4.7.5

   COPY ./plugins/netbox-port-vlan-view /opt/netbox-plugins/netbox-port-vlan-view
   RUN /usr/local/bin/uv pip install /opt/netbox-plugins/netbox-port-vlan-view
   ```

   Wenn bereits ein `Dockerfile-Plugins` mit anderen Plugins existiert, nur die zwei Zeilen ergänzen. Falls euer Compose-File noch weitere Services mit dem NetBox-Image hat, dort ebenfalls `image: netbox:latest-plugins` setzen.

3. `docker-compose.override.yml`:

   ```yaml
   services:
     netbox:
       image: netbox:latest-plugins
       pull_policy: never
       build:
         context: .
         dockerfile: Dockerfile-Plugins
     netbox-worker:
       image: netbox:latest-plugins
       pull_policy: never
   ```

4. `configuration/plugins.py`:

   ```python
   PLUGINS = ["netbox_port_vlan_view"]

   PLUGINS_CONFIG = {
       "netbox_port_vlan_view": {
           # optional: feste Farben pro VLAN-ID
           "vlan_colors": {
               10: "#2e9e44",
               20: "#f0d78c",
               30: "#e8322e",
               99: "#b300ff",
           },
       },
   }
   ```

5. Bauen und starten:

   ```bash
   docker compose build --no-cache
   docker compose up -d
   ```

   Die Migration läuft beim Start von netbox-docker automatisch. Prüfen lässt sie sich mit:

   ```bash
   docker compose exec netbox /opt/netbox/netbox/manage.py showmigrations netbox_port_vlan_view
   ```

Das Plugin bringt keine statischen Dateien mit, `collectstatic` ist nicht nötig. Hochgeladene Bilder landen im Media-Volume unter `port-vlan-view/`.

## Konfiguration

| Einstellung | Standard | Beschreibung |
|---|---|---|
| `style` | `b` | Standard-Darstellung: `a` gerätenah, `b` flach, `c` Netzwerkplan |
| `refresh_script` | `unifi_switch_sync.UniFiSwitchSync` | Custom Script (Modul.Klasse) für den Button «Von UniFi aktualisieren» im Tab. Leer = kein Button |
| `refresh_tag` | `unifi-sync` | Button nur bei Devices mit diesem Tag |
| `vlan_colors` | `{}` | Feste Farbe pro VLAN-ID. VLANs ohne Eintrag bekommen eine feste Farbe aus einer Palette mit 23 Farben (VID modulo 23). Für Netze ohne VLAN gilt das Netz als Schlüssel, z. B. `"10.0.150.0/24": "#F08C00"`. |
| `no_vlan_color` | `#111111` | Farbe für Ports ohne VLAN |
| `default_port_width` | `3.0` | Startbreite eines Markers in % der Bildbreite |
| `default_port_height` | `12.0` | Starthöhe eines Markers in % der Bildhöhe |

## Bedienung

1. Device öffnen, Tab **Port VLANs**, **Front einrichten** klicken
2. Bild hochladen oder «Bild des Device-Types verwenden»
3. Breite/Höhe der Marker ungefähr auf die Portgrösse einstellen
4. Das erste Interface ist bereits ausgewählt. Auf den Port im Bild klicken, danach springt die Auswahl zum nächsten Interface.
5. Mit Zoom (bis 300%) lassen sich kleine Ports genau treffen. Marker können gezogen werden, die Pfeiltasten verschieben sie um 0.1% (mit Shift um 1%), `Entf` entfernt einen Marker.
6. **Speichern**

Ein Tipp für SVGs: Ein Bild mit wenig Rand um das Gerät herum macht die Prozentwerte genauer und die Ansicht grösser.

## Hinweis zu SVG

SVG-Dateien werden im Plugin nur per `<img>` angezeigt, dort führt der Browser keine Skripte aus. Öffnet jemand die Datei direkt über `/media/...`, gilt das nicht. Deshalb sollten nur vertrauenswürdige Benutzer `dcim.change_devicetype` haben, was in der Regel ohnehin der Fall ist.

## Update

```bash
cd /root/netbox-docker/plugins/netbox-port-vlan-view && git pull
cd /root/netbox-docker
docker compose build --no-cache netbox
docker compose up -d
```

Neue Migrationen laufen beim Start automatisch.

## UniFi port push (NetBox → UniFi)

Im Ordner [`unifi-sync/`](unifi-sync/) liegt ein Custom Script, das Port-Änderungen aus NetBox (VLANs, Mode, Aktiviert, Beschreibung) per Event Rule nach UniFi OS Server schreibt. Es ist kein Teil des Plugins und wird separat in NetBox hochgeladen. Einrichtung siehe [`unifi-sync/README.md`](unifi-sync/README.md).
