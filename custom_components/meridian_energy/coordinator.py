"""Fetch Meridian usage and import it as long-term statistics."""

from __future__ import annotations

from datetime import datetime, timedelta
import logging

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    get_last_statistics,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import HourlyReading, MeridianApiError, MeridianAuthError, MeridianEnergyApi
from .const import (
    CONF_ACCOUNT_NUMBER,
    CONF_ICP,
    CONF_PROPERTY_ID,
    DOMAIN,
    FETCH_WINDOW_DAYS,
    INITIAL_HISTORY,
    LEGACY_STATS,
    SENSOR_NAME,
    STAT_CONSUMPTION,
    STAT_COST,
    TIMEZONE,
    UPDATE_INTERVAL,
)

_LOGGER = logging.getLogger(__name__)

# Readings older than this are final, even if missing or estimated.
SETTLE_PERIOD = timedelta(days=14)

CONSUMPTION_METADATA = StatisticMetaData(
    mean_type=StatisticMeanType.NONE,
    has_sum=True,
    name=f"{SENSOR_NAME} consumption",
    source=DOMAIN,
    statistic_id=STAT_CONSUMPTION,
    unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
    unit_class="energy",
)

COST_METADATA = StatisticMetaData(
    mean_type=StatisticMeanType.NONE,
    has_sum=True,
    name=f"{SENSOR_NAME} cost",
    source=DOMAIN,
    statistic_id=STAT_COST,
    unit_of_measurement="NZD",
    unit_class=None,
)


def build_statistics(
    readings: list[HourlyReading],
    after: datetime | None,
    consumption_sum: float,
    cost_sum: float,
    settled_before: datetime,
) -> tuple[list[StatisticData], list[StatisticData]]:
    """Turn readings into running-sum statistics.

    Only readings that start after `after` are used, and only up to the first
    recent hour that is missing or not an actual read, so recent estimates are
    not stored and a later run picks up from the same place. Readings older
    than `settled_before` are taken as they are, so a permanent gap or a
    permanent estimate cannot stall the import.
    """
    consumption: list[StatisticData] = []
    cost: list[StatisticData] = []
    expected = after + timedelta(hours=1) if after else None
    for reading in readings:
        if after is not None and reading.start <= after:
            continue
        settled = reading.start < settled_before
        if not settled and not reading.actual:
            break
        if not settled and expected is not None and reading.start != expected:
            # A recent gap; stop and retry from here next time.
            break
        consumption_sum += reading.kwh
        cost_sum += reading.cost or 0.0
        consumption.append(
            StatisticData(start=reading.start, state=reading.kwh, sum=consumption_sum)
        )
        cost.append(
            StatisticData(start=reading.start, state=reading.cost or 0.0, sum=cost_sum)
        )
        expected = reading.start + timedelta(hours=1)
    return consumption, cost


class MeridianCoordinator(DataUpdateCoordinator[datetime | None]):
    """Import new hourly readings every few hours.

    The data is the start of the latest imported hour.
    """

    config_entry: ConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, api: MeridianEnergyApi
    ) -> None:
        """Initialise the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=UPDATE_INTERVAL,
        )
        self.api = api

    async def _async_last_stat(self, statistic_id: str) -> tuple[datetime, float] | None:
        result = await get_instance(self.hass).async_add_executor_job(
            get_last_statistics, self.hass, 1, statistic_id, True, {"sum"}
        )
        rows = result.get(statistic_id)
        if not rows:
            return None
        row = rows[0]
        return dt_util.utc_from_timestamp(row["start"]), float(row.get("sum") or 0.0)

    async def _async_start_point(self) -> tuple[datetime | None, float, float]:
        """Return the last imported hour and the running sums to continue from."""
        last = await self._async_last_stat(STAT_CONSUMPTION)
        if last:
            last_cost = await self._async_last_stat(STAT_COST)
            return last[0], last[1], last_cost[1] if last_cost else 0.0

        # First run: start where the old day/night statistics stop, so the
        # Energy dashboard does not count the same hours twice.
        legacy_ends = [
            stat[0] for sid in LEGACY_STATS if (stat := await self._async_last_stat(sid))
        ]
        if legacy_ends:
            return max(legacy_ends), 0.0, 0.0
        return None, 0.0, 0.0

    async def _async_update_data(self) -> datetime | None:
        after, consumption_sum, cost_sum = await self._async_start_point()
        today = dt_util.now(TIMEZONE).date()
        if after is not None:
            start_day = after.astimezone(TIMEZONE).date()
        else:
            start_day = today - INITIAL_HISTORY

        entry = self.config_entry.data
        readings: list[HourlyReading] = []
        try:
            day = start_day
            while day <= today:
                end_day = min(day + timedelta(days=FETCH_WINDOW_DAYS - 1), today)
                readings.extend(
                    await self.api.async_get_hourly_usage(
                        entry[CONF_ACCOUNT_NUMBER],
                        entry[CONF_PROPERTY_ID],
                        day,
                        end_day,
                        entry.get(CONF_ICP),
                    )
                )
                day = end_day + timedelta(days=1)
        except MeridianAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except MeridianApiError as err:
            raise UpdateFailed(str(err)) from err

        consumption, cost = build_statistics(
            readings,
            after,
            consumption_sum,
            cost_sum,
            settled_before=dt_util.utcnow() - SETTLE_PERIOD,
        )
        if not consumption:
            _LOGGER.debug("No new actual readings after %s", after)
            return after

        async_add_external_statistics(self.hass, CONSUMPTION_METADATA, consumption)
        async_add_external_statistics(self.hass, COST_METADATA, cost)
        last = consumption[-1]["start"]
        _LOGGER.debug("Imported %s hours up to %s", len(consumption), last)
        return last
