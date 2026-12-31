"""Maintenance reads share the caller's existing serialized BLE session."""
import logging
import time

logger = logging.getLogger(__name__)

FILTER = {
    "days_until_filter_change": "daysUntilFilterChange",
    "last_filter_reset": "lastFilterReset",
    "filter_reset_count": "filterResetCount",
    "next_filter_change": "nextFilterChange",
}
DESCALE = {
    "unposted_shower_cycles": "unpostedShowerCycles",
    "days_until_next_descale": "daysUntilNextDescale",
    "days_until_shower_restricted": "daysUntilShowerRestricted",
    "shower_cycles_until_confirmation": "showerCyclesUntilConfirmation",
    "date_time_at_last_descale": "dateTimeAtLastDescale",
    "date_time_at_last_descale_prompt": "dateTimeAtLastDescalePrompt",
    "number_of_descale_cycles": "numberOfDescaleCycles",
}


def descale_values(record):
    return {key: getattr(record, key) for key in DESCALE}


class Maintenance:
    INTERVAL = 24 * 3600
    RETRY = 30 * 60

    def __init__(self, mqtt, prefix, state, clock=time.monotonic, *, response_timeout=TimeoutError):
        self.mqtt = mqtt
        self.prefix = prefix
        self.state = state
        self.clock = clock
        self.response_timeout = response_timeout
        self.due = {"filterStatus": 0, "descaleStatistics": 0}

    async def publish(self, group, values):
        fields = FILTER if group == "filterStatus" else DESCALE
        # Validate the whole group before publishing the first retained value.
        missing = [key for key in fields if values.get(key) is None]
        if missing:
            raise ValueError(f"Incomplete {group}: missing {', '.join(missing)}")
        for key, name in fields.items():
            await self.mqtt.send_data_async(
                f"{self.prefix}/peripheralDevice/information/{group}/{name}", str(values[key]))
        if group == "filterStatus":
            self.state["filter_status"] = values
        self.due[group] = self.clock() + self.INTERVAL

    async def refresh(self, client, *, reconnect=None):
        for group in self.due:
            if self.clock() < self.due[group]:
                continue
            try:
                if group == "filterStatus":
                    values = await client.base_client.get_filter_status_async()
                else:
                    values = descale_values(await client.base_client.get_statistics_descale_async())
                await self.publish(group, values)
            except Exception as exc:
                self.due[group] = self.clock() + self.RETRY
                logger.warning("Cannot refresh %s, retry in %d seconds",
                               group, self.RETRY, exc_info=True)
                # Isolate invalid records and missing device replies. End a
                # broken transport session before issuing another BLE request.
                if not isinstance(exc, (ValueError, self.response_timeout)):
                    if reconnect is not None:
                        raise reconnect("Maintenance session interrupted") from exc
                    raise
