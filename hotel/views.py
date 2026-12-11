import base64
import csv
import re
import uuid
from datetime import date, timedelta
from decimal import Decimal
from io import BytesIO
from urllib.parse import quote_plus
import qrcode
import qrcode.image.svg
from django.conf import settings
from django.contrib import messages
import secrets
import time
from django.contrib.auth import login, logout, update_session_auth_hash
from .forms import CustomPasswordChangeForm
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import LoginView
from django.utils.crypto import constant_time_compare, salted_hmac
from django.contrib.auth.models import User
from django.contrib.auth.validators import UnicodeUsernameValidator
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.db.models.deletion import ProtectedError
import json
from django.db.models import Count, Q, Sum
from django.db.models.functions import Coalesce
from django.core.files.base import ContentFile
from django.http import HttpResponse
from django.shortcuts import render, redirect, get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST
from . import emails, services, throttle
from .permissions import has_cap, staff_required
from .emails import read_token, send_verification_email
from .images import MAX_AVATAR_BYTES, safe_avatar, safe_room_photo
from .forms import (
    RegisterForm, ProfileForm, BookingForm, PaymentForm,
    RoomForm, RoomTypeForm, ReviewForm, BlockedDateForm, PromoCodeForm, StaffCreateForm, StaffEditForm,
    ForgotPasswordForm, ResetPasswordOTPForm, stay_date_errors
)
from .models import (
    LoyaltyAccount, LoyaltyTransaction, Room, RoomImage, RoomType,
    Booking, PromoCode, Payment, BlockedDate, Review, StaffProfile, StaffActivityLog
)


def csv_safe(value):
    """Stop spreadsheets from running a cell as a formula (=, +, -, @ at the start)."""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def log_staff_action(user, action, target="", details=""):
    StaffActivityLog.objects.create(actor=user, action=action, target=target, details=details)


def get_map_context():
    address = getattr(settings, "HOTEL_ADDRESS", "Kuala Lumpur, Malaysia")
    lat = getattr(settings, "HOTEL_LAT", 3.1466)
    lng = getattr(settings, "HOTEL_LNG", 101.7113)
    name = getattr(settings, "HOTEL_NAME", "BOMBOM HOTEL")
    query = quote_plus(f"{name}, {address}")
    return {
        "hotel_name": name,
        "hotel_address": address,
        "hotel_lat": lat,
        "hotel_lng": lng,
        "google_maps_embed_url": f"https://maps.google.com/maps?q={lat},{lng}&z=15&output=embed",
        "google_maps_link": f"https://www.google.com/maps/search/?api=1&query={query}",
        "google_maps_directions": f"https://www.google.com/maps/dir/?api=1&destination={lat},{lng}",
    }


def home(request):
    ctx = {
        "room_types": RoomType.objects.all(),
        "rooms": Room.objects.filter(is_active=True).select_related("room_type")[:6],
    }
    ctx.update(get_map_context())
    return render(request, "hotel/home.html", ctx)


def register(request):
    if request.method == "POST":
        form = RegisterForm(request.POST)
        if form.is_valid():
            user = form.save()
            LoyaltyAccount.objects.get_or_create(user=user)
            login(request, user)
            messages.success(request, "Your account has been created.")
            return redirect("home")
    else:
        form = RegisterForm()
    return render(request, "registration/register.html", {"form": form})


def _handle_avatar_post(request, loyalty):
    cropped_data = request.POST.get("cropped_avatar", "").strip()
    upload = request.FILES.get("avatar_file")
    if not cropped_data and not upload:
        return False
    try:
        if upload:
            if upload.size > MAX_AVATAR_BYTES:
                raise ValueError("Image must be 2 MB or smaller.")
            raw = upload.read()
        else:
            header, sep, encoded = cropped_data.partition(";base64,")
            if not sep or not header.startswith("data:image/"):
                raise ValueError("Invalid image data.")
            raw = base64.b64decode(encoded, validate=True)
        image = safe_avatar(raw)
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        loyalty.avatar.save(f"avatar_{request.user.pk}_{uuid.uuid4().hex[:8]}.png", image, save=True)
        messages.success(request, "Your avatar has been updated.")
    return True


@login_required
def profile(request):
    loyalty, _ = LoyaltyAccount.objects.get_or_create(user=request.user)
    if request.method == "POST" and _handle_avatar_post(request, loyalty):
        return redirect("profile")

    txs = LoyaltyTransaction.objects.filter(user=request.user).select_related("booking__room")
    earned_total = txs.filter(tx_type="EARN").aggregate(s=Sum("points"))["s"] or 0
    redeemed_total = txs.filter(tx_type="REDEEM").aggregate(s=Sum("points"))["s"] or 0
    recent_earned_bookings = Booking.objects.filter(
        member=request.user, points_awarded=True
    ).select_related("room").order_by("-created_at")[:5]

    if loyalty.level == 1:
        progress_pct = min(100, max(int(loyalty.lifetime_bookings * 100 / 3), int(loyalty.lifetime_points * 100 / 500)))
    elif loyalty.level == 2:
        progress_pct = min(100, max(int(loyalty.lifetime_bookings * 100 / 6), int(loyalty.lifetime_points * 100 / 1500)))
    else:
        progress_pct = 100

    today = timezone.localdate()
    active_promos = PromoCode.objects.filter(active=True).filter(
        Q(expiry_date__isnull=True) | Q(expiry_date__gte=today)
    ).order_by("code")
    used_promo_ids = set(
        Booking.objects.filter(member=request.user, promo_code__isnull=False)
        .exclude(status="CANCELLED")
        .values_list("promo_code_id", flat=True)
    )
    member_coupons = [{"promo": p, "is_used": p.id in used_promo_ids} for p in active_promos]

    return render(request, "hotel/profile.html", {
        "loyalty": loyalty,
        "earned_total": earned_total,
        "redeemed_total": redeemed_total,
        "progress_pct": progress_pct,
        "transactions": txs[:20],
        "recent_earned_bookings": recent_earned_bookings,
        "booking_count": Booking.objects.filter(member=request.user).count(),
        "review_count": Review.objects.filter(member=request.user).count(),
        "member_coupons": member_coupons,
    })


@login_required
@require_POST
def send_verification(request):
    loyalty, _ = LoyaltyAccount.objects.get_or_create(user=request.user)
    key = f"verify-email:{request.user.pk}:{request.user.email.lower()}"
    if not request.user.email:
        messages.error(request, "Add an email address first.")
    elif loyalty.email_verified:
        messages.info(request, "Your email is already verified.")
    elif not cache.add(key, True, 60):
        messages.warning(request, "Please wait a minute before requesting another email.")
    else:
        try:
            send_verification_email(request, request.user)
        except OSError:  # includes SMTP errors
            cache.delete(key)
            messages.error(request, "The email could not be sent. Please try again later.")
        else:
            if not getattr(settings, "BREVO_API_KEY", "") and settings.EMAIL_BACKEND.endswith("console.EmailBackend"):
                messages.info(request, "Development mode: the verification link was printed in the server terminal.")
            else:
                messages.success(request, f"Verification email sent to {request.user.email}.")
    return redirect("edit_profile")


@login_required
def verify_email(request, token):
    data = read_token(token)
    if not data or data["uid"] != request.user.pk or data["email"] != request.user.email.lower():
        messages.error(request, "This verification link is invalid, expired, or for another account.")
    else:
        loyalty, _ = LoyaltyAccount.objects.get_or_create(user=request.user)
        loyalty.verified_email = data["email"]
        loyalty.save(update_fields=["verified_email"])
        messages.success(request, "Your email address is verified.")
    return redirect("edit_profile")


def is_valid(validator, value):
    try:
        validator(value)
    except ValidationError:
        return False
    return True


@login_required
def edit_profile(request):
    loyalty, _ = LoyaltyAccount.objects.get_or_create(user=request.user)
    if request.method == "POST":
        if _handle_avatar_post(request, loyalty):
            return redirect("edit_profile")

        field = request.POST.get("field", "").strip()
        val = request.POST.get("value", "").strip()

        if field == "first_name":
            if not val:
                messages.error(request, "Name cannot be empty.")
            else:
                request.user.first_name = val[:150]
                request.user.save(update_fields=["first_name"])
                messages.success(request, "Name updated.")
        elif field == "username":
            if not val:
                messages.error(request, "Display name (username) cannot be empty.")
            elif len(val) > 150 or not is_valid(UnicodeUsernameValidator(), val):
                messages.error(request, "Username may only contain letters, numbers and @ . + - _ (max 150).")
            elif User.objects.filter(username__iexact=val).exclude(pk=request.user.pk).exists():
                messages.error(request, "This username is already taken.")
            else:
                request.user.username = val
                request.user.save(update_fields=["username"])
                messages.success(request, "Display name updated.")
        elif field == "email":
            if len(val) > 254 or not is_valid(validate_email, val):
                messages.error(request, "Please enter a valid email address.")
            elif User.objects.filter(email__iexact=val).exclude(pk=request.user.pk).exists():
                messages.error(request, "This email address is already in use.")
            else:
                request.user.email = val.lower()
                request.user.save(update_fields=["email"])
                messages.success(request, "Email address updated.")
        elif field == "phone":
            import re
            if not val:
                loyalty.phone = ""
                loyalty.save(update_fields=["phone"])
                messages.success(request, "Phone number cleared.")
            else:
                digits = re.sub(r"\D", "", val)
                if not re.fullmatch(r"[0-9+\-\s()]+", val) or not (8 <= len(digits) <= 15):
                    messages.error(request, "Please enter a valid phone number (8–15 digits, e.g. +60 12-345 6789).")
                else:
                    loyalty.phone = val[:30]
                    loyalty.save(update_fields=["phone"])
                    messages.success(request, "Phone number updated.")
        elif field == "date_of_birth":
            if not val:
                loyalty.date_of_birth = None
                loyalty.save(update_fields=["date_of_birth"])
                messages.success(request, "Date of birth cleared.")
            else:
                try:
                    loyalty.date_of_birth = date.fromisoformat(val)
                    loyalty.save(update_fields=["date_of_birth"])
                    messages.success(request, "Date of birth updated.")
                except ValueError:
                    messages.error(request, "Invalid date format.")
        elif field == "nationality":
            loyalty.nationality = val[:80]
            loyalty.save(update_fields=["nationality"])
            messages.success(request, "Nationality updated.")
        elif field == "gender":
            if val in ("", "MALE", "FEMALE", "OTHER"):
                loyalty.gender = val
                loyalty.save(update_fields=["gender"])
                messages.success(request, "Gender updated.")
        elif field == "address":
            loyalty.address = val[:255]
            loyalty.save(update_fields=["address"])
            messages.success(request, "Address updated.")
        return redirect("edit_profile")

    return render(request, "hotel/edit_profile.html", {"loyalty": loyalty})


