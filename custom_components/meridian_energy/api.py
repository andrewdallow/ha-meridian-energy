"""Client for the MyMeridian API (Kraken GraphQL behind Firebase sign-in)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
import logging
import time
from typing import Any
import uuid

import aiohttp

from .const import (
    AUTH_URL,
    BRAND,
    FIREBASE_API_KEY,
    FIREBASE_REFRESH_URL,
    FIREBASE_SIGN_IN_URL,
    GRAPHQL_URL,
    PAGE_SIZE,
    SITE_ORIGIN,
)

_LOGGER = logging.getLogger(__name__)

TIMEOUT = aiohttp.ClientTimeout(total=60)
SITE_HEADERS = {"Origin": SITE_ORIGIN, "Referer": f"{SITE_ORIGIN}/"}
AUTH_HEADERS = {**SITE_HEADERS, "X-Client-Platform": "web"}
# Refresh the ID token this many seconds before Firebase says it expires.
TOKEN_MARGIN = 120

ACCOUNTS_QUERY = """
query GetAccounts {
  viewer {
    accounts {
      number
      status
      ... on AccountType {
        properties {
          id
          address
          meterPoints { marketIdentifier }
        }
      }
    }
  }
}
"""

MEASUREMENTS_QUERY = """
query GetMeasurements(
  $accountNumber: String!
  $propertyId: ID!
  $startOn: Date
  $endOn: Date
  $first: Int
  $after: String
  $marketSupplyPointId: String
) {
  account(accountNumber: $accountNumber) {
    property(id: $propertyId) {
      measurements(
        startOn: $startOn
        endOn: $endOn
        first: $first
        after: $after
        timezone: "Pacific/Auckland"
        utilityFilters: [{
          electricityFilters: {
            readingFrequencyType: HOUR_INTERVAL
            readingDirection: CONSUMPTION
            marketSupplyPointId: $marketSupplyPointId
          }
        }]
      ) {
        pageInfo { hasNextPage endCursor }
        edges {
          node {
            value
            unit
            ... on IntervalMeasurementType { startAt endAt }
            metaData {
              utilityFilters {
                ... on ElectricityFiltersOutput { readingQuality }
              }
              statistics {
                type
                costInclTax { estimatedAmount }
              }
            }
          }
        }
      }
    }
  }
}
"""

# Kraken error codes that mean the token was not accepted.
KRAKEN_AUTH_ERRORS = {"KT-CT-1111", "KT-CT-1112", "KT-CT-1124", "KT-CT-1139"}


class MeridianError(Exception):
    """Base error for the Meridian API."""


class MeridianAuthError(MeridianError):
    """Sign-in failed or the stored sign-in is no longer valid."""


class MeridianCodeError(MeridianAuthError):
    """The emailed code was wrong or has expired."""


class MeridianApiError(MeridianError):
    """The API could not be reached or returned an error."""


@dataclass(frozen=True)
class MeridianProperty:
    """A property (ICP) on a Meridian account."""

    account_number: str
    property_id: str
    icp: str | None
    address: str


@dataclass(frozen=True)
class HourlyReading:
    """One hour of consumption."""

    start: datetime
    kwh: float
    actual: bool
    # Energy cost in NZD including GST, when Meridian provides it.
    cost: float | None


async def _post(
    session: aiohttp.ClientSession,
    url: str,
    *,
    json: dict[str, Any] | None = None,
    data: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, Any]:
    """POST and return the status and decoded JSON (or text) body."""
    try:
        async with session.post(
            url, json=json, data=data, headers=headers, timeout=TIMEOUT
        ) as resp:
            try:
                body = await resp.json(content_type=None)
            except ValueError:
                body = await resp.text()
            return resp.status, body
    except (aiohttp.ClientError, TimeoutError) as err:
        raise MeridianApiError(f"Could not reach {url}: {err}") from err


def _firebase_error(body: Any) -> str:
    if isinstance(body, dict):
        return str(body.get("error", {}).get("message", body))
    return str(body)


async def async_request_code(session: aiohttp.ClientSession, email: str) -> str:
    """Ask Meridian to email a sign-in code. Returns the journey id for verify."""
    journey_id = str(uuid.uuid4())
    status, body = await _post(
        session,
        f"{AUTH_URL}/email-connector",
        json={
            "email": email,
            "brand": BRAND,
            "redirectUrl": f"{SITE_ORIGIN}/login",
            "journeyId": journey_id,
            "otpEnabled": True,
        },
        headers=AUTH_HEADERS,
    )
    if status in (403, 404):
        raise MeridianAuthError(f"No Meridian login for this email ({status})")
    if status >= 400:
        raise MeridianApiError(f"Requesting a code failed: {status} {body}")
    return journey_id


async def async_verify_code(
    session: aiohttp.ClientSession, email: str, code: str, journey_id: str
) -> str:
    """Swap an emailed code for a long-lived Firebase refresh token."""
    status, body = await _post(
        session,
        f"{AUTH_URL}/email-otp-authenticator",
        json={"email": email, "otp": code, "brand": BRAND, "journeyId": journey_id},
        headers=AUTH_HEADERS,
    )
    if status >= 500:
        raise MeridianApiError(f"Verifying the code failed: {status} {body}")
    if status >= 400 or not isinstance(body, dict) or "customToken" not in body:
        raise MeridianCodeError(f"Code not accepted: {status} {body}")

    status, body = await _post(
        session,
        f"{FIREBASE_SIGN_IN_URL}?key={FIREBASE_API_KEY}",
        json={"token": body["customToken"], "returnSecureToken": True},
        headers=SITE_HEADERS,
    )
    if status >= 400 or "refreshToken" not in body:
        raise MeridianAuthError(f"Firebase sign-in failed: {_firebase_error(body)}")
    return body["refreshToken"]


class MeridianEnergyApi:
    """Signed-in client for the Meridian data API."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        refresh_token: str,
        on_refresh_token: Callable[[str], None] | None = None,
    ) -> None:
        """Initialise with a Firebase refresh token."""
        self._session = session
        self._refresh_token = refresh_token
        self._on_refresh_token = on_refresh_token
        self._id_token: str | None = None
        self._expires_at = 0.0

    @property
    def refresh_token(self) -> str:
        """Return the current refresh token."""
        return self._refresh_token

    async def _async_refresh(self) -> None:
        status, body = await _post(
            self._session,
            f"{FIREBASE_REFRESH_URL}?key={FIREBASE_API_KEY}",
            data={"grant_type": "refresh_token", "refresh_token": self._refresh_token},
            headers=SITE_HEADERS,
        )
        if status >= 500:
            raise MeridianApiError(f"Token refresh failed: {status}")
        if status >= 400 or "id_token" not in body:
            raise MeridianAuthError(f"Sign-in expired: {_firebase_error(body)}")
        self._id_token = body["id_token"]
        self._expires_at = time.monotonic() + int(body.get("expires_in", 3600))
        new_refresh = body.get("refresh_token")
        if new_refresh and new_refresh != self._refresh_token:
            self._refresh_token = new_refresh
            if self._on_refresh_token:
                self._on_refresh_token(new_refresh)

    async def _async_id_token(self, force: bool = False) -> str:
        if force or not self._id_token or time.monotonic() > self._expires_at - TOKEN_MARGIN:
            await self._async_refresh()
        assert self._id_token
        return self._id_token

    async def async_graphql(
        self, query: str, variables: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Run a GraphQL query, refreshing the token once if it is rejected."""
        for attempt in range(2):
            token = await self._async_id_token(force=attempt > 0)
            status, body = await _post(
                self._session,
                GRAPHQL_URL,
                json={"query": query, "variables": variables or {}},
                headers={**SITE_HEADERS, "Authorization": token},
            )
            if status in (401, 403):
                continue
            if status >= 400 or not isinstance(body, dict):
                raise MeridianApiError(f"API error: {status} {body}")
            errors = body.get("errors") or []
            codes = {(e.get("extensions") or {}).get("errorCode") for e in errors}
            if codes & KRAKEN_AUTH_ERRORS:
                continue
            if errors:
                raise MeridianApiError(
                    "; ".join(str(e.get("message")) for e in errors)
                )
            return body["data"]
        raise MeridianAuthError("The API rejected the sign-in token")

    async def async_get_properties(self) -> list[MeridianProperty]:
        """Return every property on the signed-in user's accounts."""
        data = await self.async_graphql(ACCOUNTS_QUERY)
        result = []
        for account in data["viewer"]["accounts"]:
            for prop in account.get("properties") or []:
                meters = prop.get("meterPoints") or []
                result.append(
                    MeridianProperty(
                        account_number=account["number"],
                        property_id=str(prop["id"]),
                        icp=meters[0]["marketIdentifier"] if meters else None,
                        address=prop.get("address") or "",
                    )
                )
        return result

    async def async_get_hourly_usage(
        self,
        account_number: str,
        property_id: str,
        start: date,
        end: date,
        icp: str | None = None,
    ) -> list[HourlyReading]:
        """Return hourly readings for the local dates start..end, inclusive."""
        readings: list[HourlyReading] = []
        after: str | None = None
        while True:
            data = await self.async_graphql(
                MEASUREMENTS_QUERY,
                {
                    "accountNumber": account_number,
                    "propertyId": property_id,
                    "startOn": start.isoformat(),
                    "endOn": end.isoformat(),
                    "first": PAGE_SIZE,
                    "after": after,
                    "marketSupplyPointId": icp,
                },
            )
            conn = data["account"]["property"]["measurements"]
            readings.extend(_parse_reading(edge["node"]) for edge in conn["edges"])
            page = conn["pageInfo"]
            if not page["hasNextPage"]:
                break
            after = page["endCursor"]
        return sorted(readings, key=lambda r: r.start)


def _parse_reading(node: dict[str, Any]) -> HourlyReading:
    meta = node.get("metaData") or {}
    quality = (meta.get("utilityFilters") or {}).get("readingQuality")
    cost = None
    for stat in meta.get("statistics") or []:
        if stat.get("type") == "CONSUMPTION_COST":
            amount = (stat.get("costInclTax") or {}).get("estimatedAmount")
            if amount is not None:
                # Meridian reports cents.
                cost = (cost or 0.0) + float(amount) / 100
    kwh = float(node["value"])
    if (node.get("unit") or "kwh").lower() == "wh":
        kwh /= 1000
    return HourlyReading(
        start=datetime.fromisoformat(node["startAt"]),
        kwh=kwh,
        actual=quality == "ACTUAL",
        cost=cost,
    )
