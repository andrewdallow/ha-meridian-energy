"""End-to-end tests in a real Home Assistant with the recorder."""

from datetime import date, datetime, timedelta
import json
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant import config_entries
from homeassistant.components.recorder.statistics import get_last_statistics
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.recorder.common import (
    async_wait_recording_done,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)

from custom_components.meridian_energy.api import MeridianProperty
from custom_components.meridian_energy.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.meridian_energy.const import (
    DOMAIN,
    FIREBASE_API_KEY,
    FIREBASE_REFRESH_URL,
    GRAPHQL_URL,
    STAT_CONSUMPTION,
    STAT_COST,
    STAT_FIXED_COST,
    STAT_TOTAL_COST,
    TIMEZONE,
)

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=TIMEZONE)
ENTRY_DATA = {
    "email": "me@example.com",
    "refresh_token": "refresh-1",
    "account_number": "A-123",
    "property_id": "42",
    "icp": "0000123456AB123",
}
# Actual reads from 13 Dec 00:00 to 14 Dec 23:00, then today's estimates.
FIRST_HOUR = datetime(2026, 12, 13, 0, tzinfo=TIMEZONE)


def hourly_node(start: datetime, quality: str) -> dict:
    """Return one hourly node: 1.5 kWh at 24.66 c/kWh plus 16.2 c fixed."""
    return {
        "node": {
            "value": "1.5",
            "unit": "kwh",
            "startAt": start.isoformat(),
            "endAt": (start + timedelta(hours=1)).isoformat(),
            "metaData": {
                "utilityFilters": {"readingQuality": quality},
                "statistics": [
                    {"type": "STANDING_CHARGE_COST", "costInclTax": {"estimatedAmount": "16.2"}},
                    {"type": "CONSUMPTION_COST", "costInclTax": {"estimatedAmount": "36.99"}},
                ],
            },
        }
    }


def hourly_nodes(start_on: str, end_on: str) -> list[dict]:
    """Return the hourly nodes between two local dates, inclusive."""
    nodes = []
    hour = FIRST_HOUR
    while hour < NOW:
        if date.fromisoformat(start_on) <= hour.date() <= date.fromisoformat(end_on):
            nodes.append(hourly_node(hour, "ACTUAL" if hour.date() < NOW.date() else "ESTIMATE"))
        hour += timedelta(hours=1)
    return nodes


BILLING = {
    "balance": -39399,
    "payments": {"edges": [
        {"node": {"amount": 39399, "paymentDate": "2026-12-29", "status": "REQUESTED"}},
        {"node": {"amount": 42005, "paymentDate": "2026-11-27", "status": "CLEARED"}},
    ]},
    "bills": {"edges": [{"node": {"fromDate": "2026-11-13", "toDate": "2026-12-12", "issuedDate": "2026-12-13"}}]},
    "agreements": [{"isActive": True, "chargingPeriods": {"edges": [
        {"node": {"fromDate": "2026-12-11T11:00:00+00:00", "toDate": "2027-01-12T00:00:00+13:00"}},
    ]}}],
}


def daily_nodes() -> list[dict]:
    """Return the current period: 31 days at $12 each, actual up to yesterday."""
    nodes = []
    day = date(2026, 12, 12)
    while day <= date(2027, 1, 11):
        nodes.append({"node": {
            "value": "30", "unit": "kwh",
            "startAt": datetime(day.year, day.month, day.day, tzinfo=TIMEZONE).isoformat(),
            "metaData": {
                "utilityFilters": {"readingQuality": "ACTUAL" if day < NOW.date() else "ESTIMATE"},
                "statistics": [
                    {"type": "STANDING_CHARGE_COST", "costInclTax": {"estimatedAmount": "389"}},
                    {"type": "CONSUMPTION_COST", "costInclTax": {"estimatedAmount": "811"}},
                ],
            },
        }})
        day += timedelta(days=1)
    return nodes


def measurements(edges: list[dict]) -> dict:
    """Wrap nodes as a measurements response."""
    return {"data": {"account": {"property": {"measurements": {
        "pageInfo": {"hasNextPage": False, "endCursor": None}, "edges": edges}}}}}


async def graphql(method, url, data):
    """Answer the integration's GraphQL queries."""
    query, variables = data["query"], data.get("variables") or {}
    if "GetDailyMeasurements" in query:
        body = measurements(daily_nodes())
    elif "GetMeasurements" in query:
        body = measurements(hourly_nodes(variables["startOn"], variables["endOn"]))
    elif "GetBilling" in query:
        body = {"data": {"account": BILLING}}
    else:
        raise AssertionError(f"Unexpected query {query[:40]}")
    return AiohttpClientMockResponse(method, url, json=body)


@pytest.fixture
def meridian_api(aioclient_mock: AiohttpClientMocker) -> AiohttpClientMocker:
    """Mock Firebase token refresh and the Meridian GraphQL API."""
    aioclient_mock.post(
        f"{FIREBASE_REFRESH_URL}?key={FIREBASE_API_KEY}",
        json={"id_token": "id-1", "expires_in": "3600", "refresh_token": "refresh-2"},
    )
    aioclient_mock.post(GRAPHQL_URL, side_effect=graphql)
    return aioclient_mock


async def last_sum(hass: HomeAssistant, statistic_id: str) -> float:
    """Return the latest stored sum of a statistic."""
    from homeassistant.components.recorder import get_instance

    rows = await get_instance(hass).async_add_executor_job(
        get_last_statistics, hass, 1, statistic_id, True, {"sum"}
    )
    return rows[statistic_id][0]["sum"]


