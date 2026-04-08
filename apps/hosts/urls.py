from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .views import HostViewSet

router = DefaultRouter()
router.register(r"hosts", HostViewSet, basename="host")

urlpatterns = [
    path("", include(router.urls)),
]
