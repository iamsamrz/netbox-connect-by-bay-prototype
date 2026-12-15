from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from dcim.choices import InterfaceTypeChoices, SubdeviceRoleChoices
from dcim.models import Cable, Device, DeviceBay, DeviceRole, DeviceType, Interface, Manufacturer, Site
from users.models import ObjectPermission

from netbox_connect_by_bay.moves import move_cable, move_selection, visible_endpoints
from netbox_connect_by_bay.views import SelectionChanged, save_cable


class ConnectByBayTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_superuser("operator", password=None)
        manufacturer = Manufacturer.objects.create(name="Fictional", slug="fictional")
        enclosure_type = DeviceType.objects.create(
            manufacturer=manufacturer, model="DIN enclosure", slug="din-enclosure",
            subdevice_role=SubdeviceRoleChoices.ROLE_PARENT,
        )
        dut_type = DeviceType.objects.create(
            manufacturer=manufacturer, model="DUT", slug="dut",
            subdevice_role=SubdeviceRoleChoices.ROLE_CHILD,
        )
        role = DeviceRole.objects.create(name="Lab", slug="lab")
        site = Site.objects.create(name="Test lab", slug="test-lab")

        def add_device(name, device_type):
            return Device.objects.create(name=name, device_type=device_type, role=role, site=site)

        def add_port(device, name):
            return Interface.objects.create(device=device, name=name, type=InterfaceTypeChoices.TYPE_1GE_FIXED)

        cls.enclosure = add_device("Enclosure", enclosure_type)
        cls.top_dut = add_device("Top DUT", dut_type)
        cls.middle_dut = add_device("Middle DUT", dut_type)
        cls.replacement = add_device("Replacement DUT", dut_type)
        cls.next_replacement = add_device("Second replacement DUT", dut_type)
        cls.switch = add_device("Switch", enclosure_type)
        cls.other_switch = add_device("Other switch", enclosure_type)
        DeviceBay.objects.create(device=cls.enclosure, name="Top", installed_device=cls.top_dut)
        cls.middle = DeviceBay.objects.create(device=cls.enclosure, name="Middle", installed_device=cls.middle_dut)
        cls.bottom = DeviceBay.objects.create(device=cls.enclosure, name="Bottom")
        cls.top_port = add_port(cls.top_dut, "eth0")
        cls.middle_port = add_port(cls.middle_dut, "eth0")
        cls.replacement_port = add_port(cls.replacement, "eth0")
        cls.next_replacement_port = add_port(cls.next_replacement, "eth0")
        cls.source = add_port(cls.switch, "switch-port")
        cls.other_source = add_port(cls.other_switch, "switch-port")
        Interface.objects.create(
            device=cls.switch, name="switch-loopback", type=InterfaceTypeChoices.TYPE_VIRTUAL,
        )
        Interface.objects.create(
            device=cls.switch, name="switch-reserved",
            type=InterfaceTypeChoices.TYPE_1GE_FIXED, mark_connected=True,
        )
        Interface.objects.create(
            device=cls.middle_dut, name="loopback", type=InterfaceTypeChoices.TYPE_VIRTUAL,
        )

    def setUp(self):
        self.client.force_login(self.user)
        self.url = reverse("plugins:netbox_connect_by_bay:connect", args=[self.enclosure.pk])

    def open_middle(self):
        return self.client.get(self.url, {"bay": self.middle.pk, "source_device": self.switch.pk})

    def post_cable(self, selection, destination=None, source=None):
        url = f"{self.url}?bay={self.middle.pk}&source_device={self.switch.pk}"
        return self.client.post(url, {
            "selection": selection,
            "source": self.source.pk if source is None else source,
            "destination": destination or self.middle_port.pk,
            "label": "Middle",
        })

    def test_device_page_links_to_the_plugin(self):
        response = self.client.get(self.enclosure.get_absolute_url())
        self.assertContains(response, self.url)
        self.assertContains(response, "Connect by bay")
        self.assertContains(response, reverse("plugins:netbox_connect_by_bay:move", args=[self.enclosure.pk]))

    def test_middle_offers_only_its_duts_eligible_interfaces(self):
        response = self.open_middle()
        self.assertContains(response, "Middle DUT")
        form = response.context["form"]
        self.assertEqual(list(form.fields["destination"].queryset), [self.middle_port])
        self.assertContains(response, f'<option value="{self.middle_port.pk}">eth0</option>', html=True)

    def test_empty_bay_has_no_port_picker(self):
        response = self.client.get(self.url, {"bay": self.bottom.pk})
        self.assertContains(response, "No DUT ports are available")
        self.assertNotContains(response, 'name="destination"')
        self.assertIsNone(response.context["form"])

    def test_swapping_dut_blocks_stale_submission_even_with_same_port_name(self):
        token = self.open_middle().context["form"].initial["selection"]
        self.middle.installed_device = self.replacement
        self.middle.save()

        response = self.post_cable(token)
        self.assertContains(response, "Select the bay again", status_code=409)
        self.assertFalse(Cable.objects.exists())

        token = self.open_middle().context["form"].initial["selection"]
        response = self.post_cable(token, self.replacement_port.pk)
        self.assertEqual(response.status_code, 302)
        cable = Cable.objects.get()
        self.assertEqual(cable.b_terminations, [self.replacement_port])
        self.assertEqual(cable.label, "Middle")

    def test_other_bays_port_is_rejected(self):
        token = self.open_middle().context["form"].initial["selection"]
        response = self.post_cable(token, self.top_port.pk)
        self.assertEqual(response.status_code, 200)
        self.assertIn("destination", response.context["form"].errors)
        self.assertFalse(Cable.objects.exists())

    def test_save_creates_a_real_cable_with_both_endpoints(self):
        token = self.open_middle().context["form"].initial["selection"]
        response = self.post_cable(token)
        self.assertEqual(response.status_code, 302)
        cable = Cable.objects.get()
        self.assertEqual(cable.a_terminations, [self.source])
        self.assertEqual(cable.b_terminations, [self.middle_port])
        self.assertEqual(cable.label, "Middle")

    def test_user_without_cable_permission_cannot_open_form(self):
        viewer = get_user_model().objects.create_user("viewer", password=None)
        self.client.force_login(viewer)
        self.assertEqual(self.open_middle().status_code, 403)

    def test_swap_after_form_validation_is_rejected_inside_save_transaction(self):
        selected = self.open_middle().context["form"]
        original_occupant = self.middle.installed_device_id
        self.middle.installed_device = self.replacement
        self.middle.save()

        self.assertIn(self.middle_port, list(selected.fields["destination"].queryset))
        with self.assertRaises(SelectionChanged):
            save_cable(self.user, self.enclosure, self.middle, original_occupant, self.switch, {
                "source": self.source,
                "destination": self.middle_port,
                "label": "Middle",
            })
        self.assertFalse(Cable.objects.exists())

    def test_object_level_add_constraint_rolls_back_cable(self):
        operator = get_user_model().objects.create_user("limited-operator", password=None)
        read = ObjectPermission.objects.create(name="View lab equipment", actions=["view"])
        read.object_types.set(ContentType.objects.get_for_models(Device, DeviceBay, Interface).values())
        operator.object_permissions.add(read)
        add = ObjectPermission.objects.create(
            name="Add only approved cable labels",
            actions=["add"],
            constraints={"label": "Approved"},
        )
        add.object_types.add(ContentType.objects.get_for_model(Cable))
        operator.object_permissions.add(add)

        self.client.force_login(operator)
        token = self.open_middle().context["form"].initial["selection"]
        self.assertEqual(self.post_cable(token).status_code, 403)
        self.assertFalse(Cable.objects.exists())

    def occupy_source_port(self):
        cable = Cable(a_terminations=[self.source], b_terminations=[self.other_source], label="Existing")
        cable.full_clean()
        cable.save()
        return cable

    def test_source_picker_lists_only_selected_devices_eligible_ports(self):
        response = self.open_middle()
        form = response.context["form"]
        self.assertEqual(list(form.fields["source"].queryset), [self.source])
        self.assertContains(response, f'<option value="{self.source.pk}">switch-port</option>', html=True)
        self.assertNotContains(response, f'<option value="{self.other_source.pk}">switch-port</option>', html=True)
        self.assertNotContains(response, "switch-loopback")
        self.assertNotContains(response, "switch-reserved")

        response = self.client.get(self.url, {"bay": self.middle.pk, "source_device": self.other_switch.pk})
        self.assertEqual(list(response.context["form"].fields["source"].queryset), [self.other_source])

    def test_source_port_from_another_device_is_rejected(self):
        token = self.open_middle().context["form"].initial["selection"]
        response = self.post_cable(token, source=self.other_source.pk)
        self.assertContains(response, "Select an available port on the selected source device.")
        self.assertFalse(Cable.objects.exists())

    def test_source_port_occupied_after_picker_load_blocks_save(self):
        token = self.open_middle().context["form"].initial["selection"]
        existing = self.occupy_source_port()
        response = self.post_cable(token)
        self.assertContains(response, "Select an available port on the selected source device.")
        self.assertFalse(response.context["form"].fields["source"].queryset.exists())
        self.assertEqual(Cable.objects.get().pk, existing.pk)

    def test_source_port_occupied_after_form_validation_blocks_transaction(self):
        existing = self.occupy_source_port()
        with self.assertRaisesMessage(ValidationError, "The source port is unavailable."):
            save_cable(self.user, self.enclosure, self.middle, self.middle_dut.pk, self.switch, {
                "source": self.source,
                "destination": self.middle_port,
                "label": "Middle",
            })
        self.assertEqual(Cable.objects.get().pk, existing.pk)

    def cable_for_swapped_middle(self, reversed_ends=False):
        end_a, end_b = (self.middle_port, self.source) if reversed_ends else (self.source, self.middle_port)
        cable = Cable(a_terminations=[end_a], b_terminations=[end_b], label="Middle")
        cable.full_clean()
        cable.save()
        self.middle.installed_device = self.replacement
        self.middle.save()
        return cable

    def move_url(self, cable):
        url = reverse("plugins:netbox_connect_by_bay:move", args=[self.enclosure.pk])
        return f"{url}?bay={self.middle.pk}&cable={cable.pk}"

    def get_move_token(self, cable):
        response = self.client.get(self.move_url(cable))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Middle DUT / eth0")
        self.assertContains(response, "Switch / switch-port")
        form = response.context["form"]
        self.assertEqual(list(form.fields["destination"].queryset), [self.replacement_port])
        return form.initial["selection"]

    def open_move_preview(self, cable, outgoing="B"):
        response = self.client.post(self.move_url(cable), {
            "action": "preview",
            "selection": self.get_move_token(cable),
            "outgoing": outgoing,
            "destination": self.replacement_port.pk,
        })
        self.assertContains(response, "Move preview")
        return response

    def confirm_move(self, cable, confirmation, **extra):
        return self.client.post(self.move_url(cable), {
            "action": "save", "confirmation": confirmation, **extra,
        })

    def assert_middle_cable_unchanged(self, cable):
        current = Cable.objects.get(pk=cable.pk)
        self.assertEqual(current.label, "Middle")
        self.assertEqual(current.a_terminations, [self.source])
        self.assertEqual(current.b_terminations, [self.middle_port])

    def test_move_middle_keeps_cable_id_label_and_switch_port(self):
        cable = self.cable_for_swapped_middle()
        fixed_end_id = cable.terminations.get(cable_end="A").pk
        preview = self.open_move_preview(cable).context["preview"]
        response = self.confirm_move(cable, preview["confirmation"])
        self.assertRedirects(response, cable.get_absolute_url(), fetch_redirect_response=False)
        current = Cable.objects.get()
        self.assertEqual(current.pk, cable.pk)
        self.assertEqual(current.label, "Middle")
        self.assertEqual(current.a_terminations, [self.source])
        self.assertEqual(current.terminations.get(cable_end="A").pk, fixed_end_id)
        self.assertEqual(current.b_terminations, [self.replacement_port])
        self.middle_port.refresh_from_db()
        self.assertIsNone(self.middle_port.cable_id)
        self.replacement_port.refresh_from_db()
        self.assertEqual(self.replacement_port.cable_id, cable.pk)

    def test_move_can_replace_end_a_and_preserve_switch_on_end_b(self):
        cable = self.cable_for_swapped_middle(reversed_ends=True)
        preview = self.open_move_preview(cable, outgoing="A").context["preview"]
        response = self.confirm_move(cable, preview["confirmation"])
        self.assertEqual(response.status_code, 302)
        current = Cable.objects.get(pk=cable.pk)
        self.assertEqual(current.a_terminations, [self.replacement_port])
        self.assertEqual(current.b_terminations, [self.source])
        self.assertEqual(current.label, "Middle")

    def occupy_replacement_port(self):
        existing = Cable(a_terminations=[self.other_source], b_terminations=[self.replacement_port], label="Other")
        existing.full_clean()
        existing.save()
        return existing

    def test_move_rejects_replacement_port_occupied_after_opening_form(self):
        cable = self.cable_for_swapped_middle()
        preview = self.open_move_preview(cable).context["preview"]
        existing = self.occupy_replacement_port()
        response = self.confirm_move(cable, preview["confirmation"])
        self.assertContains(response, "Select an available port on the replacement DUT.")
        self.assert_middle_cable_unchanged(cable)
        self.replacement_port.refresh_from_db()
        self.assertEqual(self.replacement_port.cable_id, existing.pk)

    def test_move_rejects_occupied_replacement_inside_save_transaction(self):
        cable = self.cable_for_swapped_middle()
        endpoints = visible_endpoints(self.user, cable)
        selection = move_selection(self.user, self.enclosure, self.middle, self.replacement.pk, cable, endpoints)
        self.occupy_replacement_port()
        with self.assertRaisesMessage(ValidationError, "The replacement port is unavailable."):
            move_cable(self.user, self.enclosure, self.middle, self.replacement.pk, cable.pk, selection, {
                "outgoing": "B", "destination": self.replacement_port,
            })
        self.assert_middle_cable_unchanged(cable)

    def test_move_rejects_a_second_dut_swap_after_opening_form(self):
        cable = self.cable_for_swapped_middle()
        preview = self.open_move_preview(cable).context["preview"]
        self.middle.installed_device = self.next_replacement
        self.middle.save()
        response = self.confirm_move(cable, preview["confirmation"])
        self.assertContains(response, "Select the bay and cable again", status_code=409)
        self.assert_middle_cable_unchanged(cable)
        self.next_replacement_port.refresh_from_db()
        self.assertIsNone(self.next_replacement_port.cable_id)

    def test_move_rejects_dut_swap_inside_save_transaction(self):
        cable = self.cable_for_swapped_middle()
        endpoints = visible_endpoints(self.user, cable)
        selection = move_selection(self.user, self.enclosure, self.middle, self.replacement.pk, cable, endpoints)
        self.middle.installed_device = self.next_replacement
        self.middle.save()
        with self.assertRaises(SelectionChanged):
            move_cable(self.user, self.enclosure, self.middle, self.replacement.pk, cable.pk, selection, {
                "outgoing": "B", "destination": self.replacement_port,
            })
        self.assert_middle_cable_unchanged(cable)

    def test_move_requires_permission_to_change_cables(self):
        cable = self.cable_for_swapped_middle()
        viewer = get_user_model().objects.create_user("move-viewer", password=None)
        self.client.force_login(viewer)
        self.assertEqual(self.client.get(self.move_url(cable)).status_code, 403)
        self.assert_middle_cable_unchanged(cable)

    def test_preview_distinguishes_same_label_cables_and_moves_only_the_selected_one(self):
        first = self.cable_for_swapped_middle()
        second = Cable(a_terminations=[self.other_source], b_terminations=[self.top_port], label="Middle")
        second.full_clean()
        second.save()

        url = reverse("plugins:netbox_connect_by_bay:move", args=[self.enclosure.pk])
        picker = self.client.get(url, {"bay": self.middle.pk})
        self.assertContains(picker, f"#{first.pk} · Middle · Switch / switch-port ↔ Middle DUT / eth0")
        self.assertContains(picker, f"#{second.pk} · Middle · Other switch / switch-port ↔ Top DUT / eth0")
        response = self.open_move_preview(first)
        self.assertContains(response, f"#{first.pk} · Middle")
        preview = response.context["preview"]
        self.assertEqual(
            [(row["before"], row["after"], row["changes"]) for row in preview["rows"]],
            [(self.source, self.source, False), (self.middle_port, self.replacement_port, True)],
        )
        self.assert_middle_cable_unchanged(first)
        wrong_cable = self.confirm_move(second, preview["confirmation"])
        self.assertContains(wrong_cable, "Select the bay and cable again", status_code=409)

        confirmed = self.confirm_move(first, preview["confirmation"], outgoing="A", destination=self.top_port.pk)
        self.assertEqual(confirmed.status_code, 302)
        self.assertEqual(Cable.objects.get(pk=first.pk).b_terminations, [self.replacement_port])
        unchanged = Cable.objects.get(pk=second.pk)
        self.assertEqual(unchanged.a_terminations, [self.other_source])
        self.assertEqual(unchanged.b_terminations, [self.top_port])

    def test_confirm_blocks_when_selected_cable_changes_after_preview(self):
        cable = self.cable_for_swapped_middle()
        preview = self.open_move_preview(cable).context["preview"]
        cable.description = "Edited while the preview was open"
        cable.save()

        response = self.confirm_move(cable, preview["confirmation"])
        self.assertContains(response, "Select the bay and cable again", status_code=409)
        self.assert_middle_cable_unchanged(cable)
        self.assertEqual(Cable.objects.get(pk=cable.pk).description, cable.description)
        self.replacement_port.refresh_from_db()
        self.assertIsNone(self.replacement_port.cable_id)

    def test_confirm_blocks_when_selected_cable_is_relabeled_after_preview(self):
        cable = self.cable_for_swapped_middle()
        preview = self.open_move_preview(cable).context["preview"]
        cable.label = "Updated label"
        cable.save()

        response = self.confirm_move(cable, preview["confirmation"])
        self.assertContains(response, "Select the bay and cable again", status_code=409)
        current = Cable.objects.get(pk=cable.pk)
        self.assertEqual(current.label, "Updated label")
        self.assertEqual(current.b_terminations, [self.middle_port])

    def test_move_rechecks_changed_cable_endpoint_inside_save_transaction(self):
        cable = self.cable_for_swapped_middle()
        endpoints = visible_endpoints(self.user, cable)
        selection = move_selection(self.user, self.enclosure, self.middle, self.replacement.pk, cable, endpoints)
        cable.a_terminations = [self.other_source]
        cable.full_clean()
        cable.save()

        with self.assertRaises(SelectionChanged):
            move_cable(self.user, self.enclosure, self.middle, self.replacement.pk, cable.pk, selection, {
                "outgoing": "B", "destination": self.replacement_port,
            })
        current = Cable.objects.get(pk=cable.pk)
        self.assertEqual(current.a_terminations, [self.other_source])
        self.assertEqual(current.b_terminations, [self.middle_port])

    def test_switch_port_search_finds_only_the_correct_middle_cable_and_moves_it(self):
        self.source.name = "xe-0/0/12"
        self.source.save()
        self.other_source.name = "xe-0/0/13"
        self.other_source.save()
        first = self.cable_for_swapped_middle()
        second = Cable(a_terminations=[self.other_source], b_terminations=[self.top_port], label="Middle")
        second.full_clean()
        second.save()
        second_updated = second.last_updated

        url = reverse("plugins:netbox_connect_by_bay:move", args=[self.enclosure.pk])
        bay = {"bay": self.middle.pk}
        for query, expected in (
            ("  XE-0/0/12  ", [first.pk]),
            ("Other switch XE-0/0/13", [second.pk]),
            (f"#{first.pk}", [first.pk]),
            ("eth0", [first.pk, second.pk]),
            ("xe-0/0/99", []),
        ):
            with self.subTest(query=query):
                picker = self.client.get(url, {**bay, "q": query})
                self.assertEqual([option.pk for option, _ in picker.context["cable_options"]], expected)
        self.assertContains(picker, "No eligible cables match")

        review = self.client.get(url, {**bay, "cable": first.pk, "q": "xe-0/0/12"})
        self.assertContains(review, f"#{first.pk} · Middle · Switch / xe-0/0/12")
        self.assertNotContains(review, "Other switch / xe-0/0/13")
        self.assertContains(review, 'name="q" value="xe-0/0/12"')
        url = f"{self.move_url(first)}&q=xe-0/0/12"
        preview = self.client.post(url, {
            "action": "preview", "selection": review.context["form"].initial["selection"],
            "outgoing": "B", "destination": self.replacement_port.pk,
        })
        self.assertContains(preview, "/ xe-0/0/12")
        response = self.client.post(url, {
            "action": "save", "confirmation": preview.context["preview"]["confirmation"],
        })
        self.assertEqual(response.status_code, 302)
        moved = Cable.objects.get(pk=first.pk)
        self.assertEqual(moved.a_terminations, [self.source])
        self.assertEqual(moved.b_terminations, [self.replacement_port])
        second.refresh_from_db()
        self.assertEqual(second.last_updated, second_updated)
        self.assertEqual(second.label, "Middle")
        self.assertEqual(second.a_terminations, [self.other_source])
        self.assertEqual(second.b_terminations, [self.top_port])
