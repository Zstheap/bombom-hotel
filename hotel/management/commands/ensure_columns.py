from django.core.management.base import BaseCommand
from django.db import connection


class Command(BaseCommand):
    help = "Safely ensure new columns exist on existing databases without duplicate-column errors."

    def handle(self, *args, **options):
        checks = [
            ("hotel_payment", "refund_amount", "NUMERIC(8, 2) NOT NULL DEFAULT 0"),
            ("hotel_loyaltyaccount", "member_status", "VARCHAR(15) NOT NULL DEFAULT 'ACTIVE'"),
            ("hotel_staffactivitylog", "review_status", "VARCHAR(15) NOT NULL DEFAULT 'PENDING'"),
            ("hotel_staffactivitylog", "review_note", "VARCHAR(255) NOT NULL DEFAULT ''"),
        ]
        with connection.cursor() as cursor:
            for table, col, sql_type in checks:
                existing = {c.name for c in connection.introspection.get_table_description(cursor, table)}
                if col not in existing:
                    cursor.execute(f"ALTER TABLE {table} ADD COLUMN {col} {sql_type};")
                    self.stdout.write(f"Added {table}.{col}")
