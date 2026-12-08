from datetime import timedelta
from decimal import Decimal
from django.conf import settings
from django.core.validators import MinValueValidator, MaxValueValidator
from django.db import models, transaction
from django.utils import timezone


class LoyaltyAccount(models.Model):
    # level: (completed stays needed, points needed). Either one is enough.
    LEVEL_RULES = {2: (3, 500), 3: (6, 1500)}
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="loyalty")
    points = models.PositiveIntegerField(default=0)
    lifetime_bookings = models.PositiveIntegerField(default=0)
    avatar = models.ImageField(upload_to="avatars/", blank=True, null=True)
    phone = models.CharField(max_length=30, blank=True)
    date_of_birth = models.DateField(null=True, blank=True)
    nationality = models.CharField(max_length=80, blank=True)
    gender = models.CharField(
        max_length=20, blank=True,
        choices=[("MALE", "Male"), ("FEMALE", "Female"), ("OTHER", "Other")],
    )
    address = models.CharField(max_length=255, blank=True)
    # The address that was confirmed by link. Changing the email makes it unverified again.
    verified_email = models.EmailField(blank=True)
    STATUS_CHOICES = [
        ("ACTIVE", "Active"),
        ("VIP", "VIP"),
        ("SUSPENDED", "Suspended"),
    ]
    member_status = models.CharField(max_length=15, choices=STATUS_CHOICES, default="ACTIVE")

    @property
    def email_verified(self):
        return bool(self.user.email) and self.verified_email.lower() == self.user.email.lower()

    @property
    def lifetime_points(self):
        """Current balance plus points spent on bookings that were not cancelled."""
        spent = Booking.objects.filter(member_id=self.user_id).exclude(status="CANCELLED").aggregate(
            total=models.Sum("points_redeemed")
        )["total"]
        return self.points + (spent or 0)

    @property
    def level(self):
        for level in (3, 2):
            stays, points = self.LEVEL_RULES[level]
            if self.lifetime_bookings >= stays or self.lifetime_points >= points:
                return level
        return 1

    @property
    def level_name(self):
        return f"Genius Level {self.level}"

    @property
    def next_level_bookings_away(self):
        if self.level >= 3:
            return 0
        return max(0, self.LEVEL_RULES[self.level + 1][0] - self.lifetime_bookings)

    @property
    def next_level_points_away(self):
        if self.level >= 3:
            return 0
        return max(0, self.LEVEL_RULES[self.level + 1][1] - self.lifetime_points)

    @property
    def has_priority_checkin(self):
        return self.level >= 2

    @property
    def has_vip_perks(self):
        return self.level >= 3

    @property
    def redeemable_rm(self):
        return (Decimal(self.points) / Decimal("10")).quantize(Decimal("0.01"))

    def __str__(self):
        return f"{self.user.username} ({self.points} pts, {self.level_name})"


class RoomType(models.Model):
    name = models.CharField(max_length=100, unique=True)
    price = models.DecimalField(max_digits=8, decimal_places=2)
    capacity = models.PositiveIntegerField(default=2)
    star_rating = models.PositiveSmallIntegerField(default=3, validators=[MinValueValidator(1), MaxValueValidator(5)])
    amenities = models.CharField(max_length=255, blank=True, default="Free Wi-Fi, Air Conditioning, Free Breakfast")
    description = models.TextField(blank=True)

    @property
    def amenities_list(self):
        return [a.strip() for a in self.amenities.split(",") if a.strip()]

    def __str__(self):
        return self.name


