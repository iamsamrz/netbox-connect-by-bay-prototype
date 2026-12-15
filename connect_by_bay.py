"""Prototype the bay-first selection and save checks with fictional NetBox data."""

from dataclasses import dataclass
from threading import Lock
from typing import Dict, Optional, Tuple


class ConnectionRejected(ValueError):
    """The selected bay or port can no longer be used."""


@dataclass(frozen=True)
class Device:
    id: int
    name: str
    free_ports: Tuple[str, ...]


@dataclass(frozen=True)
class Selection:
    bay: str
    device_id: Optional[int]
    ports: Tuple[str, ...]


@dataclass(frozen=True)
class Connection:
    cable_label: str
    device_id: int
    port: str


class Enclosure:
    def __init__(self, bays: Dict[str, Optional[Device]]):
        self._bays = dict(bays)
        self._lock = Lock()

    def install(self, bay: str, device: Optional[Device]) -> None:
        with self._lock:
            if bay not in self._bays:
                raise KeyError(bay)
            self._bays[bay] = device

    def select(self, bay: str) -> Selection:
        with self._lock:
            device = self._bays[bay]
            if device is None:
                return Selection(bay, None, ())
            return Selection(bay, device.id, device.free_ports)

    def save(self, selection: Selection, port: str) -> Connection:
        with self._lock:
            current = self._bays[selection.bay]
            if current is None or current.id != selection.device_id:
                raise ConnectionRejected("The bay occupant changed or is absent. Select the bay again.")
            if port not in selection.ports or port not in current.free_ports:
                raise ConnectionRejected("The selected port is unavailable.")

            remaining = tuple(name for name in current.free_ports if name != port)
            self._bays[selection.bay] = Device(current.id, current.name, remaining)
            return Connection(selection.bay, current.id, port)


def fictional_enclosure() -> Enclosure:
    return Enclosure({
        "Top": Device(101, "DUT A", ("eth0", "top-only")),
        "Middle": Device(202, "DUT B", ("eth0",)),
        "Bottom": None,
    })


if __name__ == "__main__":
    enclosure = fictional_enclosure()
    middle = enclosure.select("Middle")
    print("Middle:", middle)
    print("Bottom:", enclosure.select("Bottom"))
    enclosure.install("Middle", Device(303, "Replacement DUT", ("eth0",)))
    try:
        enclosure.save(middle, "eth0")
    except ConnectionRejected as error:
        print("Save blocked:", error)
    print("After selecting the bay again:", enclosure.save(enclosure.select("Middle"), "eth0"))
