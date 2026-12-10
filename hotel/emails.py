import json
import logging
import time
import urllib.error
import urllib.request

from django.conf import settings
from django.core import signing
from django.core.mail import send_mail
from django.urls import reverse

SALT = "hotel.verify-email"
logger = logging.getLogger(__name__)


def _post_json(url, headers, data_dict, provider_name):
    payload = json.dumps(data_dict).encode("utf-8")
    req_headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "BombomHotel/1.0",
        **headers,
    }
    last_exc = None
    for attempt in range(3):
        req = urllib.request.Request(url, data=payload, headers=req_headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                if 200 <= resp.status < 300:
                    return True
                raise OSError(f"{provider_name} API returned status {resp.status}")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            last_exc = OSError(f"{provider_name} HTTP {exc.code}: {detail}")
            if exc.code in (502, 503, 504) and attempt < 2:
                time.sleep(0.8 * (attempt + 1))
                continue
            raise last_exc from exc
        except urllib.error.URLError as exc:
            last_exc = OSError(f"{provider_name} network error: {exc.reason}")
            if attempt < 2:
                time.sleep(0.8 * (attempt + 1))
                continue
            raise last_exc from exc
    raise last_exc


def _deliver_email(recipient, subject, body):
    resend_key = getattr(settings, "RESEND_API_KEY", "")
    brevo_key = getattr(settings, "BREVO_API_KEY", "")
    hotel_name = getattr(settings, "HOTEL_NAME", "BOMBOM HOTEL")

    if brevo_key:
        try:
            return _post_json(
                "https://api.brevo.com/v3/smtp/email",
                {"api-key": brevo_key},
                {
                    "sender": {"name": hotel_name, "email": settings.DEFAULT_FROM_EMAIL},
                    "to": [{"email": recipient}],
                    "subject": subject,
                    "textContent": body,
                },
                "Brevo",
            )
        except OSError:
            if not resend_key:
                raise

    if resend_key:
        from_addr = settings.DEFAULT_FROM_EMAIL
        if "@" not in from_addr or from_addr.endswith("@gmail.com"):
            # Resend free tier allows onboarding@resend.dev without custom domain DNS
            from_addr = "BOMBOM HOTEL <onboarding@resend.dev>"
        return _post_json(
            "https://api.resend.com/emails",
            {"Authorization": f"Bearer {resend_key}"},
            {
                "from": from_addr,
                "to": [recipient],
                "subject": subject,
                "text": body,
            },
            "Resend",
        )

    sent = send_mail(
        subject=subject,
        message=body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[recipient],
    )
    return sent == 1


def send_verification_email(request, user):
    token = signing.dumps({"uid": user.pk, "email": user.email.lower()}, salt=SALT)
    link = request.build_absolute_uri(reverse("verify_email", args=[token]))
    _deliver_email(
        user.email,
        f"Verify your email for {settings.HOTEL_NAME}",
        f"Hi {user.first_name or user.username},\n\n"
        f"Open this link to verify your email address (valid for 24 hours):\n{link}\n\n"
        "If you did not ask for this, you can ignore this email.",
    )


def read_token(token):
    """Return the token data, or None if it is invalid or older than 24 hours."""
    try:
        return signing.loads(token, salt=SALT, max_age=settings.EMAIL_VERIFY_MAX_AGE)
    except signing.BadSignature:
        return None


def _send(recipient, subject, body):
    if not recipient:
        return False
    try:
        return _deliver_email(recipient, f"[BOMBOM HOTEL] {subject}", body)
    except Exception:  # SMTP/HTTP errors, timeouts, bad addresses
        logger.exception("Could not send %r to %s", subject, recipient)
        return False


def send_booking_confirmation(booking):
    body = (
        f"Hi {booking.member.first_name or booking.member.username},\n\n"
        f"Your reservation at BOMBOM HOTEL has been created!\n"
        f"- Booking ID: #{booking.pk}\n"
        f"- Room: {booking.room.number} ({booking.room.room_type.name})\n"
        f"- Check-in: {booking.check_in}\n"
        f"- Check-out: {booking.check_out}\n"
        f"- Guests: {booking.guests}\n"
        f"- Total Due: RM {booking.total}\n\n"
        f"Please complete payment to confirm your stay.\n"
        f"BOMBOM HOTEL"
    )
    return _send(booking.member.email, f"Booking Confirmation #{booking.pk}", body)


def send_payment_receipt(booking, payment):
    body = (
        f"Hi {booking.member.first_name or booking.member.username},\n\n"
        f"Thank you for your payment! Here is your electronic receipt:\n"
        f"- Receipt No: {payment.receipt_number}\n"
        f"- Booking ID: #{booking.pk}\n"
        f"- Room: {booking.room.number} ({booking.room.room_type.name})\n"
        f"- Payment Method: {payment.get_payment_method_display()}\n"
        f"- Amount Paid: RM {payment.amount}\n"
        f"- Paid At: {payment.paid_at:%Y-%m-%d %H:%M}\n\n"
        f"You can view your QR Check-in Pass anytime under Bookings & Trips.\n"
        f"BOMBOM HOTEL"
    )
    return _send(booking.member.email, f"Payment Receipt {payment.receipt_number}", body)


def send_checkin_reminder(booking):
    body = (
        f"Hi {booking.member.first_name or booking.member.username},\n\n"
        f"Friendly reminder: Your stay at BOMBOM HOTEL starts tomorrow ({booking.check_in})!\n"
        f"- Booking ID: #{booking.pk}\n"
        f"- Room: {booking.room.number} ({booking.room.room_type.name})\n"
        f"- Check-out: {booking.check_out}\n"
        f"- Address: {getattr(settings, 'HOTEL_ADDRESS', 'Kuala Lumpur, Malaysia')}\n\n"
        f"Please bring your QR Check-in Pass for a smooth check-in.\n"
        f"We look forward to welcoming you!"
    )
    return _send(booking.member.email, f"Check-in Reminder for Tomorrow (Booking #{booking.pk})", body)


def send_checkout_confirmation(booking):
    body = (
        f"Hi {booking.member.first_name or booking.member.username},\n\n"
        f"Thank you for staying with BOMBOM HOTEL!\n"
        f"Your check-out for Booking #{booking.pk} (Room {booking.room.number}) is complete.\n"
        f"You earned +{booking.points_earned} Genius Loyalty Points from this stay.\n\n"
        f"Safe travels and see you again soon!"
    )
    return _send(booking.member.email, f"Check-out Confirmation & Thank You (#{booking.pk})", body)


def send_review_invitation(booking):
    body = (
        f"Hi {booking.member.first_name or booking.member.username},\n\n"
        f"We hope you enjoyed your stay in Room {booking.room.number}!\n"
        f"Your Rating & Review is now open. Please log in to Bookings & Trips -> Booking #{booking.pk} "
        f"to rate your stay (1-5 stars) and share your feedback.\n\n"
        f"Thank you!\nBOMBOM HOTEL"
    )
    return _send(booking.member.email, f"How was your stay? Review Invitation (#{booking.pk})", body)



def send_password_reset_otp(user, otp):
    body = (
        f"Hi {user.first_name or user.username},\n\n"
        f"Your 6-digit OTP code to reset your BOMBOM HOTEL password is:\n\n"
        f"    {otp}\n\n"
        f"This code expires in 10 minutes. If you did not request a password reset, please ignore this email.\n"
        f"BOMBOM HOTEL"
    )
    return _send(user.email, "Password Reset OTP Code", body)
