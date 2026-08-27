"""REST routes.

The `name=` of each route is the SecService capability it exposes, not a
URL-ish label. The path stays REST-idiomatic; the name makes façade parity
mechanically checkable (see tests/test_facade_parity.py), which is how a tool
existing on only one façade gets caught.
"""

from django.urls import path

from . import views

urlpatterns = [
    path("health/", views.health, name="health"),
    path("company/", views.company, name="find_company"),
    path("filings/", views.filings, name="list_filings"),
    path("filing/", views.filing, name="get_filing"),
    path("filing/toc/", views.filing_toc, name="get_filing_toc"),
    path("filing/section/", views.filing_section, name="get_filing_section"),
    path("facts/", views.company_facts, name="get_company_facts"),
    path("metric/", views.metric_history, name="get_metric_history"),
]
