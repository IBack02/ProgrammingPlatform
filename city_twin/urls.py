from django.urls import path

from .views import index

app_name = "city_twin"
urlpatterns = [path("", index, name="index")]
