from .models import LoyaltyAccount, StaffProfile


def user_loyalty(request):
    if request.user.is_authenticated:
        loyalty, _ = LoyaltyAccount.objects.get_or_create(user=request.user)
        return {"user_loyalty": loyalty}
    return {"user_loyalty": None}


def staff_caps(request):
    from .permissions import _Caps, staff_role
    role_label = "Staff"
    if request.user.is_authenticated and request.user.is_staff:
        code = staff_role(request.user)
        labels = dict(StaffProfile.ROLE_CHOICES)
        role_label = "Admin" if code == "ADMIN" else labels.get(code, "Staff")
    return {"staff_caps": _Caps(request.user), "staff_role_label": role_label}
