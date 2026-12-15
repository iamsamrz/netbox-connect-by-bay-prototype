# Connect by bay for NetBox

A runnable Python prototype for a bay-first cable endpoint picker, based on [NetBox discussion #24020](https://github.com/netbox-community/netbox/discussions/24020). It uses fictional devices and local state to demonstrate the selection and save checks. No NetBox instance or dependencies are needed.

```sh
python3 connect_by_bay.py
python3 -m unittest -v
```

Both the Top and Middle DUTs have a port named `eth0`. Selecting Middle returns only the Middle DUT's eligible ports. Bottom is empty and offers no ports. If a replacement DUT also has `eth0`, a selection made before the swap is rejected. Reselecting Middle lets the operator connect to the replacement with the same bay label.

## Mapping to a NetBox plugin

Use a dedicated plugin view linked from the enclosure's device page. Resolve the bay by its database ID within that enclosure, look up its current `DeviceBay.installed_device`, and list permitted, physically cableable interfaces for that device. Pass the bay, expected occupant ID, and selected interface ID back on save.

In a real implementation, enforce NetBox permissions, lock and re-read the bay and endpoint in a database transaction, verify the interface still belongs to the chosen occupant, then validate and save the cable using NetBox's cable model. Keep the bay label on the cable. The Python prototype simulates that flow in memory. It does not install into NetBox or write cable records.

[NetBox plugin views](https://netbox.readthedocs.io/en/stable/plugins/development/views/) · [Stock cable form](https://github.com/netbox-community/netbox/blob/main/netbox/dcim/forms/connections.py)
