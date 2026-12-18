"""Minecraft pages and the Paper API. Every route answers 404 until MINECRAFT_ENABLED is true."""

from functools import wraps

from django.http import Http404
from django.urls import path

from . import api, conf, views

season = "api/minecraft/v1/seasons/<str:sid>/"
player = season + "players/<uuid:uid>/"


def gated(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if not conf.enabled():
            raise Http404
        return view(request, *args, **kwargs)
    return wrapped


urlpatterns = [
    path("teacher/minecraft/", gated(views.teacher), name="minecraft_teacher"),
    path("tower/minecraft/", gated(views.student), name="minecraft_student"),
    path("tower/minecraft/atlas/", gated(views.atlas_student), name="minecraft_atlas"),
    path("tower/minecraft/atlas/state", gated(views.atlas_student_state)),
    path("tower/minecraft/atlas/data", gated(views.atlas_student_data)),
    path("teacher/minecraft/atlas/", gated(views.atlas_teacher), name="minecraft_teacher_atlas"),
    path("teacher/minecraft/atlas/state", gated(views.atlas_teacher_state)),
    path("teacher/minecraft/atlas/data", gated(views.atlas_teacher_data)),
    path("api/minecraft/v1/seasons", gated(api.launch)),
    path("api/minecraft/v1/seasons/current", gated(api.current_season)),
    path(season + "participants", gated(api.enroll)),
    path(season + "link-confirmations", gated(api.confirm)),
    path(season + "projection", gated(api.projection)),
    path(player + "state", gated(api.state)),
    path(player + "territories/<str:tid>/options", gated(api.options)),
    path(player + "purchase-quotes", gated(api.quote)),
    path(player + "commands", gated(api.command)),
    path(player + "link-challenges", gated(api.challenge)),
]