class Room(models.Model):
    AMENITY_CHOICES = [
        ("Restaurant", "bi-cup-straw"),
        ("Indoor swimming pool", "bi-water"),
        ("Outdoor swimming pool", "bi-tsunami"),
        ("Fitness Room - Free", "bi-bicycle"),
        ("Private parking - Free", "bi-p-circle"),
        ("Children's Pool", "bi-emoji-smile"),
        ("Wi-Fi in Public Areas", "bi-wifi"),
        ("Luggage Storage - Free", "bi-luggage"),
    ]
    number = models.CharField(max_length=10, unique=True)
    room_type = models.ForeignKey(RoomType, on_delete=models.PROTECT, related_name="rooms")
    custom_price = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    amenities = models.CharField(
        max_length=500, blank=True,
        default="Wi-Fi in Public Areas,Private parking - Free,Restaurant",
    )
    HOUSEKEEPING_CHOICES = [
        ("DIRTY", "Dirty (Needs Cleaning)"),
        ("CLEANING", "Cleaning in Progress"),
        ("READY", "Ready"),
    ]
    housekeeping_status = models.CharField(max_length=15, choices=HOUSEKEEPING_CHOICES, default="READY")
    is_active = models.BooleanField(default=True)
    description = models.TextField(blank=True)
    image = models.ImageField(upload_to="rooms/", blank=True, null=True)

    @property
    def effective_description(self):
        return self.description.strip() or self.room_type.description

    @property
    def effective_price(self):
        return self.custom_price if self.custom_price is not None else self.room_type.price

    @property
    def amenities_list(self):
        if self.amenities:
            return [a.strip() for a in self.amenities.split(",") if a.strip()]
        return self.room_type.amenities_list

    @property
    def amenities_with_icons(self):
        icon_map = dict(self.AMENITY_CHOICES)
        return [(name, icon_map.get(name, "bi-check-circle")) for name in self.amenities_list]

    @property
    def review_count(self):
        return self.reviews.count()

    @property
    def all_images(self):
        imgs = []
        if self.image:
            imgs.append(self.image)
        imgs.extend(gi.image for gi in self.gallery.all())
        return imgs

    @property
    def average_rating(self):
        qs = self.reviews.all()
        if not qs.exists():
            return None
        return round(sum(r.rating for r in qs) / qs.count(), 1)

    @property
    def display_stars(self):
        avg = self.average_rating
        if avg is not None:
            return max(1, min(5, int(avg + 0.5)))
        return self.room_type.star_rating

    def __str__(self):
        return f"{self.number} - {self.room_type.name}"


class PromoCode(models.Model):
    DISCOUNT_TYPES = [
        ("PERCENT", "Percentage (%)"),
        ("FIXED", "Fixed Amount (RM)"),
    ]
    code = models.CharField(max_length=20, unique=True)
    discount_type = models.CharField(max_length=10, choices=DISCOUNT_TYPES, default="PERCENT")
    discount_value = models.DecimalField(max_digits=8, decimal_places=2)
    active = models.BooleanField(default=True)
    expiry_date = models.DateField(null=True, blank=True)

    def calculate_discount(self, subtotal):
        if self.discount_type == "PERCENT":
            discount = (subtotal * self.discount_value / Decimal("100")).quantize(Decimal("0.01"))
        else:
            discount = self.discount_value
        return max(Decimal("0.00"), min(subtotal, discount))

    def __str__(self):
        return self.code


class BookingQuerySet(models.QuerySet):
    def overlapping(self, start, end):
        """Active bookings that occupy any night between start and end."""
        return self.filter(check_in__lt=end, check_out__gt=start, status__in=Booking.ACTIVE_STATUSES)


