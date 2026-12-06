from datetime import date
from django.core.management.base import BaseCommand
from django.contrib.auth.models import User
from hotel.models import LoyaltyAccount, RoomType, Room, PromoCode


class Command(BaseCommand):
    help = "Create sample room inventory, promo codes and demo accounts for Bombom Hotel"

    def handle(self, *args, **kwargs):
        types_data = [
            ("Single Room", 80, 1, 2, "Cozy single room ideal for solo business or leisure travellers."),
            ("Standard Room", 100, 2, 3, "Stylish hotel room with complimentary high-speed Wi-Fi and modern aesthetic."),
            ("Double Room", 150, 2, 3, "Comfortable double-bed room designed for couples or two guests."),
            ("Superior Room", 250, 3, 4, "Spacious room with upgraded amenities, work desk, and city or sea view."),
            ("Deluxe Room", 350, 3, 4, "Upgraded deluxe room featuring premium bedding and lounge seating."),
            ("Deluxe Suite", 450, 4, 5, "Luxury suite with separate living area and ultimate comfort for families."),
        ]
        for name, price, cap, stars, desc in types_data:
            RoomType.objects.update_or_create(
                name=name,
                defaults={"price": price, "capacity": cap, "star_rating": stars, "description": desc},
            )

        rooms_data = [
            ("S001", "Standard Room"),
            ("S002", "Standard Room"),
            ("S003", "Standard Room"),
            ("S101", "Superior Room"),
            ("S102", "Superior Room"),
            ("D201", "Deluxe Suite"),
        ]
        for number, type_name in rooms_data:
            Room.objects.get_or_create(
                number=number,
                defaults={"room_type": RoomType.objects.get(name=type_name)},
            )

        PromoCode.objects.update_or_create(
            code="SAVE10",
            defaults={"discount_type": "PERCENT", "discount_value": 10, "active": True, "expiry_date": date(2027, 3, 31)},
        )
        PromoCode.objects.update_or_create(
            code="WELCOME10",
            defaults={"discount_type": "FIXED", "discount_value": 10, "active": True},
        )
        PromoCode.objects.update_or_create(
            code="FESTIVE30",
            defaults={"discount_type": "FIXED", "discount_value": 30, "active": True},
        )

        if not User.objects.filter(username="admin").exists():
            admin_u = User.objects.create_superuser("admin", "admin@bombomhotel.com", "Admin12345!")
            LoyaltyAccount.objects.get_or_create(user=admin_u)
            self.stdout.write("Created admin account: admin / Admin12345!")
        if not User.objects.filter(username="alice").exists():
            alice_u = User.objects.create_user("alice", "alice@bombomhotel.com", "Member12345!", first_name="Alice Tan")
            LoyaltyAccount.objects.get_or_create(user=alice_u, defaults={"points": 200, "lifetime_bookings": 1})
            self.stdout.write("Created member account: alice / Member12345! (200 Loyalty Points)")
        self.stdout.write(self.style.SUCCESS("Bombom Hotel sample data ready."))
