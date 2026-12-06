#!/usr/bin/env bash
set -o errexit

pip install -r requirements.txt
python manage.py collectstatic --no-input
rm -f db.sqlite3
rm -f hotel/migrations/0*.py
python manage.py makemigrations hotel
python manage.py migrate
python manage.py seed_hotel