def is_small_int(value):
    return value.isdecimal() and len(value) <= 6


def parse_price(value):
    try:
        price = Decimal(value)
    except ArithmeticError:
        return None
    return price if price.is_finite() and 0 <= price <= 1_000_000 else None


def rooms(request):
    qs = Room.objects.filter(is_active=True).select_related("room_type").prefetch_related("reviews", "gallery").annotate(display_price=Coalesce("custom_price", "room_type__price"))
    q = request.GET.get("q", "").strip()
    type_id = request.GET.get("type", "").strip()
    min_price = request.GET.get("min_price", "").strip()
    max_price = request.GET.get("max_price", "").strip()
    capacity = request.GET.get("capacity", "").strip()
    sort = request.GET.get("sort", "price_asc").strip()
    check_in_str = request.GET.get("check_in", "").strip()
    check_out_str = request.GET.get("check_out", "").strip()
    availability_note = ""

    services.expire_pending_bookings()
    if q:
        qs = qs.filter(Q(number__icontains=q) | Q(room_type__name__icontains=q))
    if is_small_int(type_id):
        qs = qs.filter(room_type_id=int(type_id))
    if parse_price(min_price) is not None:
        qs = qs.filter(display_price__gte=parse_price(min_price))
    if parse_price(max_price) is not None:
        qs = qs.filter(display_price__lte=parse_price(max_price))
    if is_small_int(capacity):
        qs = qs.filter(room_type__capacity__gte=int(capacity))
    selected_stars = [s for s in request.GET.getlist("stars") if is_small_int(s)]
    if selected_stars:
        star_ints = {int(s) for s in selected_stars}
        matched_ids = [r.pk for r in qs.prefetch_related("reviews") if r.display_stars in star_ints]
        qs = qs.filter(pk__in=matched_ids)
    selected_amenities = [a.strip() for a in request.GET.getlist("amenities") if a.strip()]
    for am in selected_amenities:
        qs = qs.filter(Q(amenities__icontains=am) | Q(room_type__amenities__icontains=am))

    if not check_in_str and not check_out_str:
        ci = timezone.localdate()
        co = ci + timedelta(days=1)
        check_in_str = ci.isoformat()
        check_out_str = co.isoformat()

    ci = co = None
    try:
        ci = date.fromisoformat(check_in_str)
        co = date.fromisoformat(check_out_str)
    except ValueError:
        pass

    if not check_in_str or not check_out_str:
        availability_note = "Please select both a check-in and a check-out date."
    elif ci is None or co is None:
        availability_note = "Invalid date format."
    elif errors := stay_date_errors(ci, co):
        availability_note = " ".join(message for _, message in errors)
    elif BlockedDate.objects.filter(date__gte=ci, date__lt=co).exists():
        availability_note = "Selected dates include a blocked hotel date. No rooms available."
    else:
        availability_note = ""

    date_error = ""
    if availability_note:
        date_error = availability_note
        availability_note = ""
        qs = qs.none()  # never show rooms as available for dates that cannot be booked
    else:
        qs = qs.exclude(pk__in=Booking.objects.overlapping(ci, co).values("room_id"))
        availability_note = f"Showing {qs.count()} available room(s) from {ci} to {co}."

    if sort == "price_desc":
        qs = qs.order_by("-display_price", "number")
    else:
        qs = qs.order_by("display_price", "number")

    ctx = {
        "rooms": qs,
        "room_types": RoomType.objects.all(),
        "q": q,
        "type_id": type_id,
        "min_price": min_price,
        "max_price": max_price,
        "capacity": capacity,
        "selected_stars": selected_stars,
        "selected_amenities": selected_amenities,
        "amenity_options": [name for name, _ in Room.AMENITY_CHOICES],
        "sort": sort,
        "check_in": check_in_str,
        "check_out": check_out_str,
        "availability_note": availability_note,
        "date_error": date_error,
    }
    ctx.update(get_map_context())
    return render(request, "hotel/rooms.html", ctx)


@login_required
def book_room(request, room_id):
    if request.user.is_staff:
        messages.warning(request, "Admin accounts cannot reserve rooms.")
        return redirect("admin_dashboard")
    room = get_object_or_404(
        Room.objects.select_related("room_type").prefetch_related("reviews__member"),
        pk=room_id, is_active=True,
    )
    services.expire_pending_bookings()
    loyalty, _ = LoyaltyAccount.objects.get_or_create(user=request.user)
    reviewable_bookings = Booking.objects.filter(
        member=request.user, room=room, status="CHECKED_OUT", review__isnull=True
    ).order_by("-check_out")

    if request.method == "POST":
        with transaction.atomic():
            # Lock first, then validate, so two requests cannot both pass the checks.
            Room.objects.select_for_update().get(pk=room.pk)
            loyalty = LoyaltyAccount.objects.select_for_update().get(pk=loyalty.pk)
            form = BookingForm(request.POST, room=room, loyalty_points=loyalty.points)
            if form.is_valid() and Booking.objects.filter(
                member=request.user, status="PENDING"
            ).count() >= settings.MAX_PENDING_BOOKINGS:
                form.add_error(None, f"You already have {settings.MAX_PENDING_BOOKINGS} unpaid bookings. Pay or cancel one first.")
            if form.is_valid():
                promo = None
                discount = Decimal("0.00")
                code = form.cleaned_data["promo_code"].strip().upper()
                check_in = form.cleaned_data["check_in"]
                check_out = form.cleaned_data["check_out"]
                nights = (check_out - check_in).days
                subtotal = room.effective_price * nights

                if code:
                    promo = PromoCode.objects.filter(code__iexact=code, active=True).first()
                    if not promo or (promo.expiry_date and promo.expiry_date < timezone.localdate()):
                        form.add_error("promo_code", "Invalid, inactive or expired promo code.")
                    elif Booking.objects.filter(member=request.user, promo_code=promo).exclude(status="CANCELLED").exists():
                        form.add_error("promo_code", "You have already used this promo code.")
                    else:
                        discount = promo.calculate_discount(subtotal)

                points_used = 0
                points_discount = Decimal("0.00")
                requested_pts = int(form.cleaned_data.get("redeem_points") or 0)
                if not form.errors and requested_pts in (100, 200, 300) and loyalty.points >= requested_pts and loyalty.points >= 100:
                    remaining = max(Decimal("0.00"), subtotal - discount)
                    max_pts_for_total = int(remaining * 10)
                    points_used = min(requested_pts, loyalty.points, 300, max_pts_for_total)
                    points_discount = (Decimal(points_used) / Decimal("10")).quantize(Decimal("0.01"))

                if not form.errors:
                    if points_used > 0:
                        loyalty.points -= points_used
                        loyalty.save(update_fields=["points"])
                    booking = Booking.objects.create(
                        member=request.user,
                        room=room,
                        check_in=check_in,
                        check_out=check_out,
                        guests=form.cleaned_data["guests"],
                        nightly_rate=room.effective_price,
                        discount=discount,
                        points_redeemed=points_used,
                        points_discount=points_discount,
                        promo_code=promo,
                    )
                    if points_used > 0:
                        LoyaltyTransaction.objects.create(
                            user=request.user,
                            tx_type="REDEEM",
                            points=points_used,
                            booking=booking,
                            description=f"Redeemed on Booking #{booking.pk} (Room {room.number})",
                        )
                    messages.success(request, f"Room reserved. Please pay within {settings.PENDING_HOLD_MINUTES} minutes.")
                    return redirect("booking_detail", booking_id=booking.pk)
    else:
        ci_param = request.GET.get("check_in", "").strip()
        co_param = request.GET.get("check_out", "").strip()
        initial_ci = timezone.localdate()
        initial_co = initial_ci + timedelta(days=1)
        try:
            if ci_param and co_param:
                initial_ci = date.fromisoformat(ci_param)
                initial_co = date.fromisoformat(co_param)
        except ValueError:
            pass
        form = BookingForm(
            initial={"check_in": initial_ci, "check_out": initial_co, "guests": 1, "redeem_points": 0},
            room=room,
            loyalty_points=loyalty.points,
        )

    ctx = {
        "form": form,
        "room": room,
        "loyalty": loyalty,
        "reviews": room.reviews.all(),
        "upcoming_bookings": Booking.objects.filter(
            room=room, status__in=Booking.ACTIVE_STATUSES, check_out__gte=timezone.localdate()
        ).order_by("check_in"),
        "reviewable_bookings": reviewable_bookings,
    }
    ctx.update(get_map_context())
    return render(request, "hotel/book.html", ctx)


@login_required
def add_review(request, booking_id):
    booking = get_object_or_404(Booking.objects.select_related("room"), pk=booking_id, member=request.user)
    if request.method == "POST":
        form = ReviewForm(request.POST)
        if booking.status != "CHECKED_OUT":
            messages.error(request, "You can only submit a rating & review after checking out.")
        elif not form.is_valid():
            messages.error(request, "Please choose a rating from 1 to 5.")
        else:
            _, created = Review.objects.get_or_create(
                booking=booking,
                defaults={
                    "room": booking.room,
                    "member": request.user,
                    "rating": int(form.cleaned_data["rating"]),
                    "comment": form.cleaned_data["comment"],
                },
            )
            if created:
                messages.success(request, "Thank you! Your review has been posted.")
            else:
                messages.warning(request, "This booking already has a review.")
    return redirect("booking_detail", booking_id=booking.pk)


