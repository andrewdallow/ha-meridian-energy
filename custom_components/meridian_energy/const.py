"""Constants for the Meridian Energy integration."""

from datetime import timedelta
from zoneinfo import ZoneInfo

from homeassistant.const import Platform

DOMAIN = "meridian_energy"
SENSOR_NAME = "Meridian Energy"

PLATFORMS = [
    Platform.SENSOR,
]

TIMEZONE = ZoneInfo("Pacific/Auckland")
UPDATE_INTERVAL = timedelta(hours=3)
# Raise a repair issue when the newest imported hour is older than this.
# Meridian data normally arrives about a day late.
STALE_AFTER = timedelta(days=4)

# Config entry keys
CONF_REFRESH_TOKEN = "refresh_token"
CONF_ACCOUNT_NUMBER = "account_number"
CONF_PROPERTY_ID = "property_id"
CONF_ICP = "icp"
CONF_CODE = "code"

# Endpoints used by the MyMeridian app (app.meridianenergy.nz)
AUTH_URL = "https://auth.meridianenergy.nz/cf"
GRAPHQL_URL = "https://api.meridianenergy.nz/v1/graphql/"
FIREBASE_API_KEY = "AIzaSyCYCKXQhGmo7haJxAAyO_7mIPrV7jtxsK8"
FIREBASE_SIGN_IN_URL = (
    "https://identitytoolkit.googleapis.com/v1/accounts:signInWithCustomToken"
)
FIREBASE_REFRESH_URL = "https://securetoken.googleapis.com/v1/token"
BRAND = "meridian"
SITE_ORIGIN = "https://app.meridianenergy.nz"

# Long-term statistics
STAT_CONSUMPTION = f"{DOMAIN}:consumption"
STAT_COST = f"{DOMAIN}:cost"
STAT_FIXED_COST = f"{DOMAIN}:fixed_cost"
STAT_TOTAL_COST = f"{DOMAIN}:total_cost"
# Day/night statistics written by version 2.x; read only to know where they stop.
LEGACY_STATS = (f"{DOMAIN}:consumption_day", f"{DOMAIN}:consumption_night")

# How far back to import on a fresh install with no earlier statistics.
INITIAL_HISTORY = timedelta(days=365)
# Days requested per API call (the API returns at most 1000 rows per page).
FETCH_WINDOW_DAYS = 31
PAGE_SIZE = 1000
