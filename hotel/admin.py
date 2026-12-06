from django.contrib import admin
from .models import (
    LoyaltyAccount, LoyaltyTransaction, RoomType, Room, RoomImage,
    Booking, PromoCode, Payment, BlockedDate, Review, StaffProfile, StaffActivityLog
)

admin.site.register(LoyaltyAccount)
admin.site.register(LoyaltyTransaction)
admin.site.register(RoomType)
admin.site.register(Room)
admin.site.register(RoomImage)
admin.site.register(Booking)
admin.site.register(PromoCode)
admin.site.register(Payment)
admin.site.register(BlockedDate)
admin.site.register(Review)
admin.site.register(StaffProfile)
admin.site.register(StaffActivityLog)
