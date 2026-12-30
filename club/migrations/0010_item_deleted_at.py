from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("club", "0009_quarter_hour_bookings")]
    operations = [
        migrations.AddField(
            model_name="item", name="deleted_at",
            field=models.DateTimeField(editable=False, null=True),
        ),
    ]
