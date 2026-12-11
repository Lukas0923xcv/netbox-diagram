# OPNsense sync (OPNsense → NetBox)

Custom Script `opnsense_sync.py`. Liest Interfaces, IPv4-Adressen, VLANs und CARP-VIPs über die OPNsense REST API und schreibt sie als ein Device (FW-01) in NetBox. Nur Unterschiede werden gespeichert, nichts wird gelöscht. Auf OPNsense-Seite nur lesend, kein NetBox-Token nötig. Kein Teil des Plugins.

## Voraussetzungen

- OPNsense-User mit API-Key, Privileges: Status: Interfaces, Interfaces: Virtual IPs: Settings, Interfaces: VLAN
- `OPNSENSE_URL`, `OPNSENSE_KEY`, `OPNSENSE_SECRET` als Env in netbox und netbox-worker (z. B. in derselben Env-Datei wie der UniFi-Sync)
- Site, Device-Name, Hersteller und Typ stehen oben im Script unter «settings»

## Installieren / aktualisieren

Auf dem NetBox-Host als root:

```bash
cd /root/netbox-docker/plugins/netbox-port-vlan-view && git pull
cd /root/netbox-docker && docker compose cp plugins/netbox-port-vlan-view/opnsense-sync/opnsense_sync.py netbox:/opt/netbox/netbox/scripts/opnsense_sync.py
docker compose restart netbox-worker
```

Beim ersten Mal stattdessen in NetBox hochladen (Customization → Scripts → Hinzufügen). Danach immer per `docker compose cp`, sonst legt NetBox bei umbenannten Downloads ein zweites Modul an.

## Ausführen

- Erster Lauf: «Commit changes» aus, «show raw» an. «show raw» loggt die API-Antworten, Passwörter und Keys erscheinen als `***`.
- Danach: «Commit changes» an, «Recurs every» 60 Minuten.
- Jeder Lauf endet mit `done: N objects created or changed, … interfaces on FW-01`.

Bei physischen Interfaces übernimmt der Sync den Link-Status (`status` in `interfaces_info`) als «Als verbunden markieren»: `up` = verbunden, sonst nicht. Ports mit Kabel in NetBox lässt er aus. Damit zeigt der Tab «Port VLANs» verbundene Ports gefüllt. Fehlt das Feld in der API-Antwort, ändert der Sync nichts. Prüfen lässt sich das mit «show raw».

IPs, die in NetBox einem anderen Objekt gehören (z. B. einer VM aus pve2netbox), werden nicht verändert, nur als Warnung geloggt. CARP-VIPs werden als FHRP-Gruppen (Protokoll CARP, VHID) angelegt.
