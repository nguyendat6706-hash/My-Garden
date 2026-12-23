from django.db import migrations


def initialize_queue(apps, schema_editor):
    apps.get_model("mygarden", "OrderQueue").objects.using(
        schema_editor.connection.alias,
    ).get_or_create(pk=1)


class Migration(migrations.Migration):
    dependencies = [("mygarden", "0001_initial")]
    operations = [migrations.RunPython(initialize_queue, migrations.RunPython.noop)]
