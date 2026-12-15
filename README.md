# Connect by bay for NetBox

[![NetBox integration tests](https://github.com/iamsamrz/netbox-connect-by-bay-prototype/actions/workflows/integration.yml/badge.svg?branch=main&event=push)](https://github.com/iamsamrz/netbox-connect-by-bay-prototype/actions/workflows/integration.yml)

A NetBox 4.7 plugin that opens a cable form from an enclosure's device page. Pick a bay to see the available physical interfaces on its installed DUT. If the DUT is swapped while the form is open, NetBox rejects the stale submission and asks you to choose the bay again. The cable label defaults to the bay name.

This addresses the bay-labeled wiring example in [NetBox discussion #24020](https://github.com/netbox-community/netbox/discussions/24020).

## Install

Install the package in the NetBox virtual environment and add it to that instance's plugin list.

```sh
/opt/netbox/venv/bin/python -m pip install .
```

```python
# netbox/netbox/configuration.py
PLUGINS = ["netbox_connect_by_bay"]  # Append to any existing plugins.
```

Restart NetBox after changing the configuration. The plugin uses NetBox's existing models and has no migrations.

## Connect an interface

1. Open an enclosure's device page and select **Connect by bay**. Choose the bay and the source device, then click **Show available ports**.
2. Select a free source port and a free DUT port, then check the cable label. Each picker shows only eligible ports on its selected device.
3. Click **Create cable**. If the DUT changed or a port became unavailable, refresh the selection and choose an available port.

The action requires permission to add cables and view the relevant devices, device bays, and interfaces. It creates new interface-to-interface cables.

## Move a cable after a DUT swap

1. Open the enclosure and select **Move bay cable**, then choose the bay containing the replacement DUT.
2. Choose the existing cable labeled with that bay name, such as `Middle`. Search by cable ID, device name, or port name to narrow the picker, and use the displayed endpoints to identify the correct cable. Click **Review cable ends**.
3. Select the outgoing DUT end and an available port on the replacement DUT, then click **Preview cable move**. Check the before-and-after endpoints, the end that stays connected, the cable ID, and the label. Click **Confirm cable move** to apply the preview.

The move requires permission to view the cable and endpoints and change the cable. It supports cables with one interface at each end. If the replacement port is taken, the cable changes, or the bay occupant changes again, refresh the selection before saving.

## Test

The integration suite exercises the rendered NetBox form and saves real cable records in Django's test database. It covers duplicate interface names across different DUTs, empty bays, swapped DUTs, source-port filtering and occupation, invalid endpoint selection, the successful save, the add-cable permission gate, and moving an existing bay cable with stale-selection safeguards.

From a configured NetBox 4.7 checkout with PostgreSQL and Redis available, run:

```sh
PYTHONPATH=/path/to/this/repo /opt/netbox/venv/bin/python \
  /opt/netbox/netbox/manage.py test integration.test_views --noinput
```

The original dependency-free exercise remains available with `python3 connect_by_bay.py` and `python3 -m unittest test_connect_by_bay`.
