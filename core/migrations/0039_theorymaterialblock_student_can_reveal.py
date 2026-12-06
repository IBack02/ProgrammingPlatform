from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0038_exam_diagram_storage'),
    ]

    operations = [
        migrations.AddField(
            model_name='theorymaterialblock',
            name='student_can_reveal',
            field=models.BooleanField(default=False),
        ),
    ]
