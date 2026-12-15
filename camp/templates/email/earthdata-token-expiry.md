{% load sjvair %}## The TEMPO Earthdata token expires in {{ days_left }} day{{ days_left|pluralize }}

Run `heroku run python manage.py renew_earthdata_token` to renew it.

TEMPO ingestion will silently stop working once it expires.
