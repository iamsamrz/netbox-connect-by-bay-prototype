from django.contrib import messages
from django.contrib.auth.decorators import login_required, permission_required
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods

from dcim.choices import CableEndChoices
from dcim.models import Cable, Device, DeviceBay, Interface

from .forms import MoveCableForm, available_interfaces
from .views import SelectionChanged, lock_bay, read_selection, selected_object


MOVE_TOKEN_SALT = "netbox-connect-by-bay.move"


def matching_cables(user, bay):
    return Cable.objects.restrict(user, "change").filter(
        label=bay.name, pk__in=Cable.objects.restrict(user, "view")
    ).order_by("pk")


def visible_endpoints(user, cable):
    endpoints = {}
    for end, terminations in (
        (CableEndChoices.SIDE_A, cable.a_terminations),
        (CableEndChoices.SIDE_B, cable.b_terminations),
    ):
        if len(terminations) != 1 or not isinstance(terminations[0], Interface):
            return {}
        endpoints[end] = terminations[0]

    visible_devices = Device.objects.restrict(user, "view")
    visible_ids = Interface.objects.restrict(user, "view").filter(
        pk__in=[port.pk for port in endpoints.values()], device__in=visible_devices
    ).values_list("pk", flat=True)
    if len(set(visible_ids)) != len(endpoints):
        return {}
    return endpoints


def move_selection(user, enclosure, bay, occupant_id, cable, endpoints):
    return [
        user.pk, enclosure.pk, bay.pk, occupant_id, cable.pk, cable.last_updated.isoformat(),
        endpoints[CableEndChoices.SIDE_A].pk, endpoints[CableEndChoices.SIDE_B].pk,
    ]


def move_cable(user, enclosure, bay, occupant_id, cable_id, selection, data):
    with transaction.atomic():
        lock_bay(user, enclosure, bay, occupant_id)
        cable = matching_cables(user, bay).select_for_update(of=("self",)).filter(pk=cable_id).first()
        endpoints = visible_endpoints(user, cable) if cable else {}
        if not endpoints or move_selection(user, enclosure, bay, occupant_id, cable, endpoints) != selection:
            raise SelectionChanged

        destination_id = data["destination"].pk
        # Reserve both existing endpoints and the proposed one in a stable order.
        locked = list(
            Interface.objects.filter(pk__in=[destination_id, *(port.pk for port in endpoints.values())])
            .order_by("pk").select_for_update(of=("self",)).values_list("pk", flat=True)
        )
        if len(locked) != 3:
            raise SelectionChanged
        destination = available_interfaces(user).filter(pk=destination_id, device_id=occupant_id).first()
        if destination is None:
            raise ValidationError("The replacement port is unavailable. Select another free port.")

        if data["outgoing"] == CableEndChoices.SIDE_A:
            cable.a_terminations = [destination]
        else:
            cable.b_terminations = [destination]
        cable.full_clean()
        cable.save()
        if not Cable.objects.restrict(user, "change").filter(pk=cable.pk).exists():
            raise PermissionDenied
        return cable


@login_required
@permission_required("dcim.change_cable", raise_exception=True)
@require_http_methods(["GET", "POST"])
def move(request, device_id):
    user = request.user
    devices = Device.objects.restrict(user, "view")
    enclosure = get_object_or_404(devices, pk=device_id)
    bays = DeviceBay.objects.restrict(user, "view").filter(device=enclosure, enabled=True).order_by("name")
    bay = selected_object(bays, request.GET.get("bay"))
    occupant = None
    if bay and bay.installed_device_id:
        occupant = devices.filter(pk=bay.installed_device_id).first()

    cables = matching_cables(user, bay) if bay else Cable.objects.none()
    cable = selected_object(cables, request.GET.get("cable"))
    endpoints = visible_endpoints(user, cable) if cable else {}
    selection = None
    if occupant and endpoints and all(port.device_id != occupant.pk for port in endpoints.values()):
        selection = move_selection(user, enclosure, bay, occupant.pk, cable, endpoints)

    form = None
    stale = False
    if request.method == "POST":
        if selection is None or read_selection(request, MOVE_TOKEN_SALT) != selection:
            stale = True
        else:
            destinations = available_interfaces(user).filter(device=occupant).order_by("name")
            form = MoveCableForm(request.POST, endpoints=endpoints, destinations=destinations)
            if form.is_valid():
                try:
                    cable = move_cable(user, enclosure, bay, occupant.pk, cable.pk, selection, form.cleaned_data)
                except SelectionChanged:
                    stale = True
                except ValidationError as error:
                    form.add_error(None, ValidationError(error.messages))
                except IntegrityError:
                    form.add_error(None, "An endpoint could not be reserved. Reload and check its availability.")
                else:
                    messages.success(request, "Cable moved to the replacement DUT.")
                    if Cable.objects.restrict(user, "view").filter(pk=cable.pk).exists():
                        return redirect(cable.get_absolute_url())
                    return redirect(enclosure.get_absolute_url())
    elif selection:
        form = MoveCableForm(
            endpoints=endpoints,
            destinations=available_interfaces(user).filter(device=occupant).order_by("name"),
            initial={"selection": signing.dumps(selection, salt=MOVE_TOKEN_SALT)},
        )

    return render(
        request,
        "netbox_connect_by_bay/move.html",
        {
            "enclosure": enclosure, "bays": bays, "bay": bay, "occupant": occupant,
            "cables": cables, "cable": cable, "form": form, "stale": stale,
        },
        status=409 if stale else 200,
    )
