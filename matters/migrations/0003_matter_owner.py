import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('matters', '0002_matter_deadline'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    # No default: the table has no rows yet, so the required column can be added as is.
    operations = [
        migrations.AddField(
            model_name='matter',
            name='owner',
            field=models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='matters', to=settings.AUTH_USER_MODEL),
        ),
    ]
