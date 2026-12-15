from netbox.plugins import PluginTemplateExtension


class DeviceActions(PluginTemplateExtension):
    models = ["dcim.device"]

    def buttons(self):
        request = self.context["request"]
        device = self.context["object"]
        if request.user.has_perm("dcim.add_cable") and device.devicebays.restrict(
            request.user, "view"
        ).exists():
            return self.render("netbox_connect_by_bay/button.html")
        return ""


template_extensions = [DeviceActions]
