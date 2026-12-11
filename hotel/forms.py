import re
from datetime import timedelta
from decimal import Decimal
from django import forms
from django.contrib.auth.forms import AuthenticationForm, PasswordChangeForm, UserCreationForm
from django.contrib.auth.models import User
from django.contrib.auth.password_validation import validate_password
from django.core.validators import validate_email
from django.utils import timezone
from .models import Booking, Room, RoomType, BlockedDate, Payment, Review, PromoCode, StaffProfile


class EmailOrUsernameAuthenticationForm(AuthenticationForm):
    username = forms.CharField(
        label="Email or Username",
        widget=forms.TextInput(attrs={"autofocus": True, "placeholder": "you@example.com or username"}),
    )

    def clean_username(self):
        value = self.cleaned_data["username"].strip()
        if "@" in value:
            matched = User.objects.filter(email__iexact=value).first()
            if matched:
                return matched.username
        return value

    def clean(self):
        username = self.cleaned_data.get("username")
        password = self.cleaned_data.get("password")
        if username and password:
            matched = User.objects.filter(username__iexact=username).first()
            if matched and not matched.is_active and matched.check_password(password):
                raise forms.ValidationError(
                    "This account has been deactivated or blocked. Please contact the administrator.",
                    code="inactive",
                )
        return super().clean()


class RegisterForm(UserCreationForm):
    email = forms.EmailField(required=True)
    first_name = forms.CharField(max_length=150, required=True, label="Full name")

    class Meta:
        model = User
        fields = ("username", "first_name", "email", "password1", "password2")

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError("This email address is already registered.")
        return email


class ProfileForm(forms.ModelForm):
    username = forms.CharField(max_length=150, required=True, label="Username")
    first_name = forms.CharField(max_length=150, required=True, label="Full name")
    email = forms.EmailField(required=True, label="Email address")

    class Meta:
        model = User
        fields = ("username", "first_name", "email")

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if User.objects.filter(email__iexact=email).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError("This email address is already in use.")
        return email


MAX_STAY_NIGHTS = 10
MAX_DAYS_AHEAD = 30


def stay_date_errors(start, end):
    """Date rules shared by room search and booking. Returns (field, message) pairs."""
    errors = []
    today = timezone.localdate()
    if start < today:
        errors.append(("check_in", "Check-in cannot be in the past."))
    if end <= start:
        errors.append(("check_out", "Check-out must be after check-in."))
    if (end - start).days > MAX_STAY_NIGHTS:
        errors.append(("check_out", f"Maximum stay is {MAX_STAY_NIGHTS} nights."))
    if start > today + timedelta(days=MAX_DAYS_AHEAD):
        errors.append(("check_in", f"Bookings can be made up to {MAX_DAYS_AHEAD} days ahead."))
    return errors


class BookingForm(forms.Form):
    check_in = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    check_out = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    guests = forms.IntegerField(min_value=1, initial=1, label="Number of guests")
    promo_code = forms.CharField(required=False, max_length=20, help_text="Optional (e.g. SAVE10)")
    redeem_points = forms.TypedChoiceField(
        required=False,
        coerce=int,
        empty_value=0,
        choices=[(0, "Do not redeem points")],
        label="Redeem Loyalty Points (10 pts = RM 1.00)",
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
    )

    def __init__(self, *args, room=None, loyalty_points=0, **kwargs):
        super().__init__(*args, **kwargs)
        self.room = room
        if room:
            self.fields["guests"].widget.attrs["max"] = room.room_type.capacity
        if loyalty_points >= 100:
            choices = [(0, "Do not redeem points")]
            for tier in (100, 200, 300):
                if loyalty_points >= tier:
                    choices.append((tier, f"Redeem {tier} pts (-RM {tier // 10}.00)"))
            self.fields["redeem_points"].choices = choices
            self.fields["redeem_points"].help_text = "Max 300 pts (RM 30.00) per booking."
        else:
            self.fields["redeem_points"].choices = [(0, "Unavailable (minimum 100 pts required)")]
            self.fields["redeem_points"].disabled = True
            self.fields["redeem_points"].help_text = "You need at least 100 pts to redeem a discount." 

    def clean(self):
        data = super().clean()
        start, end = data.get("check_in"), data.get("check_out")
        guests = data.get("guests")
        if self.room and guests and guests > self.room.room_type.capacity:
            self.add_error("guests", f"Maximum capacity for this room is {self.room.room_type.capacity} guests.")
        if start and end:
            for field, message in stay_date_errors(start, end):
                self.add_error(field, message)
            if self.room and Booking.objects.overlapping(start, end).filter(room=self.room).exists():
                self.add_error(None, "This room is already booked for the selected dates.")
            if BlockedDate.objects.filter(date__gte=start, date__lt=end).exists():
                self.add_error(None, "The selected period includes a blocked date.")
        return data


