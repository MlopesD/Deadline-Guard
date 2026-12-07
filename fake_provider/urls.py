from django.urls import path

from fake_provider.views import SendMessageView

urlpatterns = [
    path('messages/', SendMessageView.as_view(), name='fake-provider-send-message'),
]
