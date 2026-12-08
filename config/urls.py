from django.contrib import admin
from django.urls import (
    include,
    path,
)
from rest_framework.routers import DefaultRouter

from config.views import (
    ThrottledObtainAuthToken,
    health_view,
)
from matters.api.views import (
    DeadlineViewSet,
    MatterViewSet,
)
from notifications.api.views import ReminderViewSet

api_router = DefaultRouter()
api_router.register('matters', MatterViewSet, basename='matter')
api_router.register('deadlines', DeadlineViewSet, basename='deadline')
api_router.register('reminders', ReminderViewSet, basename='reminder')

urlpatterns = [
    path('admin/', admin.site.urls),
    path('health/', health_view, name='health'),
    path('api/auth/token/', ThrottledObtainAuthToken.as_view(), name='api-token'),
    path('api/', include(api_router.urls)),
    path('fake-provider/', include('fake_provider.urls')),
    path('', include('notifications.api.urls')),
]
