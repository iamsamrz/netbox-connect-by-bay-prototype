from netbox.plugins import PluginConfig


class ConnectByBayConfig(PluginConfig):
    name = "netbox_connect_by_bay"
    verbose_name = "Connect by bay"
    description = "Select a cable endpoint by its enclosure bay."
    version = "0.3.0"
    base_url = "connect-by-bay"
    min_version = "4.7.0"
    max_version = "4.7.99"


config = ConnectByBayConfig
