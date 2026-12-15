from django.contrib import messages
from django.contrib.auth.decorators import login_required, permission_required
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods

from dcim.choices import CableEndChoices
from dcim.models import Cable, Device, DeviceBay, Interface

from .forms import MoveCableForm, available_interfaces
from .views import SelectionChanged, lock_bay, read_selection, selected_object


MOVE_TOKEN_SALT = "netbox-connect-by-bay.move"
PREVIEW_TOKEN_SALT = "netbox-connect-by-bay.move-preview"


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


def cable_matches_search(cable, ports, search):
    cable_id = search.removeprefix("#")
    if cable_id.isdecimal():
        return cable_id == str(cable.pk)
    endpoint_text = " ".join(f"{port.device} {port.name}" for port in ports.values()).casefold()
    return all(term in endpoint_text for term in search.casefold().split())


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


def preview_move(selection, endpoints, cleaned_data):
    outgoing = cleaned_data["outgoing"]
    destination = cleaned_data["destination"]
    return {
        "rows": [
            {"end": end, "before": port, "after": destination if end == outgoing else port,
             "changes": end == outgoing}
            for end, port in endpoints.items()
        ],
        "confirmation": signing.dumps(
            [selection, outgoing, destination.pk], salt=PREVIEW_TOKEN_SALT
        ),
    }


def move_submission(request, selection):
    if selection is None:
        return None
    if request.POST.get("action") == "preview":
        return request.POST if read_selection(request, MOVE_TOKEN_SALT) == selection else None
    if request.POST.get("action") == "save":
        confirmation = read_selection(request, PREVIEW_TOKEN_SALT, field="confirmation")
        if confirmation and confirmation[0] == selection:
            _, outgoing, destination = confirmation
            return {"selection": signing.dumps(selection, salt=MOVE_TOKEN_SALT),
                    "outgoing": outgoing, "destination": destination}
    return None


@login_required
@permission_required("dcim.change_cable", raise_exception=True)
@require_http_methods(["GET", "POST"])
def move(request, device_id):
    user = request.user
    devices = Device.objects.restrict(user, "view")
    enclosure = get_object_or_404(devices, pk=device_id)
    bays = DeviceBay.objects.restrict(user, "view").filter(device=enclosure, enabled=True).order_by("name")
    bay = selected_object(bays, request.GET.get("bay"))
    search = request.GET.get("q", "").strip()[:160]
    occupant = None
    if bay and bay.installed_device_id:
        occupant = devices.filter(pk=bay.installed_device_id).first()

    cables = matching_cables(user, bay) if bay else Cable.objects.none()
    try:
        cable = selected_object(cables, request.GET.get("cable"))
    except Http404:
        if request.method != "POST":
            raise
        cable = None
    endpoints = visible_endpoints(user, cable) if cable else {}
    selection = None
    if occupant and endpoints and all(port.device_id != occupant.pk for port in endpoints.values()):
        selection = move_selection(user, enclosure, bay, occupant.pk, cable, endpoints)

    form = None
    preview = None
    stale = False
    if request.method == "POST":
        submission = move_submission(request, selection)
        if submission is None:
            stale = True
        else:
            destinations = available_interfaces(user).filter(device=occupant).order_by("name")
            form = MoveCableForm(submission, endpoints=endpoints, destinations=destinations)
            valid = form.is_valid()
            if valid and request.POST.get("action") == "preview":
                preview = preview_move(selection, endpoints, form.cleaned_data)
            elif valid:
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

    cable_options = []
    if occupant:
        for option in cables:
            ports = endpoints if cable and option.pk == cable.pk else visible_endpoints(user, option)
            if (
                ports and all(port.device_id != occupant.pk for port in ports.values())
                and cable_matches_search(option, ports, search)
            ):
                cable_options.append((option, tuple(ports.values())))

    return render(
        request,
        "netbox_connect_by_bay/move.html",
        {
            "enclosure": enclosure, "bays": bays, "bay": bay, "occupant": occupant,
            "cable_options": cable_options, "cable": cable, "search": search,
            "form": form, "preview": preview, "stale": stale,
        },
        status=409 if stale else 200,
    )
