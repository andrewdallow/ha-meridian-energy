"""Fetch Meridian usage and billing, and import usage as long-term statistics."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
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
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import (
    BillingInfo,
    HourlyReading,
    MeridianApiError,
    MeridianAuthError,
    MeridianEnergyApi,
)
from .const import (
    CONF_ACCOUNT_NUMBER,
    CONF_ICP,
    CONF_PROPERTY_ID,
    DOMAIN,
    FETCH_WINDOW_DAYS,
    INITIAL_HISTORY,
    LEGACY_STATS,
    SENSOR_NAME,
    STALE_AFTER,
    STAT_CONSUMPTION,
    STAT_COST,
    STAT_FIXED_COST,
    STAT_TOTAL_COST,
    TIMEZONE,
    UPDATE_INTERVAL,
)

_LOGGER = logging.getLogger(__name__)

# Readings older than this are final, even if missing or estimated.
SETTLE_PERIOD = timedelta(days=14)
STALE_ISSUE_ID = "stale_data"


@dataclass(frozen=True)
class ImportedStatistic:
    """One long-term statistic built from the hourly readings."""

    metadata: StatisticMetaData
    value: Callable[[HourlyReading], float]


def _metadata(
    statistic_id: str, name: str, unit: str, unit_class: str | None
) -> StatisticMetaData:
    return StatisticMetaData(
        mean_type=StatisticMeanType.NONE,
        has_sum=True,
        name=f"{SENSOR_NAME} {name}",
        source=DOMAIN,
        statistic_id=statistic_id,
        unit_of_measurement=unit,
        unit_class=unit_class,
    )


STATISTICS = (
    ImportedStatistic(
        _metadata(STAT_CONSUMPTION, "consumption", UnitOfEnergy.KILO_WATT_HOUR, "energy"),
        lambda r: r.kwh,
    ),
    ImportedStatistic(
        _metadata(STAT_COST, "cost", "NZD", None),
        lambda r: r.cost or 0.0,
    ),
    ImportedStatistic(
        _metadata(STAT_FIXED_COST, "fixed charge", "NZD", None),
        lambda r: r.fixed_cost or 0.0,
    ),
    ImportedStatistic(
        _metadata(STAT_TOTAL_COST, "total cost", "NZD", None),
        lambda r: (r.cost or 0.0) + (r.fixed_cost or 0.0),
    ),
)


@dataclass
class MeridianData:
    """What the sensors show."""

    last_reading: datetime | None = None
    # Energy price in NZD/kWh including GST, from the latest hour with a cost.
    price: float | None = None
    billing: BillingInfo | None = None
    # Current charging period: cost so far (to today) and Meridian's estimate.
    period_cost_to_date: float | None = None
    period_cost_estimate: float | None = None


def build_statistics(
    readings: list[HourlyReading],
    after: datetime | None,
    start_sum: float,
    settled_before: datetime,
    value: Callable[[HourlyReading], float] = lambda r: r.kwh,
) -> list[StatisticData]:
    """Turn readings into running-sum statistics.

    Only readings that start after `after` are used, and only up to the first
    recent hour that is missing or not an actual read, so recent estimates are
    not stored and a later run picks up from the same place. Readings older
    than `settled_before` are taken as they are, so a permanent gap or a
    permanent estimate cannot stall the import.
    """
    stats: list[StatisticData] = []
    total = start_sum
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
        amount = value(reading)
        total += amount
        stats.append(StatisticData(start=reading.start, state=amount, sum=total))
        expected = reading.start + timedelta(hours=1)
    return stats


def latest_price(readings: list[HourlyReading]) -> float | None:
    """Return NZD/kWh from the latest actual hour that has usage and a cost."""
    for reading in reversed(readings):
        if reading.actual and reading.cost is not None and reading.kwh > 0:
            return round(reading.cost / reading.kwh, 4)
    return None


class MeridianCoordinator(DataUpdateCoordinator[MeridianData]):
    """Import new hourly readings and refresh billing every few hours."""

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

    async def _async_last_stat(
        self, statistic_id: str
    ) -> tuple[datetime, float] | None:
        result = await get_instance(self.hass).async_add_executor_job(
            get_last_statistics, self.hass, 1, statistic_id, True, {"sum"}
        )
        rows = result.get(statistic_id)
        if not rows:
            return None
        row = rows[0]
        return dt_util.utc_from_timestamp(row["start"]), float(row.get("sum") or 0.0)

    async def _async_start_points(self) -> dict[str, tuple[datetime | None, float]]:
        """Return, per statistic, the last imported hour and the sum to continue."""
        # A statistic with no data yet starts where the old day/night
        # statistics stop, so the Energy dashboard does not count hours twice.
        legacy_ends = [
            stat[0]
            for sid in LEGACY_STATS
            if (stat := await self._async_last_stat(sid))
        ]
        fresh_start = max(legacy_ends) if legacy_ends else None

        points: dict[str, tuple[datetime | None, float]] = {}
        for stat in STATISTICS:
            sid = stat.metadata["statistic_id"]
            last = await self._async_last_stat(sid)
            points[sid] = last if last else (fresh_start, 0.0)
        return points

    async def _async_import_usage(
        self, today: date
    ) -> tuple[datetime | None, float | None]:
        """Import new hours; return the latest imported hour and the price."""
        points = await self._async_start_points()
        afters = [after for after, _ in points.values()]
        known = [after for after in afters if after is not None]
        if len(known) < len(afters) or not known:
            start_day = today - INITIAL_HISTORY
        else:
            start_day = min(known).astimezone(TIMEZONE).date()

        entry = self.config_entry.data
        readings: list[HourlyReading] = []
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

        settled_before = dt_util.utcnow() - SETTLE_PERIOD
        for stat in STATISTICS:
            sid = stat.metadata["statistic_id"]
            after, start_sum = points[sid]
            stats = build_statistics(
                readings, after, start_sum, settled_before, stat.value
            )
            if stats:
                async_add_external_statistics(self.hass, stat.metadata, stats)
                points[sid] = (stats[-1]["start"], stats[-1]["sum"])
                _LOGGER.debug("Imported %s hours into %s", len(stats), sid)

        return points[STAT_CONSUMPTION][0], latest_price(readings)

    async def _async_update_billing(self, today: date, data: MeridianData) -> None:
        entry = self.config_entry.data
        billing = await self.api.async_get_billing(entry[CONF_ACCOUNT_NUMBER], today)
        data.billing = billing
        if billing.period_start and billing.period_end:
            days = await self.api.async_get_daily_usage(
                entry[CONF_ACCOUNT_NUMBER],
                entry[CONF_PROPERTY_ID],
                billing.period_start,
                billing.period_end,
                entry.get(CONF_ICP),
            )
            costs = [(d.day, d.cost) for d in days if d.cost is not None]
            if costs:
                data.period_cost_to_date = round(
                    sum(c for d, c in costs if d <= today), 2
                )
                data.period_cost_estimate = round(sum(c for _, c in costs), 2)

    def _update_stale_issue(self, last: datetime | None) -> None:
        if last is not None and dt_util.utcnow() - last > STALE_AFTER:
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                STALE_ISSUE_ID,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key=STALE_ISSUE_ID,
                translation_placeholders={
                    "last": dt_util.as_local(last).strftime("%d %b %Y %H:%M"),
                },
            )
        else:
            ir.async_delete_issue(self.hass, DOMAIN, STALE_ISSUE_ID)

    async def _async_update_data(self) -> MeridianData:
        today = dt_util.now(TIMEZONE).date()
        previous = self.data or MeridianData()
        data = MeridianData(price=previous.price)
        try:
            data.last_reading, price = await self._async_import_usage(today)
            if price is not None:
                data.price = price
            await self._async_update_billing(today, data)
        except MeridianAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except MeridianApiError as err:
            raise UpdateFailed(str(err)) from err

        self._update_stale_issue(data.last_reading)
        return data