class Booking(models.Model):
    ACTIVE_STATUSES = ["PENDING", "PAID", "CHECKED_IN"]
    TRANSITIONS = {
        "PENDING": ["PAID", "CANCELLED"],
        "PAID": ["CHECKED_IN", "CANCELLED", "NO_SHOW"],
        "CHECKED_IN": ["CHECKED_OUT"],
        "CHECKED_OUT": [],
        "CANCELLED": [],
    }
    STATUS_CHOICES = [
        ("PENDING", "Pending payment"),
        ("PAID", "Paid"),
        ("CHECKED_IN", "Checked in"),
        ("CHECKED_OUT", "Checked out"),
        ("NO_SHOW", "No-show"),
        ("CANCELLED", "Cancelled"),
    ]
    member = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="hotel_bookings")
    room = models.ForeignKey(Room, on_delete=models.PROTECT, related_name="bookings")
    check_in = models.DateField()
    check_out = models.DateField()
    guests = models.PositiveIntegerField(default=1)
    nightly_rate = models.DecimalField(max_digits=8, decimal_places=2)
    discount = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    points_redeemed = models.PositiveIntegerField(default=0)
    points_discount = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    points_earned = models.PositiveIntegerField(default=0)
    points_awarded = models.BooleanField(default=False)
    reminder_sent = models.BooleanField(default=False)
    promo_code = models.ForeignKey(PromoCode, null=True, blank=True, on_delete=models.SET_NULL)
    status = models.CharField(max_length=15, choices=STATUS_CHOICES, default="PENDING")
    created_at = models.DateTimeField(default=timezone.now)

    objects = BookingQuerySet.as_manager()

    @property
    def has_started(self):
        return self.check_in <= timezone.localdate()

    def can_change_to(self, new_status):
        if new_status in ("CHECKED_IN", "CHECKED_OUT") and not self.has_started:
            return False
        return new_status in self.TRANSITIONS.get(self.status, [])

    @property
    def status_options(self):
        allowed = [self.status, *filter(self.can_change_to, self.TRANSITIONS.get(self.status, []))]
        return [(code, label) for code, label in self.STATUS_CHOICES if code in allowed]

    @property
    def member_level(self):
        loyalty = getattr(self.member, "loyalty", None)
        return loyalty.level if loyalty else 1

    @property
    def points_to_earn(self):
        return int(self.total)  # 1 point per RM 1 paid

    @property
    def expires_at(self):
        return self.created_at + timedelta(minutes=settings.PENDING_HOLD_MINUTES)

    @property
    def nights(self):
        return (self.check_out - self.check_in).days

    @property
    def subtotal(self):
        return self.nightly_rate * self.nights

    @property
    def total(self):
        return max(Decimal("0.00"), self.subtotal - self.discount - self.points_discount)

    @transaction.atomic
    def award_loyalty_points(self):
        if self.points_awarded:
            return
        loyalty, _ = LoyaltyAccount.objects.select_for_update().get_or_create(user=self.member)
        earned = self.points_to_earn
        loyalty.points += earned
        loyalty.lifetime_bookings += 1
        loyalty.save()
        self.points_earned = earned
        self.points_awarded = True
        self.save(update_fields=["points_earned", "points_awarded"])
        if earned > 0:
            LoyaltyTransaction.objects.create(
                user=self.member,
                tx_type="EARN",
                points=earned,
                booking=self,
                description=f"Earned from Booking #{self.pk} (Room {self.room.number})",
            )

    def cancellation_refund_info(self):
        """Return (refund_rate_pct, refund_amount, rule_label) based on days before check-in."""
        days = (self.check_in - timezone.localdate()).days
        if self.status == "PENDING":
            return (100, Decimal("0.00"), "Pending booking: free cancellation (no payment made).")
        if days >= 3:
            return (100, self.total, "3+ days before check-in: 100% full refund.")
        if days >= 1:
            amt = (self.total * Decimal("0.50")).quantize(Decimal("0.01"))
            return (50, amt, "1–2 days before check-in: 50% partial refund.")
        return (0, Decimal("0.00"), "Less than 24 hours / check-in day: non-refundable (0% refund).")

    def __str__(self):
        return f"Booking #{self.pk} - {self.room}"


