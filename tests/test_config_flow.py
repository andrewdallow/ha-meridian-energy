"""Tests for the config flow."""

from unittest.mock import AsyncMock, Mock, patch

import pytest
from homeassistant.config_entries import SOURCE_REAUTH, SOURCE_USER
from homeassistant.data_entry_flow import FlowResultType

from custom_components.meridian_energy.api import (
    MeridianApiError,
    MeridianAuthError,
    MeridianCodeError,
    MeridianProperty,
)
from custom_components.meridian_energy.config_flow import MeridianConfigFlow

MOD = "custom_components.meridian_energy.config_flow"
PROP = MeridianProperty("A-123", "42", "ICP1", "1 Main St")
PROP2 = MeridianProperty("A-123", "43", "ICP2", "2 Side St")


def make_flow(source=SOURCE_USER):
    """Return a flow with a mocked hass."""
    flow = MeridianConfigFlow()
    flow.hass = Mock()
    flow.context = {"source": source}
    flow.async_set_unique_id = AsyncMock()
    flow._abort_if_unique_id_configured = Mock()
    return flow


@pytest.fixture(autouse=True)
def session():
    """Patch the shared aiohttp session."""
    with patch(f"{MOD}.async_get_clientsession"):
        yield


def test_version():
    """The flow is at version 2."""
    assert MeridianConfigFlow.VERSION == 2


async def test_user_step_shows_email_form():
    """The first step asks for an email."""
    result = await make_flow().async_step_user()
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"


@patch(f"{MOD}.async_request_code", AsyncMock(return_value="journey"))
async def test_email_sends_code_and_asks_for_it():
    """Entering an email sends a code and shows the code form."""
    flow = make_flow()
    result = await flow.async_step_user({"email": " me@example.com "})
    assert result["step_id"] == "code"
    assert result["description_placeholders"] == {"email": "me@example.com"}


@pytest.mark.parametrize(
    ("error", "key"),
    [(MeridianAuthError("x"), "unknown_email"), (MeridianApiError("x"), "cannot_connect")],
)
async def test_email_errors(error, key):
    """Errors sending the code are shown on the email form."""
    with patch(f"{MOD}.async_request_code", AsyncMock(side_effect=error)):
        result = await make_flow().async_step_user({"email": "me@example.com"})
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": key}


def signed_in(properties):
    """Patch a successful code check returning these properties."""
    api = Mock()
    api.async_get_properties = AsyncMock(return_value=properties)
    return (
        patch(f"{MOD}.async_verify_code", AsyncMock(return_value="refresh-1")),
        patch(f"{MOD}.MeridianEnergyApi", Mock(return_value=api)),
    )


async def test_code_creates_entry_for_single_property():
    """A good code with one property creates the entry."""
    flow = make_flow()
    flow._email, flow._journey_id = "me@example.com", "j"
    p1, p2 = signed_in([PROP])
    with p1, p2:
        result = await flow.async_step_code({"code": "123456"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        "email": "me@example.com",
        "refresh_token": "refresh-1",
        "account_number": "A-123",
        "property_id": "42",
        "icp": "ICP1",
    }
    assert "password" not in result["data"]
    flow.async_set_unique_id.assert_awaited_once_with("A-123_42")


async def test_code_with_several_properties_asks_which():
    """Several properties lead to a picker."""
    flow = make_flow()
    flow._email, flow._journey_id = "me@example.com", "j"
    p1, p2 = signed_in([PROP, PROP2])
    with p1, p2:
        result = await flow.async_step_code({"code": "123456"})
    assert result["step_id"] == "property"
    result = await flow.async_step_property({"property": "43"})
    assert result["data"]["icp"] == "ICP2"


@pytest.mark.parametrize(
    ("error", "key"),
    [
        (MeridianCodeError("x"), "invalid_code"),
        (MeridianAuthError("x"), "invalid_auth"),
        (MeridianApiError("x"), "cannot_connect"),
    ],
)
async def test_code_errors(error, key):
    """A bad code shows an error on the code form."""
    flow = make_flow()
    flow._email, flow._journey_id = "me@example.com", "j"
    with patch(f"{MOD}.async_verify_code", AsyncMock(side_effect=error)):
        result = await flow.async_step_code({"code": "000000"})
    assert result["step_id"] == "code"
    assert result["errors"] == {"base": key}


async def test_reauth_updates_old_password_entry():
    """Re-authenticating a 2.x entry stores the token and the property."""
    flow = make_flow(SOURCE_REAUTH)
    entry = Mock(data={"email": "me@example.com"})
    flow._get_reauth_entry = Mock(return_value=entry)
    flow.async_update_reload_and_abort = Mock(return_value={"type": "abort"})

    with patch(f"{MOD}.async_request_code", AsyncMock(return_value="j")):
        form = await flow.async_step_reauth({"email": "me@example.com"})
        assert form["step_id"] == "reauth_confirm"
        result = await flow.async_step_reauth_confirm({"email": "me@example.com"})
    assert result["step_id"] == "code"

    p1, p2 = signed_in([PROP])
    with p1, p2:
        await flow.async_step_code({"code": "123456"})
    kwargs = flow.async_update_reload_and_abort.call_args.kwargs
    assert kwargs["unique_id"] == "A-123_42"
    assert kwargs["data"]["refresh_token"] == "refresh-1"
    assert kwargs["data"]["property_id"] == "42"
