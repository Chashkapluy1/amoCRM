from django.urls import path
from .views import WebhookReceiveView

urlpatterns = [
    path("jobs", WebhookReceiveView.as_view(), name="webhook-jobs"),
]
