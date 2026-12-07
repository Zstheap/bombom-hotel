from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import path, include, re_path
from django.views.static import serve
from hotel import views
from hotel.forms import EmailOrUsernameAuthenticationForm

urlpatterns = [
    path("django-admin/", admin.site.urls),
    path("", views.home, name="home"),
    path(
        "accounts/login/",
        views.ThrottledLoginView.as_view(authentication_form=EmailOrUsernameAuthenticationForm),
        name="login",
    ),
    path("accounts/", include("django.contrib.auth.urls")),
    path("register/", views.register, name="register"),
    path("profile/", views.profile, name="profile"),
    path("profile/edit/", views.edit_profile, name="edit_profile"),
    path("profile/password/", views.change_password, name="change_password"),
    path("profile/delete/", views.delete_account, name="delete_account"),
    path("accounts/forgot-password/", views.forgot_password, name="forgot_password"),
    path("accounts/reset-password-otp/", views.reset_password_otp, name="reset_password_otp"),
    path("profile/email/send/", views.send_verification, name="send_verification"),
    path("profile/email/verify/<str:token>/", views.verify_email, name="verify_email"),
    path("rooms/", views.rooms, name="rooms"),
    path("booking/<int:booking_id>/review/", views.add_review, name="add_review"),
    path("book/<int:room_id>/", views.book_room, name="book_room"),
    path("booking/<int:booking_id>/", views.booking_detail, name="booking_detail"),
    path("booking/<int:booking_id>/qr/", views.booking_qr, name="booking_qr"),
    path("booking/<int:booking_id>/cancel/", views.cancel_booking, name="cancel_booking"),
    path("booking/<int:booking_id>/pay/", views.pay_booking, name="pay_booking"),
    path("booking/<int:booking_id>/pay/stripe/", views.stripe_checkout, name="stripe_checkout"),
    path("booking/<int:booking_id>/pay/stripe/success/", views.stripe_success, name="stripe_success"),
    path("my-bookings/", views.my_bookings, name="my_bookings"),
    path("admin-panel/", views.admin_dashboard, name="admin_dashboard"),
    path("admin-panel/reservations/", views.admin_reservations, name="admin_reservations"),
    path("admin-panel/calendar/", views.room_calendar, name="room_calendar"),
    path("admin-panel/calendar/action/", views.calendar_quick_action, name="calendar_quick_action"),
    path("admin-panel/housekeeping/", views.manage_housekeeping, name="manage_housekeeping"),
    path("admin-panel/housekeeping/<int:room_id>/", views.update_housekeeping, name="update_housekeeping"),
    path("admin-panel/rooms/", views.manage_rooms, name="manage_rooms"),
    path("admin-panel/rooms/add/", views.add_room, name="add_room"),
    path("admin-panel/rooms/<int:room_id>/edit/", views.edit_room, name="edit_room"),
    path("admin-panel/rooms/<int:room_id>/delete/", views.delete_room, name="delete_room"),
    path("admin-panel/room-types/", views.manage_room_types, name="manage_room_types"),
    path("admin-panel/room-types/<int:type_id>/edit/", views.edit_room_type, name="edit_room_type"),
    path("admin-panel/room-types/<int:type_id>/delete/", views.delete_room_type, name="delete_room_type"),
    path("admin-panel/rooms/gallery/<int:image_id>/delete/", views.delete_room_image, name="delete_room_image"),
    path("admin-panel/promos/", views.manage_promos, name="manage_promos"),
    path("admin-panel/promos/<int:promo_id>/edit/", views.edit_promo, name="edit_promo"),
    path("admin-panel/promos/<int:promo_id>/toggle/", views.toggle_promo, name="toggle_promo"),
    path("admin-panel/promos/<int:promo_id>/delete/", views.delete_promo, name="delete_promo"),
    path("reviews/<int:review_id>/delete/", views.delete_review, name="delete_review"),
    path("admin-panel/booking/<int:booking_id>/", views.admin_booking, name="admin_booking"),
    path("admin-panel/report/", views.admin_report, name="admin_report"),
    path("admin-panel/send-reminders/", views.admin_send_reminders, name="admin_send_reminders"),
    path("admin-panel/staff/", views.manage_staff, name="manage_staff"),
    path("admin-panel/staff/add/", views.add_staff, name="add_staff"),
    path("admin-panel/staff/<int:user_id>/edit/", views.edit_staff, name="edit_staff"),
    path("admin-panel/staff/<int:user_id>/toggle/", views.toggle_staff, name="toggle_staff"),
    path("admin-panel/staff/<int:user_id>/delete/", views.delete_staff, name="delete_staff"),
]

urlpatterns += [
    re_path(r"^media/(?P<path>.*)$", serve, {"document_root": settings.MEDIA_ROOT}),
]