@login_required
def booking_detail(request, booking_id):
    services.expire_pending_bookings()
    booking = get_object_or_404(Booking.objects.select_related("room__room_type", "member"), pk=booking_id)
    if booking.member != request.user and not request.user.is_staff:
        return redirect("my_bookings")
    payment = getattr(booking, "payment", None)
    existing_review = getattr(booking, "review", None)
    can_review = (booking.member == request.user and booking.status == "CHECKED_OUT" and existing_review is None)
    refund_pct, refund_amt, refund_rule = booking.cancellation_refund_info()
    ctx = {
        "booking": booking,
        "refund_pct": refund_pct,
        "refund_amt": refund_amt,
        "refund_rule": refund_rule,
        "payment": payment,
        "guest_loyalty": getattr(booking.member, "loyalty", None),
        "existing_review": existing_review,
        "can_review": can_review,
        "review_form": ReviewForm(),
    }
    ctx.update(get_map_context())
    return render(request, "hotel/booking_detail.html", ctx)


@login_required
def booking_qr(request, booking_id):
    services.expire_pending_bookings()
    booking = get_object_or_404(Booking.objects.select_related("room", "member"), pk=booking_id)
    if booking.member != request.user and not request.user.is_staff:
        return HttpResponse(status=403)
    payload = chr(10).join([
        "BOMBOM HOTEL CONFIRMATION",
        f"Booking: #{booking.pk}",
        f"Guest: {booking.member.username}",
        f"Room: {booking.room.number}",
        f"Dates: {booking.check_in} to {booking.check_out}",
        f"Status: {booking.status}",
    ])
    img = qrcode.make(payload, image_factory=qrcode.image.svg.SvgPathImage)
    buf = BytesIO()
    img.save(buf)
    return HttpResponse(buf.getvalue(), content_type="image/svg+xml")


@login_required
def my_bookings(request):
    services.expire_pending_bookings()
    services.expire_pending_bookings()
    bookings = Booking.objects.filter(member=request.user).select_related("room__room_type").order_by("-created_at")
    return render(request, "hotel/my_bookings.html", {"bookings": bookings})


@login_required
def cancel_booking(request, booking_id):
    if has_cap(request.user, "bookings"):
        booking = get_object_or_404(Booking, pk=booking_id)
    else:
        booking = get_object_or_404(Booking, pk=booking_id, member=request.user)
    if request.method == "POST":
        try:
            services.cancel_booking(booking.pk, only_from=("PENDING", "PAID"))
        except services.BookingError as exc:
            messages.warning(request, str(exc))
        else:
            messages.success(request, f"Booking #{booking.pk} has been cancelled.")
    return redirect("booking_detail", booking_id=booking.pk)


@login_required
def pay_booking(request, booking_id):
    services.expire_pending_bookings()
    booking = get_object_or_404(Booking.objects.select_related("room__room_type"), pk=booking_id, member=request.user)
    if booking.status != "PENDING":
        messages.warning(request, "This booking is not awaiting payment.")
        return redirect("booking_detail", booking_id=booking.pk)

    if request.method == "POST":
        form = PaymentForm(request.POST)
        if form.is_valid():
            method = form.cleaned_data["payment_method"]
            digits = "".join(ch for ch in form.cleaned_data.get("card_number", "") if ch.isdigit())
            try:
                booking = services.pay_booking(
                    booking.pk,
                    method,
                    card_last4=digits[-4:] if method == "CARD" else "",
                    billing_country=form.cleaned_data["billing_country"],
                )
            except services.BookingError as exc:
                messages.error(request, str(exc))
            else:
                messages.success(
                    request,
                    f"Sandbox payment successful! Receipt: {booking.payment.receipt_number} · "
                    f"You will earn {booking.points_to_earn} Loyalty Points after check-out."
                )
            return redirect("booking_detail", booking_id=booking.pk)
    else:
        form = PaymentForm(initial={"email": request.user.email, "card_name": request.user.first_name})

    return render(request, "hotel/pay.html", {
        "booking": booking,
        "form": form,
        "stripe_enabled": bool(getattr(settings, "STRIPE_SECRET_KEY", "")),
    })


def can_modify_staff(actor, target):
    """Only a superuser may change a superuser account."""
    if target.is_superuser and not actor.is_superuser:
        return False
    return True


def is_administrator(user):
    if not user.is_authenticated or not user.is_staff:
        return False
    if user.is_superuser:
        return True
    sp = getattr(user, "staff_profile", None)
    return bool(sp and sp.role == "ADMIN")


MAX_GALLERY_PER_UPLOAD = 10
MAX_GALLERY_PER_ROOM = 30


def _save_gallery(request, room):
    """Validate and store uploaded gallery photos. Bad files are skipped with a message."""
    files = request.FILES.getlist("gallery_images")
    room_has = room.gallery.count()
    saved = 0
    for upload in files[:MAX_GALLERY_PER_UPLOAD]:
        if room_has + saved >= MAX_GALLERY_PER_ROOM:
            messages.warning(request, f"A room can have at most {MAX_GALLERY_PER_ROOM} gallery photos.")
            break
        try:
            photo = safe_room_photo(upload)
        except ValueError as exc:
            messages.error(request, f"{upload.name}: {exc}")
            continue
        RoomImage.objects.create(room=room, image=ContentFile(photo.read(), name=f"gallery_{uuid.uuid4().hex}.jpg"))
        saved += 1
    if len(files) > MAX_GALLERY_PER_UPLOAD:
        messages.warning(request, f"Only the first {MAX_GALLERY_PER_UPLOAD} photos were used.")


def _save_cropped_room_image(request, room):
    cropped = request.POST.get("cropped_room_image", "").strip()
    if not cropped:
        return
    header, sep, encoded = cropped.partition(";base64,")
    if not sep or not header.startswith("data:image/"):
        return
    try:
        raw = base64.b64decode(encoded, validate=True)
        from io import BytesIO
        from PIL import Image
        from django.core.files.base import ContentFile
        with Image.open(BytesIO(raw)) as im:
            im = im.convert("RGB")
            out = BytesIO()
            im.save(out, format="JPEG", quality=90)
        room.image.save(f"room_{room.pk}_{uuid.uuid4().hex[:8]}.jpg", ContentFile(out.getvalue()), save=True)
    except Exception:
        messages.error(request, "Could not process the cropped room image.")


@staff_required("dashboard")
def admin_dashboard(request):
    services.expire_pending_bookings()
    services.expire_pending_bookings()
    status_filter = request.GET.get("status", "").strip()
    q = request.GET.get("q", "").strip()

    all_bookings = Booking.objects.select_related("member", "room", "room__room_type").order_by("-created_at")
    filtered = all_bookings
    if status_filter:
        filtered = filtered.filter(status=status_filter)
    if q:
        filtered = filtered.filter(Q(member__username__icontains=q) | Q(room__number__icontains=q))

    today = timezone.localdate()
    paid_bookings = Booking.objects.filter(status__in=["PAID", "CHECKED_IN", "CHECKED_OUT"])
    revenue_by_type = []
    for rt in RoomType.objects.all():
        rt_bookings = paid_bookings.filter(room__room_type=rt)
        revenue_by_type.append({
            "name": rt.name,
            "count": rt_bookings.count(),
            "revenue": sum((b.total for b in rt_bookings), Decimal("0.00")),
        })

    active_rooms = Room.objects.filter(is_active=True).count()
    occupied_today = Booking.objects.overlapping(today, today + timedelta(days=1)).values("room_id").distinct().count()
    occupancy_rate = round((occupied_today / active_rooms) * 100, 1) if active_rooms else 0

    popular_row = (
        Booking.objects.exclude(status="CANCELLED")
        .values("room__room_type__name")
        .annotate(cnt=Count("id"))
        .order_by("-cnt")
        .first()
    )
    popular_room_type = popular_row["room__room_type__name"] if popular_row else "N/A"

    monthly_new_members = User.objects.filter(
        is_staff=False, date_joined__year=today.year, date_joined__month=today.month
    ).count()

    month_labels, month_values = [], []
    y, m = today.year, today.month
    months_list = []
    for _ in range(6):
        months_list.append((y, m))
        m -= 1
        if m == 0:
            m = 12
            y -= 1
    for yr, mo in reversed(months_list):
        month_labels.append(f"{yr}-{mo:02d}")
        m_bookings = paid_bookings.filter(created_at__year=yr, created_at__month=mo)
        month_values.append(float(sum((b.total for b in m_bookings), Decimal("0.00"))))

    status_labels = [label for _, label in Booking.STATUS_CHOICES]
    status_counts = [Booking.objects.filter(status=code).count() for code, _ in Booking.STATUS_CHOICES]

    context = {
        "booking_count": Booking.objects.count(),
        "pending_count": Booking.objects.filter(status="PENDING").count(),
        "checked_in_count": Booking.objects.filter(status="CHECKED_IN").count(),
        "checked_out_count": Booking.objects.filter(status="CHECKED_OUT").count(),
        "available_today": max(0, active_rooms - occupied_today),
        "overall_rating": round(sum(r.rating for r in Review.objects.all()) / Review.objects.count(), 1) if Review.objects.exists() else None,
        "cancelled_count": Booking.objects.filter(status="CANCELLED").count(),
        "revenue": sum((b.total for b in paid_bookings), Decimal("0.00")),
        "member_count": User.objects.filter(is_staff=False).count(),
        "room_count": Room.objects.count(),
        "review_count": Review.objects.count(),
        "occupancy_rate": occupancy_rate,
        "occupied_today": occupied_today,
        "active_rooms": active_rooms,
        "popular_room_type": popular_room_type,
        "monthly_new_members": monthly_new_members,
        "month_labels_json": json.dumps(month_labels),
        "month_values_json": json.dumps(month_values),
        "status_labels_json": json.dumps(status_labels),
        "status_counts_json": json.dumps(status_counts),
        "arrivals": sorted(
            Booking.objects.filter(check_in=today, status="PAID").select_related("member", "room"),
            key=lambda b: (-b.member_level, b.pk),
        ),
        "recent_activities": StaffActivityLog.objects.select_related("actor")[:8],
        "revenue_by_type": revenue_by_type,
        "latest": filtered[:30],
        "status_choices": Booking.STATUS_CHOICES,
        "status_filter": status_filter,
        "q": q,
    }
    return render(request, "hotel/admin_dashboard.html", context)


@staff_required("rooms_view")
def manage_rooms(request):
    q = request.GET.get("q", "").strip()
    type_id = request.GET.get("type", "").strip()
    status_filter = request.GET.get("status", "active").strip()
    qs = Room.objects.select_related("room_type").prefetch_related("gallery").all()
    if status_filter == "active":
        qs = qs.filter(is_active=True)
    elif status_filter == "inactive":
        qs = qs.filter(is_active=False)
    if q:
        qs = qs.filter(Q(number__icontains=q) | Q(room_type__name__icontains=q) | Q(description__icontains=q))
    if is_small_int(type_id):
        qs = qs.filter(room_type_id=int(type_id))
    return render(request, "hotel/manage_rooms.html", {
        "rooms": qs,
        "room_types": RoomType.objects.all(),
        "q": q,
        "type_id": type_id,
        "status_filter": status_filter,
    })


