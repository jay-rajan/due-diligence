from django.urls import include, path

urlpatterns = [
    path("api/", include("sec_service.urls")),
]
