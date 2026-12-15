import unittest

from connect_by_bay import ConnectionRejected, Device, fictional_enclosure


class ConnectByBayTests(unittest.TestCase):
    def setUp(self):
        self.enclosure = fictional_enclosure()

    def test_middle_offers_only_the_installed_duts_ports(self):
        selection = self.enclosure.select("Middle")
        self.assertEqual(selection.device_id, 202)
        self.assertEqual(selection.ports, ("eth0",))
        with self.assertRaisesRegex(ConnectionRejected, "port is unavailable"):
            self.enclosure.save(selection, "top-only")
        connection = self.enclosure.save(selection, "eth0")
        self.assertEqual((connection.cable_label, connection.device_id, connection.port),
                         ("Middle", 202, "eth0"))

    def test_empty_bay_offers_no_ports_and_cannot_save(self):
        selection = self.enclosure.select("Bottom")
        self.assertIsNone(selection.device_id)
        self.assertEqual(selection.ports, ())
        with self.assertRaisesRegex(ConnectionRejected, "occupant changed or is absent"):
            self.enclosure.save(selection, "eth0")

    def test_swap_blocks_stale_save_even_with_same_named_port(self):
        selection = self.enclosure.select("Middle")
        self.enclosure.install("Middle", Device(303, "Replacement DUT", ("eth0",)))
        with self.assertRaisesRegex(ConnectionRejected, "occupant changed or is absent"):
            self.enclosure.save(selection, "eth0")
        fresh = self.enclosure.select("Middle")
        self.assertEqual(fresh.ports, ("eth0",))
        self.assertEqual(self.enclosure.save(fresh, "eth0").device_id, 303)

    def test_a_port_taken_after_selection_cannot_be_saved_again(self):
        selection = self.enclosure.select("Middle")
        self.enclosure.save(selection, "eth0")
        with self.assertRaisesRegex(ConnectionRejected, "port is unavailable"):
            self.enclosure.save(selection, "eth0")


if __name__ == "__main__":
    unittest.main()
