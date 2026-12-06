"""Booking state changes live here so that points, payments and status stay in sync."""
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from . import emails
from .models import BlockedDate, Booking, LoyaltyAccount, LoyaltyTransaction, Payment


class BookingError(Exception):
    """Raised with a user-readable message when a change is not allowed."""


def _locked_booking(booking_id):
    return Booking.objects.select_for_update().get(pk=booking_id)


@transaction.atomic
def pay_booking(booking_id, method, card_last4="", billing_country="Malaysia"):
    booking = _locked_booking(booking_id)
    if booking.status != "PENDING" or Payment.objects.filter(booking=booking).exists():
        raise BookingError("This booking cannot be paid.")
    if booking.expires_at <= timezone.now():
        raise BookingError("The payment time limit for this booking has passed.")
    if booking.check_in < timezone.localdate():
        raise BookingError("The check-in date has already passed.")
    if not booking.room.is_active:
        raise BookingError("This room is no longer available.")
    if BlockedDate.objects.filter(date__gte=booking.check_in, date__lt=booking.check_out).exists():
        raise BookingError("The stay now includes a blocked date.")
    if Booking.objects.overlapping(booking.check_in, booking.check_out).filter(
        room=booking.room
    ).exclude(pk=booking.pk).exists():
        raise BookingError("This room is already booked for these dates.")

    payment = Payment.objects.create(
        booking=booking,
        receipt_number=f"RCP-{timezone.localdate():%Y%m%d}-{booking.pk:04d}",
        amount=booking.total,
        payment_method=method,
        card_last4=card_last4,
        billing_country=billing_country,
    )
    booking.status = "PAID"
    booking.save(update_fields=["status"])
    # Send only after the transaction commits, so a slow mail server never holds the database lock
    # and no email goes out for a change that was rolled back.
    transaction.on_commit(lambda: emails.send_payment_receipt(booking, payment))
    return booking


@transaction.atomic
def cancel_booking(booking_id, only_from=("PENDING", "PAID")):
    """Cancel, return redeemed points, take back earned points and mark any payment refunded."""
    booking = _locked_booking(booking_id)
    if booking.status not in only_from or not booking.can_change_to("CANCELLED"):
        raise BookingError("This booking can no longer be cancelled.")

    loyalty, _ = LoyaltyAccount.objects.select_for_update().get_or_create(user=booking.member)
    if booking.points_redeemed:
        LoyaltyTransaction.objects.create(
            user=booking.member,
            tx_type="REFUND",
            points=booking.points_redeemed,
            booking=booking,
            description=f"Refunded redeemed points from cancelled Booking #{booking.pk}",
        )
    loyalty.points += booking.points_redeemed
    if booking.points_awarded:
        # Points already spent elsewhere cannot go below zero.
        loyalty.points = max(0, loyalty.points - booking.points_earned)
        loyalty.lifetime_bookings = max(0, loyalty.lifetime_bookings - 1)
        booking.points_earned = 0
        booking.points_awarded = False
    loyalty.save(update_fields=["points", "lifetime_bookings"])

    _, refund_amt, _ = booking.cancellation_refund_info()
    Payment.objects.filter(booking=booking).update(status="REFUNDED", refund_amount=refund_amt)
    booking.status = "CANCELLED"
    booking.save(update_fields=["status", "points_earned", "points_awarded"])
    return booking


@transaction.atomic
def change_status(booking_id, new_status):
    """Staff status change. Only the transitions in Booking.TRANSITIONS are allowed."""
    booking = _locked_booking(booking_id)
    if new_status in ("CHECKED_IN", "CHECKED_OUT") and not booking.has_started:
        raise BookingError(f"Booking #{booking.pk} cannot be checked in or out before {booking.check_in}.")
    if new_status == "CHECKED_IN" and booking.room.housekeeping_status != "READY":
        raise BookingError(f"Room {booking.room.number} is not Ready for check-in (currently {booking.room.get_housekeeping_status_display()}).")
    if not booking.can_change_to(new_status):
        raise BookingError(
            f"Booking #{booking.pk} cannot move from {booking.get_status_display()} to that status."
        )
    if new_status == "PAID":
        return pay_booking(booking.pk, "COUNTER")
    if new_status == "CANCELLED":
        return cancel_booking(booking.pk)
    booking.status = new_status
    booking.save(update_fields=["status"])
    if new_status == "CHECKED_OUT":
        booking.room.housekeeping_status = "DIRTY"
        booking.room.save(update_fields=["housekeeping_status"])
        # Points are earned only once the stay is complete.
        booking.award_loyalty_points()
        transaction.on_commit(lambda: emails.send_checkout_confirmation(booking))
        transaction.on_commit(lambda: emails.send_review_invitation(booking))
    return booking


def mark_no_shows():
    """Auto-mark paid bookings whose check-in date has passed without check-in as NO_SHOW."""
    today = timezone.localdate()
    Booking.objects.filter(status="PAID", check_in__lt=today).update(status="NO_SHOW")


def expire_pending_bookings():
    """Release unpaid bookings older than the hold time and mark overdue arrivals as no-show."""
    mark_no_shows()
    cutoff = timezone.now() - timedelta(minutes=settings.PENDING_HOLD_MINUTES)
    stale = Booking.objects.filter(status="PENDING", created_at__lte=cutoff)
    for booking_id in list(stale.values_list("pk", flat=True)):
        try:
            cancel_booking(booking_id, only_from=("PENDING",))
        except BookingError:
            pass  # paid or cancelled by another request in the meantime


def send_due_reminders():
    """Email tomorrow's arrivals. A booking is marked only when the email was really sent."""
    tomorrow = timezone.localdate() + timedelta(days=1)
    due = Booking.objects.filter(
        check_in=tomorrow, status__in=["PAID", "PENDING"], reminder_sent=False,
    ).select_related("member", "room", "room__room_type")
    sent = failed = 0
    for booking in due:
        if emails.send_checkin_reminder(booking):
            booking.reminder_sent = True
            booking.save(update_fields=["reminder_sent"])
            sent += 1
        else:
            failed += 1
    return tomorrow, sent, failed
