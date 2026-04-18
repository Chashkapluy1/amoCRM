from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .views import JobViewSet, ExecutionViewSet, AuditLogViewSet

router = DefaultRouter()
router.register(r"jobs", JobViewSet, basename="job")
router.register(r"executions", ExecutionViewSet, basename="execution")
router.register(r"audit-logs", AuditLogViewSet, basename="auditlog")

urlpatterns = [
    path("", include(router.urls)),
]
