"""Tests for the Meridian API client."""

from datetime import date
from functools import partial
import re
from unittest.mock import Mock

import aiohttp
from aioresponses import aioresponses
import pytest

from custom_components.meridian_energy.api import (
    MeridianApiError,
    MeridianAuthError,
    MeridianCodeError,
    MeridianEnergyApi,
    async_request_code,
    async_verify_code,
)
from custom_components.meridian_energy.const import (
    AUTH_URL,
    FIREBASE_REFRESH_URL,
    FIREBASE_SIGN_IN_URL,
    GRAPHQL_URL,
)
from tests.conftest import measurement

REFRESH = re.compile(re.escape(FIREBASE_REFRESH_URL) + r".*")
SIGN_IN = re.compile(re.escape(FIREBASE_SIGN_IN_URL) + r".*")


@pytest.fixture(autouse=True)
def aiohttp_314_responses(monkeypatch):
    """Let aioresponses 0.7.9 build responses on aiohttp 3.14.

    aiohttp 3.14 made stream_writer a required argument and aioresponses doesn't
    pass it. Remove this once an aioresponses release does.
    """
    monkeypatch.setattr(
        "aioresponses.core.ClientResponse",
        partial(aiohttp.ClientResponse, stream_writer=Mock(output_size=0)),
    )


@pytest.fixture
async def session():
    """Return an aiohttp session."""
    async with aiohttp.ClientSession() as s:
        yield s


def refresh_ok(mock, token="id-1", refresh="refresh-1"):
    """Queue a successful token refresh."""
    mock.post(
        REFRESH,
        payload={"id_token": token, "expires_in": "3600", "refresh_token": refresh},
    )


async def test_request_code_sends_email(session):
    """A code request posts the email and returns a journey id."""
    with aioresponses() as m:
        m.post(f"{AUTH_URL}/email-connector", status=200, body="sent")
        journey = await async_request_code(session, "me@example.com")
        call = list(m.requests.values())[0][0]
    assert len(journey) == 36
    assert call.kwargs["json"]["email"] == "me@example.com"
    assert call.kwargs["json"]["otpEnabled"] is True
    assert call.kwargs["json"]["journeyId"] == journey


async def test_request_code_unknown_email(session):
    """A 404 means Meridian has no login for the email."""
    with aioresponses() as m:
        m.post(f"{AUTH_URL}/email-connector", status=404)
        with pytest.raises(MeridianAuthError):
            await async_request_code(session, "nobody@example.com")


async def test_verify_code_returns_refresh_token(session):
    """A good code is swapped for a Firebase refresh token."""
    with aioresponses() as m:
        m.post(f"{AUTH_URL}/email-otp-authenticator", payload={"customToken": "ct"})
        m.post(SIGN_IN, payload={"idToken": "id", "refreshToken": "rt", "expiresIn": "3600"})
        assert await async_verify_code(session, "me@example.com", "123456", "j") == "rt"


async def test_verify_code_wrong_code(session):
    """A rejected code raises MeridianCodeError."""
    with aioresponses() as m:
        m.post(f"{AUTH_URL}/email-otp-authenticator", status=400, payload={"error": "bad"})
        with pytest.raises(MeridianCodeError):
            await async_verify_code(session, "me@example.com", "000000", "j")


async def test_graphql_sends_raw_id_token(session):
    """The ID token goes in Authorization without a Bearer prefix."""
    with aioresponses() as m:
        refresh_ok(m)
        m.post(GRAPHQL_URL, payload={"data": {"ok": True}})
        api = MeridianEnergyApi(session, "refresh-1")
        assert await api.async_graphql("{ok}") == {"ok": True}
        gql_call = [v for k, v in m.requests.items() if str(k[1]) == GRAPHQL_URL][0][0]
    assert gql_call.kwargs["headers"]["Authorization"] == "id-1"


async def test_rotated_refresh_token_is_reported(session):
    """A new refresh token from Firebase is passed to the callback."""
    saved = []
    with aioresponses() as m:
        refresh_ok(m, refresh="refresh-2")
        m.post(GRAPHQL_URL, payload={"data": {}})
        api = MeridianEnergyApi(session, "refresh-1", saved.append)
        await api.async_graphql("{x}")
    assert saved == ["refresh-2"]
    assert api.refresh_token == "refresh-2"


async def test_expired_refresh_token_raises_auth_error(session):
    """A refresh token Firebase rejects means the user must sign in again."""
    with aioresponses() as m:
        m.post(REFRESH, status=400, payload={"error": {"message": "TOKEN_EXPIRED"}})
        api = MeridianEnergyApi(session, "old")
        with pytest.raises(MeridianAuthError):
            await api.async_graphql("{x}")


async def test_kraken_auth_error_retries_with_new_token(session):
    """A Kraken JWT error refreshes the token and retries once."""
    with aioresponses() as m:
        refresh_ok(m, token="id-1")
        m.post(GRAPHQL_URL, payload={"errors": [{"message": "expired", "extensions": {"errorCode": "KT-CT-1124"}}]})
        refresh_ok(m, token="id-2")
        m.post(GRAPHQL_URL, payload={"data": {"ok": 1}})
        api = MeridianEnergyApi(session, "refresh-1")
        assert await api.async_graphql("{ok}") == {"ok": 1}


