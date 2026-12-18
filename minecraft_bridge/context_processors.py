from . import conf


def minecraft(request):
    """Lets journal and teacher templates show Minecraft links only while the bridge is switched on."""
    return {"minecraft_enabled": conf.enabled()}
