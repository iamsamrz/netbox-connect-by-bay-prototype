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


class CableForm(forms.Form):
    selection = forms.CharField(widget=forms.HiddenInput)
    source = forms.IntegerField(
        min_value=1,
        label="Source interface ID",
        help_text="Open the switch interface in NetBox and use the number in its URL.",
        widget=forms.NumberInput(attrs={"class": "form-control"}),
    )
    destination = InterfaceChoiceField(
        queryset=Interface.objects.none(),
        label="DUT port",
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    label = forms.CharField(max_length=100, widget=forms.TextInput(attrs={"class": "form-control"}))

    def __init__(self, *args, destinations, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["destination"].queryset = destinations