@staff_required("rooms_edit")
@require_POST
def restore_room(request, room_id):
    room = get_object_or_404(Room, pk=room_id)
    room.is_active = True
    room.save(update_fields=["is_active"])
    log_staff_action(request.user, "Restored Room", f"Room {room.number}", "Room reactivated")
    messages.success(request, f"Room {room.number} has been reactivated.")
    return redirect("manage_rooms")


@staff_required("rooms_edit")
def add_room(request):
    form = RoomForm(request.POST or None, request.FILES or None)
    if form.is_valid():
        room = form.save()
        _save_cropped_room_image(request, room)
        _save_gallery(request, room)
        log_staff_action(request.user, "Added Room", f"Room {room.number}", room.room_type.name)
        messages.success(request, "Room saved.")
        return redirect("manage_rooms")
    return render(request, "hotel/room_form.html", {"form": form, "title": "Add Room", "room_amenity_choices": Room.AMENITY_CHOICES})


@staff_required("rooms_edit")
def edit_room(request, room_id):
    room = get_object_or_404(Room.objects.prefetch_related("gallery"), pk=room_id)
    form = RoomForm(request.POST or None, request.FILES or None, instance=room)
    if form.is_valid():
        form.save()
        _save_cropped_room_image(request, room)
        _save_gallery(request, room)
        log_staff_action(request.user, "Updated Room", f"Room {room.number}")
        messages.success(request, f"Room {room.number} updated.")
        return redirect("edit_room", room_id=room.pk)
    return render(request, "hotel/room_form.html", {"form": form, "room": room, "title": f"Edit Room {room.number}", "room_amenity_choices": Room.AMENITY_CHOICES})


@staff_required("rooms_edit")
def delete_room_image(request, image_id):
    gi = get_object_or_404(RoomImage, pk=image_id)
    room_id = gi.room_id
    if request.method == "POST":
        try:
            gi.image.delete(save=False)
        except Exception:
            pass
        gi.delete()
        messages.success(request, "Gallery photo removed.")
    return redirect("edit_room", room_id=room_id)


@staff_required("promos")
def manage_promos(request):
    form = PromoCodeForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        promo = form.save()
        log_staff_action(request.user, "Added Promo Code", promo.code)
        messages.success(request, "Promo code added.")
        return redirect("manage_promos")
    return render(request, "hotel/manage_promos.html", {
        "promos": PromoCode.objects.all().order_by("-id"),
        "form": form,
    })


@staff_required("bookings")
def admin_booking(request, booking_id):
    booking = get_object_or_404(Booking, pk=booking_id)
    if request.method == "POST":
        new_status = request.POST.get("status", booking.status)
        try:
            services.change_status(booking.pk, new_status)
        except services.BookingError as exc:
            messages.error(request, str(exc))
        else:
            booking.refresh_from_db()
            log_staff_action(request.user, "Updated Booking Status", f"Booking #{booking.pk}", f"Status -> {booking.get_status_display()}")
            messages.success(request, f"Booking #{booking.pk} updated to {booking.get_status_display()}.")
    if request.POST.get("next") == "admin_reservations":
        return redirect("admin_reservations")
    return redirect("admin_dashboard")


@staff_required("reports")
def admin_report(request):
    response = HttpResponse(content_type="text/csv")
    response["Content-Disposition"] = 'attachment; filename="bombom_hotel_bookings_report.csv"'
    writer = csv.writer(response)
    writer.writerow(["Booking ID", "Member", "Room", "Check-in", "Check-out", "Guests", "Total (RM)", "Status", "Receipt"])
    for b in Booking.objects.select_related("member", "room", "payment").order_by("-created_at"):
        receipt = b.payment.receipt_number if hasattr(b, "payment") else "N/A"
        writer.writerow([b.pk, csv_safe(b.member.username), csv_safe(b.room.number), b.check_in, b.check_out,
                         b.guests, b.total, csv_safe(b.get_status_display()), csv_safe(receipt)])
    return response


@staff_required("staff_view")
def manage_staff(request):
    for su in User.objects.filter(is_staff=True).select_related("staff_profile"):
        StaffProfile.objects.get_or_create(
            user=su,
            defaults={"role": "ADMIN" if su.is_superuser else "RECEPTION"},
        )
    q = request.GET.get("q", "").strip()
    role_filter = request.GET.get("role", "").strip()
    status_filter = request.GET.get("status", "").strip()
    staff_users = User.objects.filter(is_staff=True).select_related("staff_profile").order_by("id")
    if q:
        staff_users = staff_users.filter(
            Q(username__icontains=q)
            | Q(first_name__icontains=q)
            | Q(email__icontains=q)
            | Q(staff_profile__department__icontains=q)
        )
    if role_filter:
        staff_users = staff_users.filter(staff_profile__role=role_filter)
    if status_filter == "active":
        staff_users = staff_users.filter(is_active=True)
    elif status_filter == "inactive":
        staff_users = staff_users.filter(is_active=False)
    logs = StaffActivityLog.objects.select_related("actor").order_by("-created_at")[:5]
    return render(request, "hotel/manage_staff.html", {
        "staff_users": staff_users,
        "logs": logs,
        "role_choices": StaffProfile.ROLE_CHOICES,
        "q": q,
        "role_filter": role_filter,
        "status_filter": status_filter,
        "can_manage_staff": is_administrator(request.user),
    })


@staff_required("staff_view")
def add_staff(request):
    if not is_administrator(request.user):
        messages.error(request, "Only Administrators can add staff or assign roles.")
        return redirect("manage_staff")
    form = StaffCreateForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        u = User.objects.create_user(
            username=form.cleaned_data["username"],
            email=form.cleaned_data["email"],
            password=form.cleaned_data["password"],
            first_name=form.cleaned_data["first_name"],
            is_staff=True,
        )
        StaffProfile.objects.create(
            user=u,
            role=form.cleaned_data["role"],
            department=form.cleaned_data["department"],
            phone=form.cleaned_data["phone"],
        )
        LoyaltyAccount.objects.get_or_create(user=u)
        log_staff_action(request.user, "Added Staff", u.username, f"Role: {form.cleaned_data['role']}")
        messages.success(request, f"Staff member {u.username} added.")
        return redirect("manage_staff")
    return render(request, "hotel/staff_form.html", {"form": form, "title": "Add New Staff"})


@staff_required("staff_view")
def edit_staff(request, user_id):
    if not is_administrator(request.user):
        messages.error(request, "Only Administrators can edit staff roles.")
        return redirect("manage_staff")
    staff_user = get_object_or_404(User, pk=user_id, is_staff=True)
    if not can_modify_staff(request.user, staff_user):
        messages.error(request, "Only a superuser can change a superuser account.")
        return redirect("manage_staff")
    sp, _ = StaffProfile.objects.get_or_create(user=staff_user)
    if request.method == "POST":
        form = StaffEditForm(request.POST)
        if form.is_valid():
            email = form.cleaned_data["email"].strip().lower()
            if User.objects.filter(email__iexact=email).exclude(pk=staff_user.pk).exists():
                form.add_error("email", "This email is already used by another user.")
            else:
                staff_user.first_name = form.cleaned_data["first_name"]
                staff_user.email = email
                if staff_user != request.user:
                    staff_user.is_active = form.cleaned_data["is_active"]
                staff_user.save()
                if staff_user != request.user:  # nobody changes their own role
                    sp.role = form.cleaned_data["role"]
                sp.department = form.cleaned_data["department"]
                sp.phone = form.cleaned_data["phone"]
                sp.save()
                log_staff_action(request.user, "Updated Staff", staff_user.username, f"Role: {sp.get_role_display()}")
                messages.success(request, f"Staff {staff_user.username} updated.")
                return redirect("manage_staff")
    else:
        form = StaffEditForm(initial={
            "first_name": staff_user.first_name,
            "email": staff_user.email,
            "role": sp.role,
            "department": sp.department,
            "phone": sp.phone,
            "is_active": staff_user.is_active,
        })
    return render(request, "hotel/staff_form.html", {"form": form, "staff_user": staff_user, "title": f"Edit Staff: {staff_user.username}"})


@staff_required("staff_view")
def toggle_staff(request, user_id):
    if not is_administrator(request.user):
        messages.error(request, "Only Administrators can activate or deactivate staff.")
        return redirect("manage_staff")
    staff_user = get_object_or_404(User, pk=user_id, is_staff=True)
    if not can_modify_staff(request.user, staff_user):
        messages.error(request, "Only a superuser can change a superuser account.")
        return redirect("manage_staff")
    if request.method == "POST":
        if staff_user == request.user:
            messages.warning(request, "You cannot deactivate your own account.")
        else:
            staff_user.is_active = not staff_user.is_active
            staff_user.save(update_fields=["is_active"])
            state = "Activated" if staff_user.is_active else "Deactivated"
            log_staff_action(request.user, f"{state} Staff", staff_user.username)
            messages.success(request, f"Staff {staff_user.username} {state.lower()}.")
    return redirect("manage_staff")


@staff_required("staff_view")
def delete_staff(request, user_id):
    if not is_administrator(request.user):
        messages.error(request, "Only Administrators can delete staff roles.")
        return redirect("manage_staff")
    staff_user = get_object_or_404(User, pk=user_id, is_staff=True)
    if not can_modify_staff(request.user, staff_user):
        messages.error(request, "Only a superuser can delete a superuser account.")
        return redirect("manage_staff")
    if request.method == "POST":
        if staff_user == request.user:
            messages.warning(request, "You cannot delete your own account here.")
        else:
            uname = staff_user.username
            staff_user.delete()
            log_staff_action(request.user, "Deleted Staff", uname)
            messages.success(request, f"Staff {uname} has been deleted.")
    return redirect("manage_staff")


