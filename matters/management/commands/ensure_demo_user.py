from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand

from matters.models import User


class Command(BaseCommand):
    """Create the demo user on startup, so the API and the admin can be tried with no manual setup."""

    help = 'Create the DEMO_USERNAME user with DEMO_PASSWORD if it does not exist yet.'

    def handle(
        self,
        *args: Any,
        **options: Any,
    ) -> None:
        """Create the demo user, leaving an existing one untouched.

        Args:
            args: Unused positional arguments.
            options: Unused command options.
        """
        if User.objects.filter(username=settings.DEMO_USERNAME).exists():
            self.stdout.write(f'Demo user "{settings.DEMO_USERNAME}" already exists.')
            return

        User.objects.create_superuser(
            username=settings.DEMO_USERNAME,
            password=settings.DEMO_PASSWORD,
            email='',
        )
        self.stdout.write(f'Created demo user "{settings.DEMO_USERNAME}".')
