from django.urls import path

from . import views

urlpatterns = [
    path("health/", views.health, name="health"),
    path("company/", views.company, name="company"),
    path("filings/", views.filings, name="filings"),
]