class PaymentForm(forms.Form):
    payment_method = forms.ChoiceField(choices=[c for c in Payment.METHOD_CHOICES if c[0] != "COUNTER"], initial="CARD", label="Payment method")
    email = forms.EmailField(required=True, label="Receipt email")
    card_name = forms.CharField(max_length=100, required=False, label="Name on card")
    card_number = forms.CharField(
        max_length=19, required=False, label="Card number (Demo only)",
        widget=forms.TextInput(attrs={"placeholder": "4242 4242 4242 4242"})
    )
    expiry = forms.CharField(
        max_length=7, required=False, label="MM / YY",
        widget=forms.TextInput(attrs={"placeholder": "12/28"})
    )
    cvc = forms.CharField(
        max_length=4, required=False, label="Security code",
        widget=forms.TextInput(attrs={"placeholder": "123"})
    )
    billing_country = forms.CharField(max_length=60, initial="Malaysia", label="Billing country")

    def clean(self):
        data = super().clean()
        if data.get("payment_method") == "CARD":
            digits = "".join(ch for ch in data.get("card_number", "") if ch.isdigit())
            if len(digits) < 12:
                self.add_error("card_number", "Please enter a valid demo card number (at least 12 digits).")
            if not data.get("card_name"):
                self.add_error("card_name", "Please enter the name on the card.")
        return data


def _validate_optional_phone(phone):
    phone = (phone or "").strip()
    if not phone:
        return ""
    digits = "".join(ch for ch in phone if ch.isdigit())
    if not re.fullmatch(r"[0-9+\-\s()]+", phone) or not (8 <= len(digits) <= 15):
        raise forms.ValidationError("Please enter a valid phone number (8–15 digits, e.g. +60 12-345 6789).")
    return phone


