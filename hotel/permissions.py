"""Role-based access for the staff area.

A superuser can do everything. Other staff are limited by the role on their StaffProfile.
Staff without a profile are treated as Reception.
"""
from functools import wraps

from django.contrib import messages
from django.shortcuts import redirect

_DESK = {"dashboard", "bookings", "reminders", "rooms_view", "reviews", "staff_view", "payments", "members", "guests"}

ROLE_CAPS = {
    "ADMIN": {"*"},
    "FRONT_DESK": set(_DESK),
    "RECEPTION": set(_DESK),
    "HOUSEKEEPING": {"rooms_view", "housekeeping", "staff_view"},
    "ACCOUNTING": {"dashboard", "reports", "payments", "audit", "staff_view"},
    "MARKETING": {"dashboard", "rooms_view", "rooms_edit", "promos", "reviews", "staff_view"},
}


def staff_role(user):
    if user.is_superuser:
        return "ADMIN"
    profile = getattr(user, "staff_profile", None)
    return profile.role if profile else "RECEPTION"


def has_cap(user, cap):
    if not (user.is_authenticated and user.is_active and user.is_staff):
        return False
    caps = ROLE_CAPS.get(staff_role(user), set())
    return "*" in caps or cap in caps


class _Caps:
    """Lets templates write {% if staff_caps.reports %}."""

    def __init__(self, user):
        self._user = user

    def __getattr__(self, cap):
        if cap.startswith("_"):
            raise AttributeError(cap)
        return has_cap(self._user, cap)


def staff_required(cap):
    def decorator(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            user = request.user
            if not (user.is_authenticated and user.is_staff and user.is_active):
                return redirect(f"/accounts/login/?next={request.path}")
            if not has_cap(user, cap):
                messages.error(request, "Your staff role does not have access to that page.")
                if cap != "rooms_view" and has_cap(user, "dashboard") and cap != "dashboard":
                    return redirect("admin_dashboard")
                if has_cap(user, "housekeeping"):
                    return redirect("manage_housekeeping")
                if has_cap(user, "rooms_view"):
                    return redirect("manage_rooms")
                return redirect("profile")
            return view(request, *args, **kwargs)
        return wrapper
    return decorator
