from netbox.plugins import PluginTemplateExtension


class DeviceActions(PluginTemplateExtension):
    models = ["dcim.device"]

    def buttons(self):
        request = self.context["request"]
        device = self.context["object"]
        can_connect = request.user.has_perm("dcim.add_cable")
        can_move = request.user.has_perm("dcim.change_cable")
        if (can_connect or can_move) and device.devicebays.restrict(request.user, "view").exists():
            return self.render(
                "netbox_connect_by_bay/button.html", {"can_connect": can_connect, "can_move": can_move}
            )
        return ""


template_extensions = [DeviceActions]