@staff_required("reminders")
def admin_send_reminders(request):
    if request.method == "POST":
        tomorrow, sent, failed = services.send_due_reminders()
        log_staff_action(request.user, "Sent Check-in Reminders", f"{sent} email(s)", f"For {tomorrow}, {failed} failed")
        messages.success(request, f"Sent {sent} check-in reminder email(s) for tomorrow ({tomorrow}).")
        if failed:
            messages.warning(request, f"{failed} email(s) could not be sent. They stay unsent so you can try again.")
    return redirect("admin_dashboard")


@login_required
def delete_account(request):
    if request.method == "POST":
        if request.user.is_staff:
            messages.error(request, "Staff accounts are closed by an administrator from Staff Management.")
            return redirect("edit_profile")
        password = request.POST.get("confirm_password", "")
        if not request.user.check_password(password):
            messages.error(request, "Incorrect password. Account was not closed.")
            return redirect("edit_profile")

        active_stays = Booking.objects.filter(
            member=request.user, status__in=["PAID", "CHECKED_IN"]
        ).exists()
        if active_stays:
            messages.error(request, "You have paid or checked-in bookings. Please complete or cancel them before closing your account.")
            return redirect("edit_profile")

        for b in Booking.objects.filter(member=request.user, status="PENDING"):
            try:
                services.cancel_booking(b.pk, only_from=("PENDING",))
            except services.BookingError:
                pass

        # Bookings, payments and points history are financial records, so they are kept.
        # The account itself is emptied of personal data and can no longer sign in.
        user = request.user
        with transaction.atomic():
            loyalty = LoyaltyAccount.objects.filter(user=user).first()
            if loyalty:
                if loyalty.avatar:
                    try:
                        loyalty.avatar.delete(save=False)
                    except Exception:
                        pass
                loyalty.avatar = None
                loyalty.phone = loyalty.nationality = loyalty.gender = loyalty.address = ""
                loyalty.verified_email = ""
                loyalty.date_of_birth = None
                loyalty.save()
            user.username = f"closed_{user.pk}_{uuid.uuid4().hex[:6]}"
            user.email = ""
            user.first_name = user.last_name = ""
            user.is_active = False
            user.set_unusable_password()
            user.save()
        logout(request)
        messages.success(request, "Your account has been closed and your personal details removed.")
        return redirect("home")
    return redirect("edit_profile")


OTP_WINDOW = 15 * 60          # seconds
OTP_REQUESTS_PER_EMAIL = 3     # codes per window
OTP_REQUESTS_PER_IP = 10
OTP_GUESSES_PER_EMAIL = 5      # wrong codes per window, counted across all requested codes
LOGIN_FAILS_PER_NAME = 5
LOGIN_FAILS_PER_IP = 20


def _otp_hash(otp):
    return salted_hmac("hotel.password-reset-otp", otp).hexdigest()


def forgot_password(request):
    if request.method == "POST":
        form = ForgotPasswordForm(request.POST)
        if form.is_valid():
            email = form.cleaned_data["email"].strip().lower()
            ip = throttle.client_ip(request)
            over = (throttle.count(f"otp-req:email:{email}") >= OTP_REQUESTS_PER_EMAIL
                    or throttle.count(f"otp-req:ip:{ip}") >= OTP_REQUESTS_PER_IP)
            user = None if over else User.objects.filter(email__iexact=email, is_active=True).first()
            if not over:
                throttle.hit(f"otp-req:email:{email}", OTP_WINDOW)
                throttle.hit(f"otp-req:ip:{ip}", OTP_WINDOW)
            otp = f"{secrets.randbelow(1000000):06d}"
            # The same session data is stored whether or not the account exists, so the next page
            # looks identical either way. For an unknown email the code simply never matches.
            request.session["pwd_reset"] = {
                "uid": user.pk if user else None,
                "email": email,
                "otp_hash": _otp_hash(otp) if user else "",
                "expires": time.time() + 600,
            }
            if user:
                emails.send_password_reset_otp(user, otp)
            request.session["otp_popup"] = True
            return redirect("reset_password_otp")
    else:
        form = ForgotPasswordForm()
    return render(request, "registration/forgot_password.html", {"form": form})


def reset_password_otp(request):
    data = request.session.get("pwd_reset")
    if not data:
        messages.error(request, "Please request a password reset OTP first.")
        return redirect("forgot_password")

    guess_key = f"otp-guess:{data['email']}"
    if request.method == "POST":
        form = ResetPasswordOTPForm(request.POST)
        if time.time() > data.get("expires", 0):
            request.session.pop("pwd_reset", None)
            messages.error(request, "OTP has expired. Please request a new one.")
            return redirect("forgot_password")
        if throttle.count(guess_key) >= OTP_GUESSES_PER_EMAIL:
            request.session.pop("pwd_reset", None)
            messages.error(request, "Too many invalid OTP attempts. Please try again in 15 minutes.")
            return redirect("forgot_password")

        if form.is_valid():
            entered = form.cleaned_data["otp"].strip()
            if not data.get("otp_hash") or not constant_time_compare(_otp_hash(entered), data["otp_hash"]):
                # Counted per email in the cache, so asking for a new code does not reset it.
                throttle.hit(guess_key, OTP_WINDOW)
                form.add_error("otp", "Invalid OTP code. Please check and try again.")
            else:
                user = User.objects.filter(pk=data["uid"], is_active=True).first()
                if not user:
                    request.session.pop("pwd_reset", None)
                    messages.error(request, "Account not found.")
                    return redirect("forgot_password")
                if user.check_password(form.cleaned_data["new_password1"]):
                    form.add_error("new_password1", "New password must be different from your current password.")
                else:
                    user.set_password(form.cleaned_data["new_password1"])
                    user.save()
                    request.session.pop("pwd_reset", None)
                    cache.delete(guess_key)
                    messages.success(request, "Password reset successful! You can now sign in with your new password.")
                    return redirect("login")
    else:
        form = ResetPasswordOTPForm()
    otp_popup = request.session.pop("otp_popup", False)
    return render(request, "registration/reset_password_otp.html", {
        "form": form,
        "email": data.get("email"),
        "otp_popup": otp_popup,
    })


class ThrottledLoginView(LoginView):
    """Stops password guessing: too many failures for one name or one address pause sign-in."""

    def _keys(self, request):
        name = request.POST.get("username", "").strip().lower()[:150]
        return f"login-fail:name:{name}", f"login-fail:ip:{throttle.client_ip(request)}"

    def post(self, request, *args, **kwargs):
        name_key, ip_key = self._keys(request)
        if throttle.count(name_key) >= LOGIN_FAILS_PER_NAME or throttle.count(ip_key) >= LOGIN_FAILS_PER_IP:
            messages.error(request, "Too many failed sign-in attempts. Please wait 15 minutes and try again.")
            form = self.get_form_class()(request)
            return self.render_to_response(self.get_context_data(form=form), status=429)
        return super().post(request, *args, **kwargs)

    def form_invalid(self, form):
        for key in self._keys(self.request):
            throttle.hit(key, OTP_WINDOW)
        return super().form_invalid(form)

    def form_valid(self, form):
        cache.delete(self._keys(self.request)[0])
        return super().form_valid(form)


@staff_required("rooms_delete")
def delete_room(request, room_id):
    room = get_object_or_404(Room, pk=room_id)
    if request.method == "POST":
        num = room.number
        try:
            room.delete()
            log_staff_action(request.user, "Deleted Room", f"Room {num}")
            messages.success(request, f"Room {num} has been deleted.")
        except ProtectedError:
            room.is_active = False
            room.save(update_fields=["is_active"])
            log_staff_action(request.user, "Deactivated Room", f"Room {num}", "Has existing bookings")
            messages.warning(request, f"Room {num} has existing bookings and cannot be permanently deleted, so it was set to Inactive.")
    return redirect("manage_rooms")


@staff_required("room_types")
def manage_room_types(request):
    form = RoomTypeForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        rt = form.save()
        log_staff_action(request.user, "Added Room Type", rt.name)
        messages.success(request, f"Room type '{rt.name}' added.")
        return redirect("manage_room_types")
    return render(request, "hotel/manage_room_types.html", {
        "room_types": RoomType.objects.all().order_by("price"),
        "form": form,
    })


@staff_required("room_types")
def edit_room_type(request, type_id):
    rt = get_object_or_404(RoomType, pk=type_id)
    form = RoomTypeForm(request.POST or None, instance=rt)
    if request.method == "POST" and form.is_valid():
        form.save()
        log_staff_action(request.user, "Updated Room Type", rt.name)
        messages.success(request, f"Room type '{rt.name}' updated.")
        return redirect("manage_room_types")
    return render(request, "hotel/room_type_form.html", {"form": form, "room_type": rt})


@staff_required("room_types")
def delete_room_type(request, type_id):
    rt = get_object_or_404(RoomType, pk=type_id)
    if request.method == "POST":
        name = rt.name
        try:
            rt.delete()
            log_staff_action(request.user, "Deleted Room Type", name)
            messages.success(request, f"Room type '{name}' deleted.")
        except ProtectedError:
            messages.error(request, f"Cannot delete '{name}' because rooms are still assigned to it.")
    return redirect("manage_room_types")


@staff_required("promos")
def edit_promo(request, promo_id):
    promo = get_object_or_404(PromoCode, pk=promo_id)
    form = PromoCodeForm(request.POST or None, instance=promo)
    if request.method == "POST" and form.is_valid():
        form.save()
        log_staff_action(request.user, "Updated Promo Code", promo.code)
        messages.success(request, f"Promo code '{promo.code}' updated.")
        return redirect("manage_promos")
    return render(request, "hotel/promo_form.html", {"form": form, "promo": promo})


@staff_required("promos")
def toggle_promo(request, promo_id):
    promo = get_object_or_404(PromoCode, pk=promo_id)
    if request.method == "POST":
        promo.active = not promo.active
        promo.save(update_fields=["active"])
        state = "Activated" if promo.active else "Deactivated"
        log_staff_action(request.user, f"{state} Promo Code", promo.code)
        messages.success(request, f"Promo code '{promo.code}' {state.lower()}.")
    return redirect("manage_promos")


@staff_required("promos")
def delete_promo(request, promo_id):
    promo = get_object_or_404(PromoCode, pk=promo_id)
    if request.method == "POST":
        code = promo.code
        promo.delete()
        log_staff_action(request.user, "Deleted Promo Code", code)
        messages.success(request, f"Promo code '{code}' deleted.")
    return redirect("manage_promos")


