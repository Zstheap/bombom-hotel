from django.core.management.base import BaseCommand

from hotel import services


class Command(BaseCommand):
    help = "Send check-in reminder emails for bookings starting tomorrow"

    def handle(self, *args, **kwargs):
        _, sent, failed = services.send_due_reminders()
        self.stdout.write(self.style.SUCCESS(f"Sent {sent} check-in reminder email(s)."))
        if failed:
            self.stdout.write(self.style.WARNING(f"{failed} could not be sent and will be retried on the next run."))
