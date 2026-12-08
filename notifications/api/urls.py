from django.urls import path

from notifications.api.views import ProviderWebhookView

urlpatterns = [
    path('webhooks/provider/', ProviderWebhookView.as_view(), name='provider-webhook'),
]