@login_required
def delete_review(request, review_id):
    review = get_object_or_404(Review, pk=review_id)
    room_id = review.room_id
    if request.method == "POST":
        if review.member == request.user or has_cap(request.user, "reviews"):
            review.delete()
            if request.user.is_staff:
                log_staff_action(request.user, "Deleted Review", f"Review #{review_id}", f"Room #{room_id}")
            messages.success(request, "Review deleted.")
        else:
            messages.error(request, "You do not have permission to delete this review.")
    if request.POST.get("next") == "manage_reviews" or request.user.is_staff:
        return redirect("manage_reviews")
    return redirect("book_room", room_id=room_id)


@staff_required("bookings")
def room_calendar(request):
    services.expire_pending_bookings()
    start_str = request.GET.get("start", "").strip()
    today = timezone.localdate()
    try:
        start_date = date.fromisoformat(start_str) if start_str else today
    except ValueError:
        start_date = today

    days = [start_date + timedelta(days=i) for i in range(14)]
    end_date = days[-1] + timedelta(days=1)

    rooms_qs = Room.objects.filter(is_active=True).select_related("room_type").order_by("number")
    bookings = Booking.objects.overlapping(start_date, end_date).select_related("member", "room")
    blocked_set = set(BlockedDate.objects.filter(date__gte=start_date, date__lt=end_date).values_list("date", flat=True))

    booking_map = {}
    for b in bookings:
        cur = max(b.check_in, start_date)
        stop = min(b.check_out, end_date)
        while cur < stop:
            booking_map[(b.room_id, cur)] = b
            cur += timedelta(days=1)

    rows = []
    for r in rooms_qs:
        cells = []
        for d in days:
            b = booking_map.get((r.pk, d))
            cells.append({
                "date": d,
                "date_str": d.isoformat(),
                "booking": b,
                "blocked": d in blocked_set,
            })
        rows.append({"room": r, "cells": cells})

    return render(request, "hotel/room_calendar.html", {
        "days": days,
        "rows": rows,
        "start_date": start_date,
        "prev_start": (start_date - timedelta(days=7)).isoformat(),
        "next_start": (start_date + timedelta(days=7)).isoformat(),
        "members": User.objects.filter(is_staff=False, is_active=True).order_by("username"),
    })


@staff_required("bookings")
def calendar_quick_action(request):
    if request.method == "POST":
        action_type = request.POST.get("action_type", "")
        date_str = request.POST.get("target_date", "")
        try:
            target_date = date.fromisoformat(date_str)
        except ValueError:
            messages.error(request, "Invalid date.")
            return redirect("room_calendar")

        if action_type == "block":
            desc = request.POST.get("description", "Blocked from calendar").strip()
            BlockedDate.objects.get_or_create(date=target_date, defaults={"description": desc})
            log_staff_action(request.user, "Blocked Date", str(target_date), desc)
            messages.success(request, f"Date {target_date} has been blocked.")
        elif action_type == "unblock":
            BlockedDate.objects.filter(date=target_date).delete()
            log_staff_action(request.user, "Unblocked Date", str(target_date))
            messages.success(request, f"Date {target_date} unblocked.")
        elif action_type == "book":
            room = get_object_or_404(Room, pk=request.POST.get("room_id"), is_active=True)
            member = get_object_or_404(User, pk=request.POST.get("member_id"))
            nights = int(request.POST.get("nights", "1") or 1)
            nights = max(1, min(10, nights))
            check_out = target_date + timedelta(days=nights)
            if target_date < timezone.localdate():
                messages.error(request, "Cannot create booking in the past.")
            elif BlockedDate.objects.filter(date__gte=target_date, date__lt=check_out).exists():
                messages.error(request, "Selected dates include a blocked date.")
            elif Booking.objects.overlapping(target_date, check_out).filter(room=room).exists():
                messages.error(request, f"Room {room.number} is already occupied during those dates.")
            else:
                b = Booking.objects.create(
                    member=member,
                    room=room,
                    check_in=target_date,
                    check_out=check_out,
                    guests=1,
                    nightly_rate=room.effective_price,
                )
                log_staff_action(request.user, "Walk-in Booking", f"Booking #{b.pk}", f"Room {room.number} for {member.username}")
                messages.success(request, f"Created Booking #{b.pk} for {member.username} in Room {room.number}.")
        return redirect(f"/admin-panel/calendar/?start={request.POST.get('start_param', '')}")
    return redirect("room_calendar")


@staff_required("housekeeping")
def manage_housekeeping(request):
    rooms_qs = Room.objects.select_related("room_type").order_by("number")
    return render(request, "hotel/manage_housekeeping.html", {
        "rooms": rooms_qs,
        "hk_choices": Room.HOUSEKEEPING_CHOICES,
    })


@staff_required("housekeeping")
def update_housekeeping(request, room_id):
    room = get_object_or_404(Room, pk=room_id)
    if request.method == "POST":
        new_hk = request.POST.get("housekeeping_status", "")
        valid = {c for c, _ in Room.HOUSEKEEPING_CHOICES}
        if new_hk in valid:
            room.housekeeping_status = new_hk
            room.save(update_fields=["housekeeping_status"])
            log_staff_action(request.user, "Updated Housekeeping", f"Room {room.number}", room.get_housekeeping_status_display())
            messages.success(request, f"Room {room.number} marked as {room.get_housekeeping_status_display()}.")
    return redirect("manage_housekeeping")


@staff_required("bookings")
def admin_reservations(request):
    services.expire_pending_bookings()
    status_filter = request.GET.get("status", "").strip()
    q = request.GET.get("q", "").strip()
    date_filter = request.GET.get("date", "").strip()

    qs = Booking.objects.select_related("member", "room", "room__room_type").order_by("-created_at")
    if status_filter:
        qs = qs.filter(status=status_filter)
    if q:
        q_filter = Q(member__username__icontains=q) | Q(member__first_name__icontains=q) | Q(room__number__icontains=q)
        if q.isdigit():
            q_filter |= Q(pk=int(q))
        qs = qs.filter(q_filter)
    if date_filter:
        try:
            d = date.fromisoformat(date_filter)
            qs = qs.filter(check_in=d)
        except ValueError:
            pass

    return render(request, "hotel/admin_reservations.html", {
        "bookings": qs[:100],
        "status_choices": Booking.STATUS_CHOICES,
        "status_filter": status_filter,
        "q": q,
        "date_filter": date_filter,
    })


@login_required
def stripe_checkout(request, booking_id):
    booking = get_object_or_404(Booking.objects.select_related("room__room_type"), pk=booking_id, member=request.user)
    if booking.status != "PENDING":
        return redirect("booking_detail", booking_id=booking.pk)

    secret_key = getattr(settings, "STRIPE_SECRET_KEY", "")
    if not secret_key:
        messages.error(request, "Stripe is not configured yet. Please set STRIPE_SECRET_KEY or use Demo Checkout below.")
        return redirect("pay_booking", booking_id=booking.pk)

    try:
        import stripe
        stripe.api_key = secret_key
        amount_sen = max(200, int(booking.total * 100))  # Stripe MYR minimum is RM 2.00 (200 sen)
        session = stripe.checkout.Session.create(
            mode="payment",
            customer_email=request.user.email or None,
            line_items=[{
                "price_data": {
                    "currency": "myr",
                    "unit_amount": amount_sen,
                    "product_data": {
                        "name": f"BOMBOM HOTEL - Room {booking.room.number} ({booking.room.room_type.name})",
                        "description": f"{booking.check_in} to {booking.check_out} ({booking.nights} night(s))",
                    },
                },
                "quantity": 1,
            }],
            metadata={"booking_id": str(booking.pk), "member_id": str(request.user.pk)},
            success_url=request.build_absolute_uri(reverse("stripe_success", args=[booking.pk])) + "?session_id={CHECKOUT_SESSION_ID}",
            cancel_url=request.build_absolute_uri(reverse("pay_booking", args=[booking.pk])),
        )
        return redirect(session.url)
    except Exception as exc:
        messages.error(request, f"Stripe Checkout error: {exc}")
        return redirect("pay_booking", booking_id=booking.pk)


@login_required
def stripe_success(request, booking_id):
    booking = get_object_or_404(Booking, pk=booking_id, member=request.user)
    if booking.status == "PAID":
        return redirect("booking_detail", booking_id=booking.pk)

    session_id = request.GET.get("session_id", "").strip()
    secret_key = getattr(settings, "STRIPE_SECRET_KEY", "")
    if not session_id or not secret_key:
        messages.error(request, "Missing Stripe payment session.")
        return redirect("pay_booking", booking_id=booking.pk)

    try:
        import stripe
        stripe.api_key = secret_key
        session = stripe.checkout.Session.retrieve(session_id)
        meta = session.metadata.to_dict() if session.metadata else {}
        if session.payment_status != "paid" or str(meta.get("booking_id", "")) != str(booking.pk):
            messages.error(request, "Stripe payment was not completed.")
            return redirect("pay_booking", booking_id=booking.pk)
        services.pay_booking(booking.pk, "STRIPE", billing_country="Malaysia")
    except services.BookingError as exc:
        messages.error(request, str(exc))
        return redirect("booking_detail", booking_id=booking.pk)
    except Exception as exc:
        messages.error(request, f"Could not verify Stripe payment: {exc}")
        return redirect("pay_booking", booking_id=booking.pk)

    messages.success(request, f"Stripe payment confirmed! Receipt sent for Booking #{booking.pk}.")
    return redirect("booking_detail", booking_id=booking.pk)


@login_required
def change_password(request):
    if request.method == "POST":
        form = CustomPasswordChangeForm(request.user, request.POST)
        if form.is_valid():
            user = form.save()
            update_session_auth_hash(request, user)
            messages.success(request, "Your password has been changed successfully.")
            return redirect("edit_profile")
    else:
        form = CustomPasswordChangeForm(request.user)
    return render(request, "hotel/change_password.html", {"form": form})

