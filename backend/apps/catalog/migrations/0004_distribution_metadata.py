from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0003_alter_submission_options"),
    ]

    operations = [
        migrations.AddField(
            model_name="listing",
            name="category",
            field=models.CharField(db_index=True, default="digital", max_length=32),
        ),
        migrations.AddField(
            model_name="listing",
            name="description",
            field=models.CharField(blank=True, max_length=500),
        ),
        migrations.AddField(
            model_name="listing",
            name="featured",
            field=models.BooleanField(db_index=True, default=False),
        ),
        migrations.AddField(
            model_name="listing",
            name="play_product_id",
            field=models.CharField(
                blank=True, max_length=128, null=True, unique=True
            ),
        ),
        migrations.AddField(
            model_name="listing",
            name="tags",
            field=models.JSONField(default=list),
        ),
    ]
