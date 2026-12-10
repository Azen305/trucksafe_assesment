"""
URL configuration for the TruckSafe project.

The frontend contract lives under ``/api/v1/`` (docs/05-api-contract.md);
Django admin stays at ``/admin/``.
"""
from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/v1/", include("routing.urls")),
]
