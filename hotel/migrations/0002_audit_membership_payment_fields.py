from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("hotel", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="loyaltyaccount",
            name="member_status",
            field=models.CharField(
                choices=[("ACTIVE", "Active"), ("VIP", "VIP"), ("SUSPENDED", "Suspended")],
                default="ACTIVE",
                max_length=15,
            ),
        ),
        migrations.AlterField(
            model_name="payment",
            name="status",
            field=models.CharField(
                choices=[
                    ("COMPLETED", "Completed"),
                    ("PENDING", "Pending"),
                    ("REFUNDED", "Refunded"),
                    ("CANCELLED", "Cancelled"),
                ],
                default="COMPLETED",
                max_length=15,
            ),
        ),
        migrations.AddField(
            model_name="staffactivitylog",
            name="review_note",
            field=models.CharField(blank=True, max_length=255),
        ),
        migrations.AddField(
            model_name="staffactivitylog",
            name="review_status",
            field=models.CharField(
                choices=[
                    ("PENDING", "Pending Review"),
                    ("REVIEWED", "Reviewed"),
                    ("FLAGGED", "Flagged"),
                    ("ARCHIVED", "Archived"),
                ],
                default="PENDING",
                max_length=15,
            ),
        ),
    ]
