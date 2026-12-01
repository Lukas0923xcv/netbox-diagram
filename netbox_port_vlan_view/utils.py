import colorsys

from django.urls import reverse

from netbox.plugins import get_plugin_config

PLUGIN = 'netbox_port_vlan_view'


def vlan_color(vid):
    """Feste Farbe aus der Config, sonst eine stabile Farbe aus der VLAN-ID (Golden-Angle-Verteilung)."""
    colors = get_plugin_config(PLUGIN, 'vlan_colors') or {}
    color = colors.get(vid) or colors.get(str(vid))
    if color:
        return color
    hue = (vid * 0.618033988749895) % 1
    r, g, b = colorsys.hls_to_rgb(hue, 0.55, 0.65)
    return '#{:02x}{:02x}{:02x}'.format(int(r * 255), int(g * 255), int(b * 255))


def vlan_dict(vlan):
    return {
        'id': vlan.pk,
        'vid': vlan.vid,
        'name': vlan.name,
        'color': vlan_color(vlan.vid),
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