class Payment(models.Model):
    METHOD_CHOICES = [
        ("STRIPE", "Stripe Checkout"),
        ("CARD", "Credit / Debit Card"),
        ("APPLE_PAY", "Apple Pay"),
        ("LINK", "Link"),
        ("COUNTER", "Paid at counter"),
    ]
    STATUS_CHOICES = [
        ("COMPLETED", "Completed"),
        ("PENDING", "Pending"),
        ("REFUNDED", "Refunded"),
        ("CANCELLED", "Cancelled"),
    ]
    booking = models.OneToOneField(Booking, on_delete=models.CASCADE, related_name="payment")
    receipt_number = models.CharField(max_length=30, unique=True)
    amount = models.DecimalField(max_digits=8, decimal_places=2)
    refund_amount = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    payment_method = models.CharField(max_length=15, choices=METHOD_CHOICES, default="CARD")
    card_last4 = models.CharField(max_length=4, blank=True)
    billing_country = models.CharField(max_length=60, default="Malaysia")
    status = models.CharField(max_length=15, choices=STATUS_CHOICES, default="COMPLETED")
    paid_at = models.DateTimeField(default=timezone.now)

    def __str__(self):
        return f"{self.receipt_number} - RM {self.amount}"


class BlockedDate(models.Model):
    date = models.DateField(unique=True)
    description = models.CharField(max_length=100, blank=True)

    def __str__(self):
        return f"{self.date} {self.description}"


class Review(models.Model):
    booking = models.OneToOneField(Booking, on_delete=models.CASCADE, related_name="review", null=True, blank=True)
    room = models.ForeignKey(Room, on_delete=models.CASCADE, related_name="reviews")
    member = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="hotel_reviews")
    rating = models.PositiveSmallIntegerField(validators=[MinValueValidator(1), MaxValueValidator(5)])
    comment = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.room.number} - {self.rating}/5 by {self.member.username}"


class RoomImage(models.Model):
    room = models.ForeignKey(Room, on_delete=models.CASCADE, related_name="gallery")
    image = models.ImageField(upload_to="rooms/gallery/")
    caption = models.CharField(max_length=100, blank=True)

    def __str__(self):
        return f"Photo for Room {self.room.number}"


class LoyaltyTransaction(models.Model):
    TX_TYPES = [
        ("EARN", "Earned"),
        ("REDEEM", "Redeemed"),
        ("REFUND", "Refunded"),
    ]
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="loyalty_transactions")
    tx_type = models.CharField(max_length=10, choices=TX_TYPES)
    points = models.PositiveIntegerField()
    booking = models.ForeignKey(Booking, null=True, blank=True, on_delete=models.SET_NULL, related_name="point_transactions")
    description = models.CharField(max_length=200)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.user.username} {self.tx_type} {self.points} pts"


class StaffProfile(models.Model):
    ROLE_CHOICES = [
        ("ADMIN", "Administrator"),
        ("FRONT_DESK", "Front Desk"),
        ("RECEPTION", "Reception"),
        ("HOUSEKEEPING", "Housekeeping"),
        ("ACCOUNTING", "Accounting"),
        ("MARKETING", "Marketing"),
    ]
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="staff_profile")
    role = models.CharField(max_length=20, choices=ROLE_CHOICES, default="RECEPTION")
    department = models.CharField(max_length=80, blank=True, default="Hotel Operations")
    phone = models.CharField(max_length=30, blank=True)
    notes = models.CharField(max_length=255, blank=True)

    def __str__(self):
        return f"{self.user.username} ({self.get_role_display()})"


class StaffActivityLog(models.Model):
    REVIEW_STATUS_CHOICES = [
        ("PENDING", "Pending Review"),
        ("REVIEWED", "Reviewed"),
        ("FLAGGED", "Flagged"),
        ("ARCHIVED", "Archived"),
    ]
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="staff_logs")
    action = models.CharField(max_length=80)
    target = models.CharField(max_length=120, blank=True)
    details = models.TextField(blank=True)
    review_status = models.CharField(max_length=15, choices=REVIEW_STATUS_CHOICES, default="PENDING")
    review_note = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.action} - {self.target}"