class RoomForm(forms.ModelForm):
    custom_price = forms.DecimalField(
        max_digits=8, decimal_places=2, required=False,
        min_value=Decimal("0.01"),
        label="Price per night (RM)",
        help_text="Leave blank to use the Room Type default price. Must be greater than RM 0.00.",
        widget=forms.NumberInput(attrs={"min": "0.01", "step": "0.01"}),
    )
    amenities_selected = forms.MultipleChoiceField(
        choices=[(name, name) for name, _ in Room.AMENITY_CHOICES],
        widget=forms.CheckboxSelectMultiple,
        required=False,
        label="Amenities",
    )

    class Meta:
        model = Room
        fields = ["number", "room_type", "custom_price", "description", "is_active"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance and self.instance.pk:
            self.fields["custom_price"].initial = self.instance.effective_price
            self.fields["description"].initial = self.instance.effective_description
            self.fields["amenities_selected"].initial = self.instance.amenities_list
        else:
            self.fields["amenities_selected"].initial = [
                "Wi-Fi in Public Areas", "Private parking - Free", "Restaurant"
            ]

    def clean_number(self):
        num = self.cleaned_data["number"].strip()
        if not num:
            raise forms.ValidationError("Room number is required.")
        return num

    def clean_custom_price(self):
        price = self.cleaned_data.get("custom_price")
        if price is not None and price <= Decimal("0"):
            raise forms.ValidationError("Price per night must be greater than RM 0.00.")
        return price

    def save(self, commit=True):
        room = super().save(commit=False)
        selected = self.cleaned_data.get("amenities_selected", [])
        room.amenities = ",".join(selected)
        if commit:
            room.save()
        return room


class ReviewForm(forms.ModelForm):
    rating = forms.ChoiceField(
        choices=[(5, "5 - Excellent"), (4, "4 - Good"), (3, "3 - Average"), (2, "2 - Fair"), (1, "1 - Poor")],
        label="Rating",
    )

    class Meta:
        model = Review
        fields = ["rating", "comment"]
        widgets = {
            "comment": forms.Textarea(attrs={"rows": 3, "placeholder": "Share your stay experience..."}),
        }


class BlockedDateForm(forms.ModelForm):
    class Meta:
        model = BlockedDate
        fields = ["date", "description"]
        widgets = {"date": forms.DateInput(attrs={"type": "date"})}


class PromoCodeForm(forms.ModelForm):
    class Meta:
        model = PromoCode
        fields = ["code", "discount_type", "discount_value", "expiry_date", "active"]
        widgets = {"expiry_date": forms.DateInput(attrs={"type": "date"})}

    def clean_code(self):
        code = self.cleaned_data["code"].strip().upper()
        if PromoCode.objects.filter(code__iexact=code).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError("This promo code already exists.")
        return code

    def clean(self):
        data = super().clean()
        value = data.get("discount_value")
        if value is not None:
            if value <= Decimal("0"):
                self.add_error("discount_value", "Discount must be more than 0.")
            elif data.get("discount_type") == "PERCENT" and value > Decimal("100"):
                self.add_error("discount_value", "Percentage cannot be more than 100.")
        return data


class StaffCreateForm(forms.Form):
    username = forms.CharField(max_length=150)
    first_name = forms.CharField(max_length=150, label="Full name")
    email = forms.EmailField()
    password = forms.CharField(widget=forms.PasswordInput, min_length=8)
    role = forms.ChoiceField(choices=StaffProfile.ROLE_CHOICES)
    department = forms.CharField(max_length=80, initial="Hotel Operations")
    phone = forms.CharField(max_length=30, required=False)

    def clean_username(self):
        u = self.cleaned_data["username"].strip()
        if User.objects.filter(username__iexact=u).exists():
            raise forms.ValidationError("This username is already taken.")
        return u

    def clean_first_name(self):
        name = self.cleaned_data["first_name"].strip()
        if not name:
            raise forms.ValidationError("Full name is required.")
        return name

    def clean_email(self):
        e = self.cleaned_data["email"].strip().lower()
        validate_email(e)
        if User.objects.filter(email__iexact=e).exists():
            raise forms.ValidationError("This email is already registered.")
        return e

    def clean_phone(self):
        return _validate_optional_phone(self.cleaned_data.get("phone"))


class StaffEditForm(forms.Form):
    first_name = forms.CharField(max_length=150, label="Full name")
    email = forms.EmailField()
    role = forms.ChoiceField(choices=StaffProfile.ROLE_CHOICES)
    department = forms.CharField(max_length=80)
    phone = forms.CharField(max_length=30, required=False)
    is_active = forms.BooleanField(required=False, label="Active Staff Account")

    def clean_first_name(self):
        name = self.cleaned_data["first_name"].strip()
        if not name:
            raise forms.ValidationError("Full name is required.")
        return name

    def clean_email(self):
        e = self.cleaned_data["email"].strip().lower()
        validate_email(e)
        return e

    def clean_phone(self):
        return _validate_optional_phone(self.cleaned_data.get("phone"))


class ForgotPasswordForm(forms.Form):
    email = forms.EmailField(
        label="Registered Email Address",
        widget=forms.EmailInput(attrs={"placeholder": "you@example.com"}),
    )


class ResetPasswordOTPForm(forms.Form):
    otp = forms.CharField(
        max_length=6,
        min_length=6,
        label="6-Digit OTP Code",
        widget=forms.TextInput(attrs={"placeholder": "Enter 6-digit OTP", "autocomplete": "one-time-code"}),
    )
    new_password1 = forms.CharField(
        label="New Password",
        widget=forms.PasswordInput(attrs={"placeholder": "At least 8 characters"}),
    )
    new_password2 = forms.CharField(
        label="Confirm New Password",
        widget=forms.PasswordInput(attrs={"placeholder": "Re-enter new password"}),
    )

    def clean(self):
        data = super().clean()
        p1, p2 = data.get("new_password1"), data.get("new_password2")
        if p1 and p2 and p1 != p2:
            self.add_error("new_password2", "The two password fields didn't match.")
        elif p1:
            validate_password(p1)
        return data


class RoomTypeForm(forms.ModelForm):
    class Meta:
        model = RoomType
        fields = ["name", "price", "capacity", "star_rating", "amenities", "description"]
        widgets = {
            "price": forms.NumberInput(attrs={"min": "0.01", "step": "0.01"}),
            "capacity": forms.NumberInput(attrs={"min": "1"}),
            "star_rating": forms.NumberInput(attrs={"min": "1", "max": "5"}),
        }

    def clean_price(self):
        price = self.cleaned_data.get("price")
        if price is None or price <= Decimal("0"):
            raise forms.ValidationError("Price must be greater than RM 0.00.")
        return price

    def clean_capacity(self):
        cap = self.cleaned_data.get("capacity")
        if cap is None or cap < 1:
            raise forms.ValidationError("Capacity must be at least 1 guest.")
        return cap


class CustomPasswordChangeForm(PasswordChangeForm):
    def clean(self):
        cleaned_data = super().clean()
        old_pw = cleaned_data.get("old_password")
        new_pw1 = cleaned_data.get("new_password1")
        new_pw2 = cleaned_data.get("new_password2")
        if old_pw and (new_pw1 == old_pw or new_pw2 == old_pw):
            raise forms.ValidationError("New password must be different from your current password.")
        return cleaned_data
