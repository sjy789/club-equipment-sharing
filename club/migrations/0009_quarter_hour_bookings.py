from django.db import migrations, models


def quarter_hours(apps, schema_editor):
    rules = apps.get_model("club", "Rule").objects.using(schema_editor.connection.alias)
    rules.exclude(slot_minutes=15).update(slot_minutes=15, version=models.F("version") + 1)


class Migration(migrations.Migration):
    dependencies = [("club", "0008_exception_handling")]
    operations = [
        migrations.AlterField(
            model_name="rule", name="slot_minutes",
            field=models.PositiveSmallIntegerField(default=15),
        ),
        migrations.RunPython(quarter_hours, migrations.RunPython.noop),
    ]