# ==============================================================================
# Booking Modification / Change Room (Lim Shi Zheng)
# ==============================================================================
@staff_required("bookings")
def edit_booking_admin(request, booking_id):
    booking = get_object_or_404(Booking.objects.select_related("room", "room__room_type", "member"), pk=booking_id)
    active_rooms = Room.objects.filter(is_active=True).select_related("room_type").order_by("number")
    if booking.status in ("CHECKED_OUT", "CANCELLED", "NO_SHOW"):
        messages.warning(request, f"Booking #{booking.pk} ({booking.get_status_display()}) can no longer be modified.")
        return redirect("admin_reservations")

    if request.method == "POST":
        room_id = request.POST.get("room_id", "")
        ci_str = request.POST.get("check_in", "").strip()
        co_str = request.POST.get("check_out", "").strip()
        guests_str = request.POST.get("guests", "1").strip()
        try:
            new_room = get_object_or_404(Room.objects.select_related("room_type"), pk=int(room_id), is_active=True)
            ci = date.fromisoformat(ci_str)
            co = date.fromisoformat(co_str)
            guests = int(guests_str)
        except (TypeError, ValueError):
            messages.error(request, "Invalid room, date, or guest count.")
            return redirect("edit_booking_admin", booking_id=booking.pk)

        if co <= ci:
            messages.error(request, "Check-out date must be after check-in date.")
        elif (co - ci).days > 30:
            messages.error(request, "Stay cannot exceed 30 nights.")
        elif guests < 1 or guests > new_room.room_type.capacity:
            messages.error(request, f"Guests must be between 1 and {new_room.room_type.capacity} for Room {new_room.number}.")
        elif BlockedDate.objects.filter(date__gte=ci, date__lt=co).exists():
            messages.error(request, "Selected dates include a blocked hotel date.")
        elif Booking.objects.overlapping(ci, co).filter(room=new_room).exclude(pk=booking.pk).exists():
            messages.error(request, f"Room {new_room.number} is already booked for {ci} to {co}.")
        else:
            price_mode = request.POST.get("price_mode", "adjust")
            old_total = booking.total
            old_summary = f"Room {booking.room.number} ({booking.check_in} -> {booking.check_out}, {booking.guests}g, RM {old_total})"
            booking.room = new_room
            booking.check_in = ci
            booking.check_out = co
            booking.guests = guests
            if price_mode != "complimentary":
                booking.nightly_rate = new_room.effective_price
            booking.save()
            new_total = booking.total
            diff = new_total - old_total
            if price_mode != "complimentary" and hasattr(booking, "payment"):
                booking.payment.amount = new_total
                booking.payment.save(update_fields=["amount"])
            note = "Complimentary upgrade (original rate kept)" if price_mode == "complimentary" else f"Diff: {'+' if diff >= 0 else ''}RM {diff}"
            new_summary = f"Room {new_room.number} ({ci} -> {co}, {guests}g, RM {new_total} · {note})"
            log_staff_action(request.user, "Modified Booking / Changed Room", f"Booking #{booking.pk}", f"{old_summary} => {new_summary}")
            messages.success(request, f"Booking #{booking.pk} updated ({new_summary}).")
            return redirect("admin_reservations")

    return render(request, "hotel/edit_booking.html", {
        "booking": booking,
        "rooms": active_rooms,
    })


# ==============================================================================
# Guest Management Module (Chan Wei Hao - User & Role Management)
# ==============================================================================
@staff_required("guests")
def manage_guests(request):
    q = request.GET.get("q", "").strip()
    status_filter = request.GET.get("status", "").strip()
    qs = User.objects.filter(is_staff=False).select_related("loyalty").order_by("-date_joined")
    if status_filter == "active":
        qs = qs.filter(is_active=True)
    elif status_filter == "inactive":
        qs = qs.filter(is_active=False)
    if q:
        qs = qs.filter(
            Q(username__icontains=q) | Q(first_name__icontains=q) | Q(email__icontains=q) | Q(loyalty__phone__icontains=q)
        )
    return render(request, "hotel/manage_guests.html", {"guests": qs, "q": q, "status_filter": status_filter})


@staff_required("guests")
@require_POST
def toggle_guest_active(request, user_id):
    guest = get_object_or_404(User, pk=user_id, is_staff=False)
    guest.is_active = not guest.is_active
    guest.save(update_fields=["is_active"])
    state = "Unblocked (Activated)" if guest.is_active else "Blocked (Deactivated)"
    log_staff_action(request.user, f"{state} Guest", f"@{guest.username}", f"is_active={guest.is_active}")
    messages.success(request, f"Guest @{guest.username} has been {state.lower()}.")
    return redirect("manage_members")


def _is_valid_email_str(val):
    if not val or len(val) > 254:
        return False
    try:
        validate_email(val)
        return True
    except ValidationError:
        return False


def _is_valid_phone_str(val):
    if not val:
        return True
    digits = "".join(ch for ch in val if ch.isdigit())
    return bool(re.fullmatch(r"[0-9+\-\s()]+", val)) and (8 <= len(digits) <= 15)


@staff_required("guests")
@require_POST
def add_guest(request):
    username = request.POST.get("username", "").strip()
    first_name = request.POST.get("first_name", "").strip()
    email = request.POST.get("email", "").strip().lower()
    password = request.POST.get("password", "")
    phone = request.POST.get("phone", "").strip()

    if not username or not email or len(password) < 8:
        messages.error(request, "Username, email, and a password (at least 8 chars) are required.")
    elif not _is_valid_email_str(email):
        messages.error(request, "Please enter a valid email address (e.g. name@example.com).")
    elif not _is_valid_phone_str(phone):
        messages.error(request, "Please enter a valid phone number (8–15 digits, e.g. +60 12-345 6789).")
    elif User.objects.filter(username__iexact=username).exists():
        messages.error(request, "That username is already taken.")
    elif User.objects.filter(email__iexact=email).exists():
        messages.error(request, "That email address is already registered.")
    else:
        user = User.objects.create_user(username=username, email=email, password=password, first_name=first_name, is_staff=False)
        LoyaltyAccount.objects.create(user=user, phone=phone[:30])
        log_staff_action(request.user, "Added Guest Account", f"@{user.username}", user.email)
        messages.success(request, f"Guest account @{user.username} created.")
    return redirect("manage_members")


@staff_required("guests")
def edit_guest(request, user_id):
    guest = get_object_or_404(User, pk=user_id, is_staff=False)
    loyalty, _ = LoyaltyAccount.objects.get_or_create(user=guest)
    if request.method == "POST":
        first_name = request.POST.get("first_name", "").strip()
        email = request.POST.get("email", "").strip().lower()
        phone = request.POST.get("phone", "").strip()
        nationality = request.POST.get("nationality", "").strip()
        address = request.POST.get("address", "").strip()
        is_active = request.POST.get("is_active") == "on"

        has_error = False
        if not first_name:
            messages.error(request, "Full name is required.")
            has_error = True
        if not _is_valid_email_str(email):
            messages.error(request, "Please enter a valid email address (e.g. name@example.com).")
            has_error = True
        elif User.objects.filter(email__iexact=email).exclude(pk=guest.pk).exists():
            messages.error(request, "This email is already used by another account.")
            has_error = True
        if not _is_valid_phone_str(phone):
            messages.error(request, "Please enter a valid phone number (8–15 digits, e.g. +60 12-345 6789).")
            has_error = True

        if has_error:
            # Keep submitted values in memory for re-rendering without saving
            guest.first_name = first_name
            guest.email = email
            guest.is_active = is_active
            loyalty.phone = phone
            loyalty.nationality = nationality
            loyalty.address = address
        else:
            guest.first_name = first_name[:150]
            guest.email = email
            guest.is_active = is_active
            guest.save()
            loyalty.phone = phone[:30]
            loyalty.nationality = nationality[:80]
            loyalty.address = address[:255]
            loyalty.save()
            log_staff_action(request.user, "Modified Guest Profile", f"@{guest.username}", f"Active={is_active}")
            messages.success(request, f"Guest @{guest.username} updated.")
            return redirect("manage_members")
    bookings = Booking.objects.filter(member=guest).select_related("room").order_by("-created_at")[:10]
    return render(request, "hotel/guest_edit.html", {"guest": guest, "loyalty": loyalty, "bookings": bookings})


@staff_required("guests")
@require_POST
def delete_guest(request, user_id):
    guest = get_object_or_404(User, pk=user_id, is_staff=False)
    uname = guest.username
    if Booking.objects.filter(member=guest).exists():
        guest.username = f"deleted_{guest.pk}_{uuid.uuid4().hex[:6]}"
        guest.email = ""
        guest.first_name = guest.last_name = ""
        guest.is_active = False
        guest.set_unusable_password()
        guest.save()
        log_staff_action(request.user, "Deleted Guest Account", f"@{uname}", "Anonymized & closed (retained booking history)")
        messages.success(request, f"Guest @{uname} has been deleted.")
    else:
        guest.delete()
        log_staff_action(request.user, "Deleted Guest Account", f"@{uname}", "Removed permanently")
        messages.success(request, f"Guest @{uname} deleted.")
    return redirect("manage_members")


# ==============================================================================
# Payment Management Module (Liew Jian Yong)
# ==============================================================================
@staff_required("payments")
def manage_payments(request):
    q = request.GET.get("q", "").strip()
    status_filter = request.GET.get("status", "").strip()
    qs = Payment.objects.select_related("booking", "booking__member", "booking__room").order_by("-paid_at")
    if status_filter:
        qs = qs.filter(status=status_filter)
    if q:
        q_filter = Q(receipt_number__icontains=q) | Q(booking__member__username__icontains=q) | Q(booking__room__number__icontains=q)
        if q.isdigit():
            q_filter |= Q(booking_id=int(q))
        qs = qs.filter(q_filter)
    pending_bookings = Booking.objects.filter(status="PENDING").select_related("member", "room").order_by("-created_at")[:30]
    return render(request, "hotel/manage_payments.html", {
        "payments": qs,
        "pending_bookings": pending_bookings,
        "status_choices": Payment.STATUS_CHOICES,
        "method_choices": Payment.METHOD_CHOICES,
        "q": q,
        "status_filter": status_filter,
    })


