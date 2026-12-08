from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('notifications', '0002_webhookevent_delivery'),
    ]

    # No default: the table has no rows yet, so the required column can be added as is.
    operations = [
        migrations.AddField(
            model_name='reminder',
            name='days_before',
            field=models.PositiveSmallIntegerField(),
        ),
    ]
