"""Config flow for Meridian Energy: sign in with an emailed code."""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import SOURCE_REAUTH, ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_EMAIL
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
)

from .api import (
    MeridianApiError,
    MeridianAuthError,
    MeridianCodeError,
    MeridianEnergyApi,
    MeridianProperty,
    async_request_code,
    async_verify_code,
)
from .const import (
    CONF_ACCOUNT_NUMBER,
    CONF_CODE,
    CONF_ICP,
    CONF_PROPERTY_ID,
    CONF_REFRESH_TOKEN,
    DOMAIN,
    SENSOR_NAME,
)

_LOGGER = logging.getLogger(__name__)
CONF_PROPERTY = "property"


class MeridianConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Meridian Energy."""

    VERSION = 2

    def __init__(self) -> None:
        """Initialise the flow."""
        self._email: str | None = None
        self._journey_id: str | None = None
        self._refresh_token: str | None = None
        self._properties: list[MeridianProperty] = []

    async def _async_send_code(self, email: str) -> dict[str, str]:
        """Email a code; return form errors, if any."""
        try:
            self._journey_id = await async_request_code(
                async_get_clientsession(self.hass), email
            )
        except MeridianAuthError:
            return {"base": "unknown_email"}
        except MeridianApiError:
            _LOGGER.exception("Could not request a Meridian sign-in code")
            return {"base": "cannot_connect"}
        self._email = email
        return {}

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the email address."""
        errors: dict[str, str] = {}
        if user_input:
            errors = await self._async_send_code(user_input[CONF_EMAIL].strip())
            if not errors:
                return await self.async_step_code()
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({vol.Required(CONF_EMAIL): str}),
            errors=errors,
        )

    async def async_step_code(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the code from the email."""
        errors: dict[str, str] = {}
        if user_input:
            session = async_get_clientsession(self.hass)
            try:
                assert self._email and self._journey_id
                self._refresh_token = await async_verify_code(
                    session, self._email, user_input[CONF_CODE].strip(), self._journey_id
                )
                api = MeridianEnergyApi(session, self._refresh_token)
                self._properties = await api.async_get_properties()
            except MeridianCodeError:
                errors["base"] = "invalid_code"
            except MeridianAuthError:
                errors["base"] = "invalid_auth"
            except MeridianApiError:
                _LOGGER.exception("Could not sign in to Meridian")
                errors["base"] = "cannot_connect"
            else:
                if not self._properties:
                    return self.async_abort(reason="no_properties")
                if self.source == SOURCE_REAUTH:
                    return self._async_finish_reauth()
                if len(self._properties) == 1:
                    return await self._async_create(self._properties[0])
                return await self.async_step_property()

        return self.async_show_form(
            step_id="code",
            data_schema=vol.Schema({vol.Required(CONF_CODE): str}),
            errors=errors,
            description_placeholders={"email": self._email or ""},
        )

    async def async_step_property(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick the property (ICP) when the login has more than one."""
        if user_input:
            prop = next(
                p for p in self._properties if p.property_id == user_input[CONF_PROPERTY]
            )
            return await self._async_create(prop)
        options = [
            SelectOptionDict(
                value=p.property_id,
                label=f"{p.address} (ICP {p.icp}, account {p.account_number})",
            )
            for p in self._properties
        ]
        return self.async_show_form(
            step_id="property",
            data_schema=vol.Schema(
                {vol.Required(CONF_PROPERTY): SelectSelector(SelectSelectorConfig(options=options))}
            ),
        )

    async def _async_create(self, prop: MeridianProperty) -> ConfigFlowResult:
        await self.async_set_unique_id(f"{prop.account_number}_{prop.property_id}")
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title=SENSOR_NAME,
            data={
                CONF_EMAIL: self._email,
                CONF_REFRESH_TOKEN: self._refresh_token,
                CONF_ACCOUNT_NUMBER: prop.account_number,
                CONF_PROPERTY_ID: prop.property_id,
                CONF_ICP: prop.icp,
            },
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Start re-authentication when the stored sign-in stops working."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm the email, then send a new code."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input:
            errors = await self._async_send_code(user_input[CONF_EMAIL].strip())
            if not errors:
                return await self.async_step_code()
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema(
                {vol.Required(CONF_EMAIL, default=entry.data.get(CONF_EMAIL, "")): str}
            ),
            errors=errors,
        )

    def _async_finish_reauth(self) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        data = {**entry.data, CONF_EMAIL: self._email, CONF_REFRESH_TOKEN: self._refresh_token}
        if CONF_PROPERTY_ID not in data or not any(
            p.property_id == data[CONF_PROPERTY_ID] for p in self._properties
        ):
            # Entries from version 2.x have no property yet: use the first one.
            prop = self._properties[0]
            data.update(
                {
                    CONF_ACCOUNT_NUMBER: prop.account_number,
                    CONF_PROPERTY_ID: prop.property_id,
                    CONF_ICP: prop.icp,
                }
            )
        unique_id = f"{data[CONF_ACCOUNT_NUMBER]}_{data[CONF_PROPERTY_ID]}"
        return self.async_update_reload_and_abort(entry, unique_id=unique_id, data=data)