@staff_required("payments")
@require_POST
def record_payment(request):
    booking_id = request.POST.get("booking_id", "")
    method = request.POST.get("payment_method", "COUNTER")
    if method not in dict(Payment.METHOD_CHOICES):
        method = "COUNTER"
    try:
        booking = get_object_or_404(Booking, pk=int(booking_id))
    except (TypeError, ValueError):
        messages.error(request, "Please select a valid booking.")
        return redirect("manage_payments")

    if hasattr(booking, "payment"):
        messages.warning(request, f"Booking #{booking.pk} already has a payment record ({booking.payment.receipt_number}).")
        return redirect("manage_payments")

    receipt = f"RCP-{timezone.localdate().strftime('%Y%m%d')}-{booking.pk:04d}"
    Payment.objects.create(
        booking=booking,
        receipt_number=receipt,
        amount=booking.total,
        payment_method=method,
        status="COMPLETED",
    )
    if booking.status == "PENDING":
        booking.status = "PAID"
        booking.save(update_fields=["status"])
    log_staff_action(request.user, "Recorded Payment", receipt, f"Booking #{booking.pk} · RM {booking.total} ({method})")
    messages.success(request, f"Payment {receipt} recorded for Booking #{booking.pk}.")
    return redirect("manage_payments")


@staff_required("payments")
@require_POST
def update_payment_status(request, payment_id):
    payment = get_object_or_404(Payment.objects.select_related("booking"), pk=payment_id)
    new_status = request.POST.get("status", payment.status)
    if new_status in dict(Payment.STATUS_CHOICES):
        old_label = payment.get_status_display()
        payment.status = new_status
        if new_status == "REFUNDED" and payment.refund_amount == 0:
            payment.refund_amount = payment.amount
        payment.save()
        log_staff_action(request.user, "Updated Payment Status", payment.receipt_number, f"{old_label} -> {payment.get_status_display()}")
        messages.success(request, f"Payment {payment.receipt_number} updated to {payment.get_status_display()}.")
    return redirect("manage_payments")


@staff_required("payments")
@require_POST
def cancel_payment(request, payment_id):
    payment = get_object_or_404(Payment.objects.select_related("booking"), pk=payment_id)
    payment.status = "CANCELLED"
    payment.save(update_fields=["status"])
    if payment.booking.status == "PAID":
        try:
            services.cancel_booking(payment.booking_id, only_from=("PAID", "PENDING"))
        except services.BookingError:
            pass
    log_staff_action(request.user, "Cancelled Payment", payment.receipt_number, f"Booking #{payment.booking_id}")
    messages.info(request, f"Payment {payment.receipt_number} cancelled.")
    return redirect("manage_payments")


# ==============================================================================
# Membership Management Module (Liew Jian Yong)
# ==============================================================================
@staff_required("members")
def manage_members(request):
    q = request.GET.get("q", "").strip()
    status_filter = request.GET.get("status", "").strip()
    account_filter = request.GET.get("account", "").strip()
    for u in User.objects.filter(is_staff=False, loyalty__isnull=True):
        LoyaltyAccount.objects.get_or_create(user=u)
    qs = LoyaltyAccount.objects.filter(user__is_staff=False).exclude(user__username__startswith="deleted_").exclude(user__username__startswith="closed_").select_related("user").order_by("-points", "user__username")
    if status_filter:
        qs = qs.filter(member_status=status_filter)
    if account_filter == "active":
        qs = qs.filter(user__is_active=True)
    elif account_filter == "inactive":
        qs = qs.filter(user__is_active=False)
    if q:
        qs = qs.filter(
            Q(user__username__icontains=q)
            | Q(user__first_name__icontains=q)
            | Q(user__email__icontains=q)
            | Q(phone__icontains=q)
        )
    return render(request, "hotel/manage_members.html", {
        "members": qs,
        "status_choices": LoyaltyAccount.STATUS_CHOICES,
        "q": q,
        "status_filter": status_filter,
        "account_filter": account_filter,
    })


@staff_required("members")
@require_POST
def add_member_status(request):
    username = request.POST.get("username", "").strip()
    status = request.POST.get("member_status", "ACTIVE")
    try:
        bonus_pts = max(0, int(request.POST.get("bonus_points", "0") or 0))
    except ValueError:
        bonus_pts = 0
    user = User.objects.filter(username__iexact=username, is_staff=False).first()
    if not user:
        messages.error(request, f"Guest user '{username}' not found.")
        return redirect("manage_members")
    loyalty, _ = LoyaltyAccount.objects.get_or_create(user=user)
    if status in dict(LoyaltyAccount.STATUS_CHOICES):
        loyalty.member_status = status
    if bonus_pts > 0:
        loyalty.points += bonus_pts
        LoyaltyTransaction.objects.create(
            user=user, tx_type="EARN", points=bonus_pts,
            description=f"Admin granted {bonus_pts} pts ({status})",
        )
    loyalty.save()
    log_staff_action(request.user, "Assigned Member Status", f"@{user.username}", f"Status={loyalty.get_member_status_display()}, +{bonus_pts} pts")
    messages.success(request, f"Membership updated for @{user.username}.")
    return redirect("manage_members")


@staff_required("members")
@require_POST
def update_member_status(request, user_id):
    guest = get_object_or_404(User, pk=user_id, is_staff=False)
    loyalty, _ = LoyaltyAccount.objects.get_or_create(user=guest)
    new_status = request.POST.get("member_status", loyalty.member_status)
    if new_status in dict(LoyaltyAccount.STATUS_CHOICES):
        loyalty.member_status = new_status
        loyalty.save(update_fields=["member_status"])
        log_staff_action(request.user, "Modified Member Status", f"@{guest.username}", f"Status -> {loyalty.get_member_status_display()}")
        messages.success(request, f"@{guest.username} membership status set to {loyalty.get_member_status_display()}.")
    return redirect("manage_members")


@staff_required("members")
@require_POST
def delete_member(request, user_id):
    guest = get_object_or_404(User, pk=user_id, is_staff=False)
    uname = guest.username
    if Booking.objects.filter(member=guest).exists():
        guest.username = f"deleted_{guest.pk}_{uuid.uuid4().hex[:6]}"
        guest.email = ""
        guest.first_name = guest.last_name = ""
        guest.is_active = False
        guest.set_unusable_password()
        guest.save()
        loyalty = getattr(guest, "loyalty", None)
        if loyalty:
            loyalty.phone = loyalty.nationality = loyalty.address = loyalty.verified_email = ""
            loyalty.member_status = "SUSPENDED"
            loyalty.save()
        log_staff_action(request.user, "Deleted Member", f"@{uname}", "Anonymized & closed (retained booking history)")
        messages.success(request, f"Member @{uname} has been deleted.")
    else:
        guest.delete()
        log_staff_action(request.user, "Deleted Member", f"@{uname}", "Removed permanently")
        messages.success(request, f"Member @{uname} removed.")
    return redirect("manage_members")


# ==============================================================================
# Audit Management Module (Chan Wei Hao)
# ==============================================================================
@staff_required("audit")
def manage_audit(request):
    q = request.GET.get("q", "").strip()
    status_filter = request.GET.get("review_status", "").strip()
    qs = StaffActivityLog.objects.select_related("actor").order_by("-created_at")
    if status_filter:
        qs = qs.filter(review_status=status_filter)
    if q:
        qs = qs.filter(
            Q(action__icontains=q) | Q(target__icontains=q) | Q(details__icontains=q) | Q(actor__username__icontains=q)
        )
    return render(request, "hotel/manage_audit.html", {
        "logs": qs[:100],
        "review_choices": StaffActivityLog.REVIEW_STATUS_CHOICES,
        "q": q,
        "status_filter": status_filter,
    })


@staff_required("audit")
@require_POST
def create_audit_log(request):
    action = request.POST.get("action", "").strip()
    target = request.POST.get("target", "").strip()
    details = request.POST.get("details", "").strip()
    review_status = request.POST.get("review_status", "PENDING")
    if not action:
        messages.error(request, "Audit action title is required.")
    else:
        if review_status not in dict(StaffActivityLog.REVIEW_STATUS_CHOICES):
            review_status = "PENDING"
        StaffActivityLog.objects.create(
            actor=request.user,
            action=action[:80],
            target=target[:120],
            details=details,
            review_status=review_status,
        )
        messages.success(request, "Audit log recorded.")
    return redirect("manage_audit")


@staff_required("audit")
@require_POST
def update_audit_status(request, log_id):
    log_entry = get_object_or_404(StaffActivityLog, pk=log_id)
    new_status = request.POST.get("review_status", log_entry.review_status)
    note = request.POST.get("review_note", log_entry.review_note).strip()
    if new_status in dict(StaffActivityLog.REVIEW_STATUS_CHOICES):
        log_entry.review_status = new_status
        log_entry.review_note = note[:255]
        log_entry.save(update_fields=["review_status", "review_note"])
        messages.success(request, f"Audit log #{log_entry.pk} marked as {log_entry.get_review_status_display()}.")
    return redirect("manage_audit")


@staff_required("audit")
@require_POST
def purge_audit_logs(request):
    mode = request.POST.get("mode", "archive_old")
    if mode == "purge_archived":
        deleted, _ = StaffActivityLog.objects.filter(review_status="ARCHIVED").delete()
        messages.success(request, f"Purged {deleted} archived audit log(s).")
    else:
        cutoff = timezone.now() - timedelta(days=30)
        updated = StaffActivityLog.objects.filter(created_at__lt=cutoff).exclude(review_status="ARCHIVED").update(review_status="ARCHIVED")
        messages.info(request, f"Archived {updated} log(s) older than 30 days.")
    return redirect("manage_audit")


# ==============================================================================
# Admin Guest Reviews Management
# ==============================================================================
@staff_required("reviews")
def manage_reviews(request):
    q = request.GET.get("q", "").strip()
    rating_filter = request.GET.get("rating", "").strip()
    qs = Review.objects.select_related("room", "room__room_type", "member", "booking").order_by("-created_at")
    if rating_filter.isdigit() and 1 <= int(rating_filter) <= 5:
        qs = qs.filter(rating=int(rating_filter))
    if q:
        qs = qs.filter(
            Q(room__number__icontains=q)
            | Q(room__room_type__name__icontains=q)
            | Q(member__username__icontains=q)
            | Q(member__first_name__icontains=q)
            | Q(comment__icontains=q)
        )
    all_reviews = Review.objects.all()
    total_reviews = all_reviews.count()
    avg_rating = round(sum(r.rating for r in all_reviews) / total_reviews, 1) if total_reviews else None
    five_star_count = all_reviews.filter(rating=5).count()
    return render(request, "hotel/manage_reviews.html", {
        "reviews": qs,
        "q": q,
        "rating_filter": rating_filter,
        "total_reviews": total_reviews,
        "avg_rating": avg_rating,
        "five_star_count": five_star_count,
    })