async def test_other_graphql_errors_raise_api_error(session):
    """Non-auth GraphQL errors raise MeridianApiError."""
    with aioresponses() as m:
        refresh_ok(m)
        m.post(GRAPHQL_URL, payload={"errors": [{"message": "Invalid pagination parameters."}]})
        api = MeridianEnergyApi(session, "refresh-1")
        with pytest.raises(MeridianApiError):
            await api.async_graphql("{x}")


async def test_get_properties(session):
    """Accounts and properties are flattened."""
    accounts = {
        "viewer": {
            "accounts": [
                {
                    "number": "A-123",
                    "status": "ACTIVE",
                    "properties": [
                        {"id": 42, "address": "1 Main St", "meterPoints": [{"marketIdentifier": "ICP1"}]}
                    ],
                }
            ]
        }
    }
    with aioresponses() as m:
        refresh_ok(m)
        m.post(GRAPHQL_URL, payload={"data": accounts})
        props = await MeridianEnergyApi(session, "r").async_get_properties()
    assert len(props) == 1
    assert props[0].account_number == "A-123"
    assert props[0].property_id == "42"
    assert props[0].icp == "ICP1"


def page(edges, has_next=False, cursor=None):
    """Build a measurements response page."""
    return {
        "data": {
            "account": {
                "property": {
                    "measurements": {
                        "pageInfo": {"hasNextPage": has_next, "endCursor": cursor},
                        "edges": edges,
                    }
                }
            }
        }
    }


async def test_hourly_usage_pages_and_parses(session):
    """Pages are followed and readings parsed, cost converted from cents."""
    with aioresponses() as m:
        refresh_ok(m)
        m.post(GRAPHQL_URL, payload=page([measurement("2026-12-10T01:00:00+13:00", 1.646, cost_cents=40.58)], True, "c1"))
        m.post(GRAPHQL_URL, payload=page([measurement("2026-12-10T00:00:00+13:00", 1.42, "ESTIMATE")]))
        readings = await MeridianEnergyApi(session, "r").async_get_hourly_usage(
            "A-123", "42", date(2026, 12, 10), date(2026, 12, 10)
        )
    assert [r.kwh for r in readings] == [1.42, 1.646]
    assert readings[0].actual is False
    assert readings[0].cost is None
    assert readings[1].actual is True
    assert readings[1].cost == pytest.approx(0.4058)
    assert readings[1].start.utcoffset().total_seconds() == 13 * 3600


async def test_hourly_reading_includes_fixed_charge(session):
    """The standing charge is parsed as the hour's fixed cost."""
    with aioresponses() as m:
        refresh_ok(m)
        m.post(GRAPHQL_URL, payload=page([measurement("2026-12-10T01:00:00+13:00", 1.0, cost_cents=24.66)]))
        readings = await MeridianEnergyApi(session, "r").async_get_hourly_usage(
            "A-123", "42", date(2026, 12, 10), date(2026, 12, 10)
        )
    assert readings[0].fixed_cost == pytest.approx(0.162)


async def test_daily_usage_adds_energy_and_fixed_cost(session):
    """Daily cost is energy plus the fixed charge, estimates flagged."""
    edges = [
        measurement("2026-12-15T00:00:00+13:00", 38.5, "ESTIMATE", cost_cents=950.02),
        measurement("2026-12-14T00:00:00+13:00", 30.8, cost_cents=759.92),
    ]
    with aioresponses() as m:
        refresh_ok(m)
        m.post(GRAPHQL_URL, payload=page(edges))
        days = await MeridianEnergyApi(session, "r").async_get_daily_usage(
            "A-123", "42", date(2026, 12, 14), date(2026, 12, 15)
        )
    assert [d.day for d in days] == [date(2026, 12, 14), date(2026, 12, 15)]
    assert days[0].cost == pytest.approx(7.5992 + 0.162)
    assert days[1].actual is False


async def test_billing(session):
    """Balance, payments, last bill and the current charging period are parsed."""
    account = {
        "balance": -39399,
        "payments": {"edges": [
            {"node": {"amount": 39399, "paymentDate": "2026-12-29", "status": "REQUESTED"}},
            {"node": {"amount": 42005, "paymentDate": "2026-11-27", "status": "CLEARED"}},
        ]},
        "bills": {"edges": [{"node": {"fromDate": "2026-11-13", "toDate": "2026-12-12", "issuedDate": "2026-12-13"}}]},
        "agreements": [
            {"isActive": False, "chargingPeriods": {"edges": []}},
            {"isActive": True, "chargingPeriods": {"edges": [
                {"node": {"fromDate": "2026-12-11T11:00:00+00:00", "toDate": "2027-01-12T00:00:00+13:00"}},
                {"node": {"fromDate": "2026-11-11T11:00:00+00:00", "toDate": "2026-12-11T11:00:00+00:00"}},
            ]}},
        ],
    }
    with aioresponses() as m:
        refresh_ok(m)
        m.post(GRAPHQL_URL, payload={"data": {"account": account}})
        billing = await MeridianEnergyApi(session, "r").async_get_billing("A-123", date(2026, 12, 15))
    assert billing.balance == -393.99
    assert billing.payments[0].amount == 393.99
    assert billing.payments[0].date == date(2026, 12, 29)
    assert billing.last_bill_issued == date(2026, 12, 13)
    assert billing.period_start == date(2026, 12, 12)
    assert billing.period_end == date(2027, 1, 11)
