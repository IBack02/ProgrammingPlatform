from django.contrib import admin
from django.urls import path, include
from django.views.generic import RedirectView

urlpatterns = [
    path("", RedirectView.as_view(url="/student/login/", permanent=False)),
    path("admin/", admin.site.urls),
    path("kyzylorda/", include("city_twin.urls")),
    path("", include("core.urls")),
    path("", include("tower.urls")),
    path("", include("minecraft_bridge.urls")),
]
