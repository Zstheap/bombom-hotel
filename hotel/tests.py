import base64
import re
import shutil
import tempfile
from datetime import timedelta
from io import BytesIO

from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone
from PIL import Image

from .forms import PromoCodeForm
from .models import Booking, LoyaltyAccount, Payment, PromoCode, Review, Room, RoomImage, RoomType, StaffProfile

MEDIA = tempfile.mkdtemp()


def png_bytes():
    out = BytesIO()
    Image.new("RGB", (10, 10), "red").save(out, format="PNG")
    return out.getvalue()


@override_settings(MEDIA_ROOT=MEDIA)
class HotelTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        self.member = User.objects.create_user("m", password="x")
        self.staff = User.objects.create_user("s", password="x", is_staff=True)
        self.admin = User.objects.create_superuser("root", "root@example.com", "x")
        cache.clear()
        self.loyalty = LoyaltyAccount.objects.create(user=self.member, points=200, lifetime_bookings=1)
        room_type = RoomType.objects.create(name="Std", price=100, capacity=2)
        self.rooms = [Room.objects.create(number=f"R{i}", room_type=room_type) for i in range(3)]
        self.client.force_login(self.member)

    def day(self, n):
        return timezone.localdate() + timedelta(days=n)

    def make(self, start=1, end=3, status="PENDING", room=None, **extra):
        return Booking.objects.create(
            member=self.member, room=room or self.rooms[0], check_in=self.day(start),
            check_out=self.day(end), nightly_rate=100, status=status, **extra)

    def book(self, room, **extra):
        return self.client.post(f"/book/{room.pk}/", {
            "check_in": self.day(1), "check_out": self.day(3), "guests": 1, **extra})

    def pay(self, booking, method="APPLE_PAY"):
        return self.client.post(f"/booking/{booking.pk}/pay/", {
            "payment_method": method, "email": "a@a.com", "billing_country": "MY"})

    def staff_set(self, booking, status):
        self.client.force_login(self.staff)
        self.client.post(f"/admin-panel/booking/{booking.pk}/", {"status": status})
        self.client.force_login(self.member)
        booking.refresh_from_db()

    def points(self):
        self.loyalty.refresh_from_db()
        return self.loyalty.points

    # Avatar
    def test_non_image_avatar_rejected(self):
        for data in (
            {"avatar_file": SimpleUploadedFile("x.html", b"<script></script>", "text/html")},
            {"cropped_avatar": "data:image/png;base64," + base64.b64encode(b"<script>").decode()},
            {"cropped_avatar": "data:image/png,abc"},
            {"cropped_avatar": "data:image/png;base64,@@@"},
        ):
            self.assertEqual(self.client.post("/profile/", data).status_code, 302)
        self.loyalty.refresh_from_db()
        self.assertFalse(self.loyalty.avatar)

    def test_valid_avatar_saved_as_png(self):
        self.client.post("/profile/", {"avatar_file": SimpleUploadedFile("x.html", png_bytes())})
        self.loyalty.refresh_from_db()
        self.assertTrue(self.loyalty.avatar.name.endswith(".png"))
        self.loyalty.avatar.delete()
        self.client.post("/profile/", {
            "cropped_avatar": "data:image/png;base64," + base64.b64encode(png_bytes()).decode()})
        self.loyalty.refresh_from_db()
        self.assertTrue(self.loyalty.avatar)

    # Status flow and points
    def test_normal_flow(self):
        self.book(self.rooms[0], check_in=self.day(0), check_out=self.day(2))
        b = Booking.objects.get()
        self.pay(b)
        self.assertEqual(self.points(), 200)
        self.staff_set(b, "CHECKED_IN")
        self.assertEqual(self.points(), 200)
        self.staff_set(b, "CHECKED_OUT")
        self.assertEqual(self.points(), 400)
        self.assertEqual(self.loyalty.lifetime_bookings, 2)

    def test_illegal_transitions_rejected(self):
        for current, target in (("PENDING", "CHECKED_OUT"), ("PENDING", "CHECKED_IN"),
                                ("PAID", "PENDING"), ("CANCELLED", "PAID"),
                                ("CHECKED_OUT", "CANCELLED")):
            b = self.make(status=current)
            self.staff_set(b, target)
            self.assertEqual(b.status, current, (current, target))
            b.delete()
        self.assertEqual(self.points(), 200)

    def test_staff_counter_payment_creates_payment(self):
        b = self.make()
        self.staff_set(b, "PAID")
        self.assertEqual(Payment.objects.get(booking=b).payment_method, "COUNTER")

    def test_customer_cannot_choose_counter(self):
        b = self.make()
        self.pay(b, "COUNTER")
        b.refresh_from_db()
        self.assertEqual(b.status, "PENDING")

    def test_staff_cancel_pending_returns_points(self):
        self.book(self.rooms[0], redeem_points="on")
        self.assertEqual(self.points(), 0)
        self.staff_set(Booking.objects.get(), "CANCELLED")
        self.assertEqual(self.points(), 200)

    def test_staff_cancel_paid_reverses_everything(self):
        self.book(self.rooms[0], redeem_points="on")
        b = Booking.objects.get()
        self.pay(b)
        self.staff_set(b, "CANCELLED")
        self.assertEqual(self.points(), 200)
        self.assertEqual(self.loyalty.lifetime_bookings, 1)
        self.assertEqual(Payment.objects.get(booking=b).status, "REFUNDED")
        self.assertEqual(self.client.get(f"/booking/{b.pk}/").status_code, 200)

    def test_customer_cannot_cancel_paid(self):
        b = self.make()
        self.pay(b)
        self.client.post(f"/booking/{b.pk}/cancel/")
        b.refresh_from_db()
        self.assertEqual(b.status, "PAID")

    # Search
    def test_search_checks_each_booking_separately(self):
        self.make(-20, -18, "PAID")
        self.make(20, 22, "CANCELLED")
        self.make(5, 7, "PAID", room=self.rooms[1])
        response = self.client.get("/rooms/", {"check_in": self.day(5), "check_out": self.day(7)})
        self.assertEqual(set(response.context["rooms"]), {self.rooms[0], self.rooms[2]})

    def test_odd_query_strings_do_not_crash(self):
        for query in ({"capacity": "²"}, {"stars": "²"}, {"type": "9" * 30},
                      {"min_price": "NaN"}, {"max_price": "Infinity"}, {"min_price": "abc"}):
            self.assertEqual(self.client.get("/rooms/", query).status_code, 200, query)

    # Holding and expiry
    def test_pending_limit(self):
        for room in self.rooms:
            self.book(room)
        self.assertEqual(Booking.objects.filter(status="PENDING").count(), 2)

    def test_pending_expires_and_returns_points(self):
        self.book(self.rooms[0], redeem_points="on")
        Booking.objects.update(created_at=timezone.now() - timedelta(minutes=31))
        b = Booking.objects.get()
        self.pay(b)
        b.refresh_from_db()
        self.assertEqual(b.status, "CANCELLED")
        self.assertEqual(self.points(), 200)
        self.assertFalse(Payment.objects.exists())

    def test_cannot_pay_stale_or_unavailable(self):
        past = self.make(-3, -1)
        self.pay(past)
        closed = self.make(room=self.rooms[1])
        Room.objects.filter(pk=self.rooms[1].pk).update(is_active=False)
        self.pay(closed)
        self.assertFalse(Payment.objects.exists())

    # Promo
    def test_promo_code_case_and_limits(self):
        form = PromoCodeForm({"code": "raya20", "discount_type": "PERCENT", "discount_value": 20, "active": True})
        self.assertTrue(form.is_valid())
        self.assertEqual(form.save().code, "RAYA20")
        for value in (-50, 0, 500):
            self.assertFalse(PromoCodeForm(
                {"code": f"A{value}", "discount_type": "PERCENT", "discount_value": value}).is_valid())
        PromoCode.objects.create(code="old", discount_type="FIXED", discount_value=10)
        self.book(self.rooms[0], promo_code="OLD")
        self.assertEqual(Booking.objects.get().discount, 10)

    def test_pages_render(self):
        b = self.make()
        for url in ("/", "/rooms/", f"/book/{self.rooms[0].pk}/", f"/booking/{b.pk}/",
                    f"/booking/{b.pk}/pay/", "/my-bookings/", "/profile/"):
            self.assertEqual(self.client.get(url).status_code, 200, url)
        self.client.force_login(self.admin)
        for url in ("/admin-panel/", "/admin-panel/promos/", "/admin-panel/report/", "/admin-panel/staff/",
                    "/admin-panel/rooms/", "/admin-panel/room-types/"):
            self.assertEqual(self.client.get(url).status_code, 200, url)

    # Review is tied to the booking it was submitted from
    def test_review_uses_the_chosen_booking(self):
        first = self.make(-10, -8, "CHECKED_OUT")
        second = self.make(-5, -3, "CHECKED_OUT")
        self.client.post(f"/booking/{second.pk}/review/", {"rating": 4, "comment": "ok"})
        self.client.post(f"/booking/{second.pk}/review/", {"rating": 1})
        self.assertEqual(list(Review.objects.values_list("booking_id", "rating")), [(second.pk, 4)])
        self.assertContains(self.client.get(f"/book/{self.rooms[0].pk}/"), f"/booking/{first.pk}/#review")

    def test_review_needs_own_checked_out_booking(self):
        paid = self.make(status="PAID")
        self.client.post(f"/booking/{paid.pk}/review/", {"rating": 5})
        done = self.make(-5, -3, "CHECKED_OUT")
        self.client.force_login(self.staff)
        self.assertEqual(self.client.post(f"/booking/{done.pk}/review/", {"rating": 5}).status_code, 404)
        self.assertFalse(Review.objects.exists())

    # Search dates
    def test_search_rejects_bad_dates(self):
        for query in ({"check_in": self.day(1)}, {"check_out": self.day(2)},
                      {"check_in": self.day(3), "check_out": self.day(3)},
                      {"check_in": self.day(4), "check_out": self.day(2)},
                      {"check_in": self.day(-2), "check_out": self.day(1)},
                      {"check_in": "abc", "check_out": self.day(1)},
                      {"check_in": self.day(1), "check_out": self.day(20)},
                      {"check_in": self.day(40), "check_out": self.day(42)}):
            response = self.client.get("/rooms/", query)
            self.assertEqual(list(response.context["rooms"]), [], query)
        self.assertEqual(len(self.client.get("/rooms/").context["rooms"]), 3)

    # Email verification
    def test_email_verification(self):
        cache.clear()
        self.member.email = "m@example.com"
        self.member.save()
        self.assertContains(self.client.get("/profile/edit/"), "Unverified")
        self.assertEqual(self.client.get("/profile/email/send/").status_code, 405)
        self.client.post("/profile/email/send/")
        self.client.post("/profile/email/send/")  # within the cooldown
        self.assertEqual(len(mail.outbox), 1)
        path = re.search(r"http://testserver(\S+)", mail.outbox[0].body).group(1)

        self.client.force_login(self.staff)
        self.client.get(path)
        self.client.force_login(self.member)
        self.client.get(path[:-3] + "xx/")
        self.loyalty.refresh_from_db()
        self.assertFalse(self.loyalty.email_verified)
        with override_settings(EMAIL_VERIFY_MAX_AGE=-1):
            self.client.get(path)
        self.loyalty.refresh_from_db()
        self.assertFalse(self.loyalty.email_verified)

        self.client.get(path)
        response = self.client.get("/profile/edit/")
        self.assertNotContains(response, "Unverified")
        self.assertContains(response, "Verified")

        self.client.post("/profile/edit/", {"field": "email", "value": "new@example.com"})
        self.assertContains(self.client.get("/profile/edit/"), "Unverified")
        self.client.get(path)  # old link must not verify the new address
        self.assertContains(self.client.get("/profile/edit/"), "Unverified")

    # Levels and perks
    def test_level_shows_both_routes(self):
        self.loyalty.points, self.loyalty.lifetime_bookings = 600, 1
        self.loyalty.save()
        self.assertEqual(self.loyalty.level, 2)
        self.assertEqual(self.loyalty.next_level_bookings_away, 5)
        self.assertEqual(self.loyalty.next_level_points_away, 900)
        self.assertContains(self.client.get("/profile/"), "5 stay(s) or 900 pts away")

    def test_priority_guests_listed_first(self):
        other = User.objects.create_user("vip", password="x")
        LoyaltyAccount.objects.create(user=other, points=2000)
        normal = self.make(0, 2, "PAID")
        vip = self.make(0, 2, "PAID", room=self.rooms[1])
        Booking.objects.filter(pk=vip.pk).update(member=other)
        self.client.force_login(self.staff)
        response = self.client.get("/admin-panel/")
        self.assertEqual([b.pk for b in response.context["arrivals"]], [vip.pk, normal.pk])
        self.assertContains(response, "late check-out")

    def test_username_and_email_validated(self):
        for field, value in (("username", "=1+1 <x>"), ("username", "a" * 151), ("email", "a@")):
            self.client.post("/profile/edit/", {"field": field, "value": value})
        self.member.refresh_from_db()
        self.assertEqual((self.member.username, self.member.email), ("m", ""))
        self.client.post("/profile/edit/", {"field": "username", "value": "new_name"})
        self.member.refresh_from_db()
        self.assertEqual(self.member.username, "new_name")

    def test_csv_formula_cells_are_escaped(self):
        User.objects.filter(pk=self.member.pk).update(username="=1+1")
        self.make()
        self.client.force_login(self.admin)
        self.assertIn(",'=1+1,", self.client.get("/admin-panel/report/").content.decode())

    def test_spending_points_keeps_level(self):
        self.loyalty.points = 600
        self.loyalty.save()
        self.book(self.rooms[0], redeem_points="on")
        self.assertEqual(self.points(), 0)
        self.assertEqual((self.loyalty.lifetime_points, self.loyalty.level), (600, 2))
        self.staff_set(Booking.objects.get(), "CANCELLED")
        self.assertEqual((self.points(), self.loyalty.lifetime_points), (600, 600))

    def test_no_check_in_or_out_before_arrival_date(self):
        future = self.make(1, 3, "PAID")
        self.staff_set(future, "CHECKED_IN")
        self.assertEqual(future.status, "PAID")
        self.assertNotIn("CHECKED_IN", dict(future.status_options))
        legacy = self.make(1, 3, "CHECKED_IN", room=self.rooms[1])
        self.staff_set(legacy, "CHECKED_OUT")
        self.assertEqual(legacy.status, "CHECKED_IN")
        today = self.make(0, 2, "PAID", room=self.rooms[2])
        self.staff_set(today, "CHECKED_IN")
        self.assertEqual(today.status, "CHECKED_IN")
        self.assertEqual(self.points(), 200)


    # Staff roles
    def make_staff(self, name, role):
        user = User.objects.create_user(name, f"{name}@example.com", "x", is_staff=True)
        StaffProfile.objects.create(user=user, role=role)
        return user

    def test_staff_roles_limit_what_each_person_can_do(self):
        housekeeping = self.make_staff("hk", "HOUSEKEEPING")
        accounting = self.make_staff("acc", "ACCOUNTING")
        reception = self.make_staff("rec", "RECEPTION")
        promo = PromoCode.objects.create(code="KEEP", discount_type="FIXED", discount_value=10)
        b = self.make(0, 2, "PAID")
        self.client.force_login(housekeeping)
        self.assertEqual(self.client.get("/admin-panel/report/").status_code, 302)
        self.assertEqual(self.client.get("/admin-panel/").status_code, 302)
        self.assertEqual(self.client.post(f"/admin-panel/booking/{b.pk}/", {"status": "CHECKED_IN"}).status_code, 302)
        self.client.post(f"/admin-panel/promos/{promo.pk}/delete/")
        self.client.post("/admin-panel/room-types/", {"name": "X", "price": 5, "capacity": 1})
        b.refresh_from_db()
        self.assertEqual(b.status, "PAID")
        self.assertTrue(PromoCode.objects.filter(pk=promo.pk).exists())
        self.assertFalse(RoomType.objects.filter(name="X").exists())
        self.assertEqual(self.client.get("/admin-panel/rooms/").status_code, 200)
        self.client.force_login(accounting)
        self.assertEqual(self.client.get("/admin-panel/report/").status_code, 200)
        self.client.post(f"/admin-panel/booking/{b.pk}/", {"status": "CHECKED_IN"})
        b.refresh_from_db()
        self.assertEqual(b.status, "PAID")
        self.client.force_login(reception)
        self.assertEqual(self.client.get("/admin-panel/report/").status_code, 302)
        self.client.post(f"/admin-panel/booking/{b.pk}/", {"status": "CHECKED_IN"})
        b.refresh_from_db()
        self.assertEqual(b.status, "CHECKED_IN")

    def test_only_a_superuser_can_change_a_superuser(self):
        boss = self.make_staff("boss", "ADMIN")
        self.client.force_login(boss)
        self.client.post(f"/admin-panel/staff/{self.admin.pk}/toggle/")
        self.client.post(f"/admin-panel/staff/{self.admin.pk}/delete/")
        self.client.post(f"/admin-panel/staff/{self.admin.pk}/edit/", {
            "first_name": "x", "email": "evil@example.com", "role": "ADMIN",
            "department": "d", "phone": "", "is_active": "on"})
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.is_active)
        self.assertEqual(self.admin.email, "root@example.com")
        self.assertTrue(User.objects.filter(pk=self.admin.pk).exists())
        # Admins can still manage ordinary staff, but not change their own role.
        worker = self.make_staff("worker", "RECEPTION")
        self.client.post(f"/admin-panel/staff/{worker.pk}/toggle/")
        worker.refresh_from_db()
        self.assertFalse(worker.is_active)
        self.client.post(f"/admin-panel/staff/{boss.pk}/edit/", {
            "first_name": "b", "email": "boss@example.com", "role": "HOUSEKEEPING",
            "department": "d", "phone": "", "is_active": "on"})
        boss.staff_profile.refresh_from_db()
        self.assertEqual(boss.staff_profile.role, "ADMIN")

    # Gallery uploads
    def test_gallery_accepts_only_real_images_and_re_encodes_them(self):
        self.client.force_login(self.admin)
        url = f"/admin-panel/rooms/{self.rooms[0].pk}/edit/"
        form = {"number": "R0", "room_type": self.rooms[0].room_type_id, "custom_price": "100", "is_active": "on"}
        self.client.post(url, {**form, "gallery_images": [
            SimpleUploadedFile("evil.html", b"<script>alert(1)</script>", "text/html"),
            SimpleUploadedFile("fake.png", b"<script>alert(1)</script>", "image/png"),
            SimpleUploadedFile("ok.html", png_bytes(), "image/png"),
        ]})
        photos = list(RoomImage.objects.filter(room=self.rooms[0]))
        self.assertEqual(len(photos), 1)
        self.assertTrue(photos[0].image.name.endswith(".jpg"))
        with photos[0].image.open() as f:
            self.assertEqual(Image.open(f).format, "JPEG")

    # Password reset and sign-in throttling
    def request_otp(self, email):
        return self.client.post("/accounts/forgot-password/", {"email": email})

    def test_reset_page_looks_the_same_for_unknown_emails(self):
        self.client.logout()
        self.member.email = "m@example.com"
        self.member.save()
        known = self.request_otp("m@example.com")
        unknown = self.request_otp("nobody@example.com")
        self.assertEqual(known.status_code, unknown.status_code)
        self.assertEqual(known["Location"], unknown["Location"])
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(self.client.get("/accounts/reset-password-otp/").status_code, 200)

    def test_otp_requests_are_limited(self):
        self.client.logout()
        self.member.email = "m@example.com"
        self.member.save()
        for _ in range(6):
            self.request_otp("m@example.com")
        self.assertEqual(len(mail.outbox), 3)

    def test_asking_for_new_codes_does_not_reset_wrong_guess_count(self):
        self.client.logout()
        self.member.email = "m@example.com"
        self.member.save()
        guess = {"otp": "000000", "new_password1": "Str0ng-pass-99", "new_password2": "Str0ng-pass-99"}
        for round_ in range(2):
            self.request_otp("m@example.com")
            for _ in range(3):
                self.client.post("/accounts/reset-password-otp/", guess)
        # 5 wrong guesses were allowed in total, so the real code no longer works.
        code = re.search(r"\b(\d{6})\b", mail.outbox[-1].body).group(1)
        self.client.post("/accounts/reset-password-otp/", {**guess, "otp": code})
        self.member.refresh_from_db()
        self.assertFalse(self.member.check_password("Str0ng-pass-99"))

    def test_otp_reset_works_once(self):
        self.client.logout()
        self.member.email = "m@example.com"
        self.member.save()
        self.request_otp("m@example.com")
        code = re.search(r"\b(\d{6})\b", mail.outbox[0].body).group(1)
        data = {"otp": code, "new_password1": "Str0ng-pass-99", "new_password2": "Str0ng-pass-99"}
        self.assertEqual(self.client.post("/accounts/reset-password-otp/", data).status_code, 302)
        self.member.refresh_from_db()
        self.assertTrue(self.member.check_password("Str0ng-pass-99"))
        self.assertEqual(self.client.get("/accounts/reset-password-otp/").status_code, 302)

    def test_login_locks_after_repeated_failures(self):
        self.client.logout()
        for _ in range(5):
            self.assertEqual(self.client.post("/accounts/login/", {"username": "m", "password": "bad"}).status_code, 200)
        self.assertEqual(self.client.post("/accounts/login/", {"username": "m", "password": "x"}).status_code, 429)
        self.assertEqual(self.client.post("/accounts/login/", {"username": "s", "password": "x"}).status_code, 302)

    # Closing an account keeps the money records
    def test_closing_account_keeps_bookings_and_payments(self):
        b = self.make(-5, -3, "CHECKED_OUT")
        Payment.objects.create(booking=b, receipt_number="R1", amount=200)
        self.member.email = "m@example.com"
        self.member.first_name = "Mia"
        self.member.set_password("pw-123456")
        self.member.save()
        self.client.force_login(self.member)  # the password change ended the old session
        self.client.post("/profile/delete/", {"confirm_password": "pw-123456"})
        self.member.refresh_from_db()
        self.assertFalse(self.member.is_active)
        self.assertEqual((self.member.email, self.member.first_name), ("", ""))
        self.assertTrue(self.member.username.startswith("closed_"))
        self.assertFalse(self.member.has_usable_password())
        self.assertTrue(Booking.objects.filter(pk=b.pk).exists())
        self.assertEqual(Payment.objects.get(booking=b).amount, 200)
        self.client.logout()
        self.assertFalse(self.client.login(username=self.member.username, password="pw-123456"))

    # Emails
    def test_emails_go_out_after_commit_and_failures_are_reported(self):
        b = self.make()
        self.member.email = "m@example.com"
        self.member.save()
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            self.pay(b)
        self.assertEqual(len(callbacks), 1)
        self.assertEqual(len(mail.outbox), 1)

    def test_reminder_is_marked_only_when_email_is_sent(self):
        self.member.email = "m@example.com"
        self.member.save()
        b = self.make(1, 3, "PAID")
        with override_settings(EMAIL_BACKEND="hotel.tests.BrokenBackend"):
            self.client.force_login(self.admin)
            self.client.post("/admin-panel/send-reminders/")
        b.refresh_from_db()
        self.assertFalse(b.reminder_sent)
        self.client.post("/admin-panel/send-reminders/")
        b.refresh_from_db()
        self.assertTrue(b.reminder_sent)
        self.assertEqual(len(mail.outbox), 1)
        self.client.post("/admin-panel/send-reminders/")
        self.assertEqual(len(mail.outbox), 1)


from django.core.mail.backends.base import BaseEmailBackend  # noqa: E402


class BrokenBackend(BaseEmailBackend):
    def send_messages(self, messages):
        raise OSError("SMTP down")
