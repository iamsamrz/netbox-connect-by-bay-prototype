from django import forms

from dcim.constants import NONCONNECTABLE_IFACE_TYPES
from dcim.models import Device, Interface


def available_interfaces(user):
    return (
        Interface.objects.restrict(user, "view")
        .filter(
            device__in=Device.objects.restrict(user, "view"),
            cable__isnull=True,
            mark_connected=False,
            wireless_link__isnull=True,
            channel_id__isnull=True,
        )
        .exclude(type__in=NONCONNECTABLE_IFACE_TYPES)
    )


class InterfaceChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, interface):
        return interface.name


class DestinationForm(forms.Form):
    selection = forms.CharField(widget=forms.HiddenInput)
    destination = InterfaceChoiceField(
        queryset=Interface.objects.none(),
        label="DUT port",
        widget=forms.Select(attrs={"class": "form-select"}),
    )

    def __init__(self, *args, destinations, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["destination"].queryset = destinations


class CableForm(DestinationForm):
    source = InterfaceChoiceField(
        queryset=Interface.objects.none(),
        label="Source port",
        error_messages={"invalid_choice": "Select an available port on the selected source device."},
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    label = forms.CharField(max_length=100, widget=forms.TextInput(attrs={"class": "form-control"}))
    field_order = ("source", "destination", "label")

    def __init__(self, *args, sources, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["source"].queryset = sources


class MoveCableForm(DestinationForm):
    outgoing = forms.ChoiceField(
        label="Outgoing DUT endpoint to move",
        help_text="The other end stays connected to its existing port.",
        widget=forms.RadioSelect,
    )
    field_order = ("outgoing", "destination")

    def __init__(self, *args, endpoints, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["outgoing"].choices = [
            (end, f"End {end}: {port.device} / {port.name}") for end, port in endpoints.items()
        ]
        self.fields["destination"].error_messages["invalid_choice"] = (
            "Select an available port on the replacement DUT."
        )
