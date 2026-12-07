# BOMBOM HOTEL Reservation & Management System (Django)

A Python/Django web application aligned with the AMCS2194 Mini Project specification.

## Features
- **Member & Profile Management**: Registration, login, logout, and `My Profile` editing
- **Room Search & Filtering**: Search by room number/type, category, min/max price, guest capacity, and price sorting
- **Reservation & Validation**: Date conflict checking, blocked-date checking, guest capacity limits, and `SAVE10` (10% off) promo code
- **Booking Cancellation**: Customers can cancel pending bookings before payment; staff can cancel paid bookings (payment marked refunded, points reversed)
- **Booking Rules**: Unpaid bookings expire after 30 minutes; at most 2 unpaid bookings per member; status flow is Pending → Paid → Checked in → Checked out
- **Sandbox Payment & Receipts**: Demo checkout (Card / Apple Pay / Link) generating a `Payment` record and receipt number
- **Staff Dashboard & Reports**: Check-in / Check-out status management, room management, and CSV booking report export
- **Dark Mode**: Built-in light/dark theme toggle

## Setup & Run (Windows PowerShell)
1. Open the inner `HotelReservationDjango` folder (where `manage.py` is located).
2. Create and activate a virtual environment:
   ```powershell
   py -m venv .venv
   .\.venv\Scripts\Activate.ps1
   py -m pip install -r requirements.txt
   ```
3. Initialize database and sample data (first time only):
   ```powershell
   py manage.py migrate
   py manage.py seed_hotel
   ```
4. Start the server:
   ```powershell
   py manage.py runserver
   ```
5. Open http://127.0.0.1:8000/

## Loyalty and Email
- Points are awarded when a booking is checked out. Spending points does not lower the level.
- Staff can check a guest in or out only on or after the check-in date.
- Level 2 (3 completed stays or 500 lifetime pts): priority check-in. Level 3 (6 stays or 1500 pts): welcome amenity and late check-out.
- Email verification links are printed in the terminal unless `EMAIL_HOST`, `EMAIL_HOST_USER` and `EMAIL_HOST_PASSWORD` are set.

## Run Tests
```powershell
py manage.py test hotel
```

## Demo Accounts
- Admin: `admin` / `Admin12345!`
- Member: `alice` / `Member12345!`
- Promo Code: `SAVE10` (10% off)


## Staff roles

| Role | Can use |
|---|---|
| Administrator / superuser | everything, including staff, room types and deleting rooms |
| Front Desk, Reception | dashboard, booking status changes, reminders, rooms (view), reviews |
| Housekeeping | rooms (view) |
| Accounting | dashboard, CSV report |
| Marketing | dashboard, rooms (view and edit), promo codes, reviews |

Only a superuser can edit, deactivate or delete a superuser account.

## Security notes

- Sign-in and password-reset limits are kept in Django's cache. The default cache is per process; use a shared
  cache (Redis or Memcached) when running more than one server process.
- Behind a reverse proxy, make sure `REMOTE_ADDR` is the real client address, or the per-IP limits will count the proxy.
- Closing a member account keeps bookings and payments but removes the personal details.
- Run `py manage.py send_checkin_reminders` from a daily scheduler; failed emails stay unsent and are retried.


## Cloud Deployment (Render / Railway)
1. Push this `HotelReservationDjango` project to a GitHub repository.
2. Create a new **Web Service** on Render (or Railway) connected to that repo:
   - **Build Command**: `bash build.sh`
   - **Start Command**: `gunicorn hotel_project.wsgi:application --bind 0.0.0.0:$PORT`
3. Set Environment Variables in the platform dashboard:
   - `DJANGO_DEBUG`: `False`
   - `DJANGO_SECRET_KEY`: (any long random string)
   - `DJANGO_ALLOWED_HOSTS`: `your-app-name.onrender.com`
   - `EMAIL_HOST`: `smtp.gmail.com`
   - `EMAIL_HOST_USER`: your Gmail address
   - `EMAIL_HOST_PASSWORD`: your 16-char Google App Password
   - `STRIPE_SECRET_KEY`: `sk_test_...`
