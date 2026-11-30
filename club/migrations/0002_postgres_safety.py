from django.db import migrations


def forwards(apps, schema_editor):
    apps.get_model("club", "Rule").objects.get_or_create(pk=1)
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")
        schema_editor.execute('''ALTER TABLE club_occupancy ADD CONSTRAINT no_overlapping_item_occupancy
            EXCLUDE USING gist (item_id WITH =, tstzrange(start, "end", '[)') WITH &&) WHERE (active)''')


def backwards(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute("ALTER TABLE club_occupancy DROP CONSTRAINT IF EXISTS no_overlapping_item_occupancy")


class Migration(migrations.Migration):
    dependencies = [("club", "0001_initial")]
    operations = [migrations.RunPython(forwards, backwards)]
