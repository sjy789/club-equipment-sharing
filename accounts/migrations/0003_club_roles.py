from django.db import migrations


def forwards(apps, schema_editor):
    apps.get_model("accounts", "User").objects.filter(role="student").update(role="member")


def backwards(apps, schema_editor):
    apps.get_model("accounts", "User").objects.filter(role="member").update(role="student")


class Migration(migrations.Migration):
    dependencies = [("accounts", "0002_user_must_change_password_alter_user_role")]
    operations = [migrations.RunPython(forwards, backwards)]
