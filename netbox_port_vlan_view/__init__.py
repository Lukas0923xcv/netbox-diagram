from netbox.plugins import PluginConfig

__version__ = '0.1.0'


class PortVlanViewConfig(PluginConfig):
    name = 'netbox_port_vlan_view'
    verbose_name = 'Port VLAN View'
    description = 'Visualisiert auf einem Gerätebild, welcher Port in welchem VLAN ist'
    version = __version__
    author = 'Lukas Dalloz'
    base_url = 'port-vlan-view'
    min_version = '4.7.0'
    default_settings = {
        # Feste Farben pro VLAN-ID, z. B. {10: '#2e9e44', 20: '#f0d78c'}.
        # VLANs ohne Eintrag bekommen automatisch eine Farbe aus der Palette.
        'vlan_colors': {},
        # Standard-Darstellung: 'a' gerätenah, 'b' flach, 'c' Netzwerkplan (im Tab umschaltbar)
        'style': 'b',
        # Custom Script für den Button «Von UniFi aktualisieren» (Modul.Klasse). Leer = kein Button.
        'refresh_script': 'unifi_switch_sync.UniFiSwitchSync',
        # Button nur bei Devices mit diesem Tag zeigen
        'refresh_tag': 'unifi-sync',
        # Farbe für Ports ohne VLAN (Mode leer)
        'no_vlan_color': '#111111',
        # Standardgrösse eines Port-Markers in % der Bildbreite/-höhe
        'default_port_width': 3.0,
        'default_port_height': 12.0,
    }

    def ready(self):
        super().ready()
        from . import views  # noqa: F401  registriert den Device-Tab


config = PortVlanViewConfig
