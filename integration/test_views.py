from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from dcim.choices import InterfaceTypeChoices, SubdeviceRoleChoices
from dcim.models import Cable, Device, DeviceBay, DeviceRole, DeviceType, Interface, Manufacturer, Site
from users.models import ObjectPermission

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
        cls.switch = add_device("Switch", enclosure_type)
        cls.other_switch = add_device("Other switch", enclosure_type)
        DeviceBay.objects.create(device=cls.enclosure, name="Top", installed_device=cls.top_dut)
        cls.middle = DeviceBay.objects.create(device=cls.enclosure, name="Middle", installed_device=cls.middle_dut)
        cls.bottom = DeviceBay.objects.create(device=cls.enclosure, name="Bottom")
        cls.top_port = add_port(cls.top_dut, "eth0")
        cls.middle_port = add_port(cls.middle_dut, "eth0")
        cls.replacement_port = add_port(cls.replacement, "eth0")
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