@pytest.fixture
async def setup_entry(hass, recorder_mock, meridian_api, freezer):
    """Set up a signed-in entry and run the first import."""
    freezer.move_to(NOW)
    entry = MockConfigEntry(domain=DOMAIN, version=2, unique_id="A-123_42", data=ENTRY_DATA)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await async_wait_recording_done(hass)
    return entry


async def test_import_and_sensors(hass: HomeAssistant, setup_entry) -> None:
    """Two days of actual reads are imported and the sensors show billing."""
    assert setup_entry.state is ConfigEntryState.LOADED

    # 48 actual hours; today's estimates are not imported.
    assert await last_sum(hass, STAT_CONSUMPTION) == pytest.approx(72.0)
    assert await last_sum(hass, STAT_COST) == pytest.approx(48 * 0.3699)
    assert await last_sum(hass, STAT_FIXED_COST) == pytest.approx(48 * 0.162)
    assert await last_sum(hass, STAT_TOTAL_COST) == pytest.approx(48 * 0.5319)

    def state(name):
        return hass.states.get(f"sensor.meridian_energy_{name}").state

    assert hass.states.get("sensor.meridian_energy_last_reading").state == "2026-12-14T10:00:00+00:00"
    assert float(state("energy_price")) == pytest.approx(0.2466)
    assert float(state("account_balance")) == -393.99
    assert float(state("amount_due")) == 393.99
    assert float(state("next_payment")) == 393.99
    assert state("next_payment_date") == "2026-12-29"
    assert state("last_bill_issued") == "2026-12-13"
    # 12 Dec to 15 Dec inclusive at $12 a day, and 31 days for the estimate.
    assert float(state("bill_so_far")) == 48.0
    assert float(state("estimated_bill")) == 372.0

    # The rotated refresh token was saved.
    assert setup_entry.data["refresh_token"] == "refresh-2"


async def test_second_run_continues(hass: HomeAssistant, setup_entry, freezer) -> None:
    """A later run adds nothing twice."""
    coordinator = setup_entry.runtime_data
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    await async_wait_recording_done(hass)
    assert await last_sum(hass, STAT_CONSUMPTION) == pytest.approx(72.0)


async def test_no_stale_issue_when_fresh(hass: HomeAssistant, setup_entry) -> None:
    """Fresh data raises no repair issue."""
    assert ir.async_get(hass).async_get_issue(DOMAIN, "stale_data") is None


async def test_stale_issue(hass: HomeAssistant, setup_entry, freezer) -> None:
    """Data older than four days raises a repair issue."""
    freezer.move_to(NOW + timedelta(days=5))
    await setup_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    issue = ir.async_get(hass).async_get_issue(DOMAIN, "stale_data")
    assert issue is not None
    assert issue.translation_key == "stale_data"


async def test_diagnostics_redacts_personal_data(hass, setup_entry) -> None:
    """Diagnostics carry no email, token, account, property or ICP."""
    diag = await async_get_config_entry_diagnostics(hass, setup_entry)
    text = json.dumps(diag, default=str)
    for secret in ("me@example.com", "refresh-2", "A-123", "0000123456AB123"):
        assert secret not in text
    assert diag["coordinator"]["last_update_success"] is True
    assert diag["coordinator"]["data"]["price"] == pytest.approx(0.2466)


async def test_expired_sign_in_starts_reauth(hass, recorder_mock, aioclient_mock, freezer) -> None:
    """A rejected refresh token puts the entry into re-authentication."""
    freezer.move_to(NOW)
    aioclient_mock.post(
        f"{FIREBASE_REFRESH_URL}?key={FIREBASE_API_KEY}",
        status=400,
        json={"error": {"message": "TOKEN_EXPIRED"}},
    )
    entry = MockConfigEntry(domain=DOMAIN, version=2, unique_id="A-123_42", data=ENTRY_DATA)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert flows[0]["context"]["source"] == config_entries.SOURCE_REAUTH


async def test_version_1_entry_migrates_and_asks_to_sign_in(hass, recorder_mock) -> None:
    """A 2.x password entry drops the password and asks to sign in again."""
    entry = MockConfigEntry(
        domain=DOMAIN, version=1, data={"email": "me@example.com", "password": "old"}
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.version == 2
    assert entry.data == {"email": "me@example.com"}
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert flows[0]["context"]["source"] == config_entries.SOURCE_REAUTH


async def test_config_flow_end_to_end(hass: HomeAssistant, recorder_mock) -> None:
    """Email, then code, creates an entry."""
    prop = MeridianProperty("A-123", "42", "ICP1", "1 Main St")
    with (
        patch("custom_components.meridian_energy.config_flow.async_request_code", AsyncMock(return_value="j")),
        patch("custom_components.meridian_energy.config_flow.async_verify_code", AsyncMock(return_value="refresh-1")),
        patch("custom_components.meridian_energy.config_flow.MeridianEnergyApi.async_get_properties", AsyncMock(return_value=[prop])),
        patch("custom_components.meridian_energy.async_setup_entry", AsyncMock(return_value=True)),
    ):
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
        assert result["step_id"] == "user"
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"email": "me@example.com"})
        assert result["step_id"] == "code"
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": "123456"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "A-123_42"
    assert result["data"]["refresh_token"] == "refresh-1"
