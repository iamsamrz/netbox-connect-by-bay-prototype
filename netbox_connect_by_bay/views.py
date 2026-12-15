from django.contrib import messages
from django.contrib.auth.decorators import login_required, permission_required
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods

from dcim.models import Cable, Device, DeviceBay

from .forms import CableForm, available_interfaces


TOKEN_SALT = "netbox-connect-by-bay.occupant"


class SelectionChanged(Exception):
    pass


def lock_bay(user, enclosure, bay, occupant_id):
    current = (
        DeviceBay.objects.restrict(user, "view")
        .select_for_update(of=("self",))
        .filter(pk=bay.pk, device=enclosure, enabled=True)
        .first()
    )
    if current is None or current.installed_device_id != occupant_id:
        raise SelectionChanged


def save_cable(user, enclosure, bay, occupant_id, source_device, data):
    with transaction.atomic():
        lock_bay(user, enclosure, bay, occupant_id)

        destination_id = data["destination"].pk
        source_id = data["source"].pk
        if source_id == destination_id:
            raise ValidationError("The two endpoints must be different interfaces.")
        interfaces = {
            port.pk: port
            for port in available_interfaces(user)
            .filter(pk__in=(source_id, destination_id))
            .order_by("pk")
            .select_for_update(of=("self",))
        }
        source = interfaces.get(source_id)
        destination = interfaces.get(destination_id)
        if source is None or source.device_id != source_device.pk:
            raise ValidationError("The source port is unavailable. Select another free port on the source device.")
        if destination is None or destination.device_id != occupant_id:
            raise ValidationError("The DUT port is unavailable. Select another free port on the installed DUT.")
        cable = Cable(a_terminations=[source], b_terminations=[destination], label=data["label"])
        cable.full_clean()
        cable.save()
        if not Cable.objects.restrict(user, "add").filter(pk=cable.pk).exists():
            raise PermissionDenied
        return cable


def read_selection(request, salt, field="selection"):
    try:
        return signing.loads(request.POST.get(field, ""), salt=salt, max_age=3600)
    except signing.BadSignature:
        return None


def selected_object(queryset, value):
    if not value:
        return None
    if not value.isascii() or not value.isdecimal() or len(value) > 18:
        value = "0"
    return get_object_or_404(queryset, pk=value)


@login_required
@permission_required("dcim.add_cable", raise_exception=True)
@require_http_methods(["GET", "POST"])
def connect(request, device_id):
    user = request.user
    devices = Device.objects.restrict(user, "view")
    enclosure = get_object_or_404(devices, pk=device_id)
    bays = DeviceBay.objects.restrict(user, "view").filter(device=enclosure, enabled=True).order_by("name")
    bay = selected_object(bays, request.GET.get("bay"))
    source_device = selected_object(devices, request.GET.get("source_device"))

    occupant = None
    if bay and bay.installed_device_id:
        occupant = devices.filter(pk=bay.installed_device_id).first()
    available = available_interfaces(user).order_by("name")
    sources = available.filter(device=source_device)
    destinations = available.filter(device=occupant)
    selection_data = (
        [user.pk, enclosure.pk, bay.pk, occupant.pk, source_device.pk]
        if occupant and source_device else None
    )
    form = None
    stale = False
    if request.method == "POST":
        selection = read_selection(request, TOKEN_SALT)
        if selection_data is None or selection != selection_data:
            stale = True
        else:
            form = CableForm(request.POST, sources=sources, destinations=destinations)
            if form.is_valid():
                try:
                    cable = save_cable(user, enclosure, bay, occupant.pk, source_device, form.cleaned_data)
                except SelectionChanged:
                    stale = True
                except ValidationError as error:
                    form.add_error(None, ValidationError(error.messages))
                except IntegrityError:
                    form.add_error(None, "An endpoint could not be reserved. Reload and check its availability.")
                else:
                    messages.success(request, "Cable created.")
                    if Cable.objects.restrict(user, "view").filter(pk=cable.pk).exists():
                        return redirect(cable.get_absolute_url())
                    return redirect(enclosure.get_absolute_url())

    if request.method == "GET" and selection_data:
        form = CableForm(
            sources=sources,
            destinations=destinations,
            initial={
                "selection": signing.dumps(selection_data, salt=TOKEN_SALT),
                "label": bay.name,
            },
        )

    return render(
        request,
        "netbox_connect_by_bay/connect.html",
        {
            "enclosure": enclosure, "bays": bays, "bay": bay, "occupant": occupant,
            "source_devices": devices.select_related("site").order_by("name", "pk"),
            "source_device": source_device,
            "form": form, "stale": stale,
        },
        status=409 if stale else 200,
    )
