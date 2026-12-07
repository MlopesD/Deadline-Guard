from django.apps import AppConfig


class FakeProviderConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'fake_provider'
