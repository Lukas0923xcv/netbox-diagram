from django.urls import reverse

from netbox.plugins import get_plugin_config

PLUGIN = 'netbox_port_vlan_view'


# 23 Farben ohne Grün und Rot (reserviert für LED und Kreuz). 23 ist eine Primzahl,
# damit typische VIDs (1, 10, 20, 100, 200 ...) auf verschiedene Farben fallen.
PALETTE = [
    '#6B7280', '#2F6FED', '#1E3A8A', '#E879F9', '#D4A900', '#0E7490', '#B45309', '#8B5A2B',
    '#0FA3B1', '#7C3AED', '#F08C00', '#DB2777', '#0369A1', '#A16207', '#4338CA', '#BE185D',
    '#C03CC8', '#155E75', '#9333EA', '#CA8A04', '#6E56CF', '#475569', '#1D4ED8',
]


def vlan_color(vid):
    """Feste Farbe aus der Config, sonst eine stabile Farbe aus der Palette (VID modulo 23)."""
    colors = get_plugin_config(PLUGIN, 'vlan_colors') or {}
    color = colors.get(vid) or colors.get(str(vid))
    if color:
        return color
    return PALETTE[vid % len(PALETTE)]


def on_color(hex_color):
    """Textfarbe auf der VLAN-Farbe: Weiss oder #111827, je nach Helligkeit."""
    h = hex_color.lstrip('#')
    if len(h) != 6:
        return '#ffffff'
    r, g, b = (int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))
    lum = 0.2126 * r + 0.7152 * g + 0.0722 * b
    return '#111827' if lum > 0.55 else '#ffffff'


def vlan_dict(vlan):
    color = vlan_color(vlan.vid)
    return {
        'id': vlan.pk,
        'vid': vlan.vid,
        'name': vlan.name,
        'color': color,
        'on': on_color(color),
        'url': vlan.get_absolute_url(),
    }


def interface_data(interfaces):
    """
    Baut pro Interface die Daten, die das Frontend braucht.
    Erwartet ein Queryset mit select_related('untagged_vlan', 'qinq_svlan')
    und prefetch_related('tagged_vlans').
    """
    ports = {}
    vlans = {}
    for iface in interfaces:
        untagged = vlan_dict(iface.untagged_vlan) if iface.untagged_vlan else None
        svlan = vlan_dict(iface.qinq_svlan) if iface.qinq_svlan else None
        tagged = [vlan_dict(v) for v in sorted(iface.tagged_vlans.all(), key=lambda v: v.vid)]
        for v in [untagged, svlan, *tagged]:
            if v:
                vlans[v['id']] = v
        ports[iface.name] = {
            'id': iface.pk,
            'name': iface.name,
            'label': iface.label,
            'description': iface.description,
            'url': iface.get_absolute_url(),
            'enabled': iface.enabled,
            'connected': bool(iface.cable_id or iface.mark_connected),
            'mode': iface.mode or '',
            'untagged': untagged,
            'svlan': svlan,
            'tagged': tagged,
            'tagged_all': iface.mode == 'tagged-all',
            'poe': iface.poe_mode or '',
        }
    vlan_list = sorted(vlans.values(), key=lambda v: (v['vid'], v['name']))
    return ports, vlan_list


def panel_dict(panel):
    return {
        'id': panel.pk,
        'face': panel.face,
        'face_label': panel.get_face_display(),
        'image_url': panel.image_url,
        'port_width': panel.port_width,
        'port_height': panel.port_height,
        'positions': [
            {'name': p.interface_name, 'x': p.x, 'y': p.y, 'width': p.width, 'height': p.height}
            for p in panel.positions.all()
        ],
        'save_url': reverse('plugins:netbox_port_vlan_view:panel_positions', kwargs={'pk': panel.pk}),
    }


def physical_interface_names(interfaces):
    """Namen der physischen Interfaces in NetBox-Reihenfolge (ohne virtuelle/WLAN). Für "#N"-Positionen."""
    from dcim.constants import NONCONNECTABLE_IFACE_TYPES
    return [i.name for i in interfaces if i.type not in NONCONNECTABLE_IFACE_TYPES]


def resolve_name(name, physical_names):
    """'#3' -> Name des 3. physischen Interfaces, sonst unverändert."""
    if name.startswith('#') and name[1:].isdigit():
        idx = int(name[1:]) - 1
        return physical_names[idx] if 0 <= idx < len(physical_names) else None
    return name
