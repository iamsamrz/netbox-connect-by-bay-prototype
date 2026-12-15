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


def save_cable(user, enclosure, bay, occupant_id, data):
    with transaction.atomic():
        current = (
            DeviceBay.objects.restrict(user, "view")
            .select_for_update(of=("self",))
            .filter(pk=bay.pk, device=enclosure, enabled=True)
            .first()
        )
        if current is None or current.installed_device_id != occupant_id:
            raise SelectionChanged

        destination_id = data["destination"].pk
        source_id = data["source"]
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
        if source is None or destination is None or destination.device_id != occupant_id:
            raise ValidationError("An endpoint is unavailable. Check the source ID and choose a free DUT port.")
        cable = Cable(a_terminations=[source], b_terminations=[destination], label=data["label"])
        cable.full_clean()
        cable.save()
        if not Cable.objects.restrict(user, "add").filter(pk=cable.pk).exists():
            raise PermissionDenied
        return cable


@login_required
@permission_required("dcim.add_cable", raise_exception=True)
@require_http_methods(["GET", "POST"])
def connect(request, device_id):
    user = request.user
    enclosure = get_object_or_404(Device.objects.restrict(user, "view"), pk=device_id)
    bays = DeviceBay.objects.restrict(user, "view").filter(device=enclosure, enabled=True).order_by("name")
    selected_bay = request.GET.get("bay")
    bay = None
    if selected_bay:
        if not selected_bay.isascii() or not selected_bay.isdecimal() or len(selected_bay) > 18:
            selected_bay = "0"
        bay = get_object_or_404(bays, pk=selected_bay)

    occupant = None
    if bay and bay.installed_device_id:
        occupant = Device.objects.restrict(user, "view").filter(pk=bay.installed_device_id).first()
    destinations = available_interfaces(user).filter(device=occupant).order_by("name")
    form = None
    stale = False
    if request.method == "POST":
        try:
            selection = signing.loads(request.POST.get("selection", ""), salt=TOKEN_SALT, max_age=3600)
        except signing.BadSignature:
            selection = None
        if not (
            occupant and selection == [user.pk, enclosure.pk, bay.pk, occupant.pk]
        ):
            stale = True
        else:
            form = CableForm(request.POST, destinations=destinations)
            if form.is_valid():
                try:
                    cable = save_cable(user, enclosure, bay, occupant.pk, form.cleaned_data)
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

    if request.method == "GET" and occupant:
        form = CableForm(
            destinations=destinations,
            initial={
                "selection": signing.dumps([user.pk, enclosure.pk, bay.pk, occupant.pk], salt=TOKEN_SALT),
                "label": bay.name,
            },
        )

    return render(
        request,
        "netbox_connect_by_bay/connect.html",
        {"enclosure": enclosure, "bays": bays, "bay": bay, "occupant": occupant, "form": form, "stale": stale},
        status=409 if stale else 200,
    )
