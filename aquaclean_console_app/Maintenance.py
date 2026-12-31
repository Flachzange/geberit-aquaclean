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

    def __init__(self, mqtt, prefix, state, clock=time.monotonic):
        self.mqtt = mqtt
        self.prefix = prefix
        self.state = state
        self.clock = clock
        self.due = {"filterStatus": 0, "descaleStatistics": 0}

    async def publish(self, group, values):
        fields = FILTER if group == "filterStatus" else DESCALE
        for key, name in fields.items():
            value = values.get(key)
            if value is not None:
                await self.mqtt.send_data_async(
                    f"{self.prefix}/peripheralDevice/information/{group}/{name}", str(value))
        if group == "filterStatus":
            self.state["filter_status"] = values
        self.due[group] = self.clock() + self.INTERVAL

    async def refresh(self, client):
        for group in self.due:
            if self.clock() < self.due[group]:
                continue
            try:
                if group == "filterStatus":
                    values = await client.base_client.get_filter_status_async()
                    if values.get("days_until_filter_change") is None:
                        raise ValueError("Missing filter lifetime")
                else:
                    values = descale_values(await client.base_client.get_statistics_descale_async())
                    if values["days_until_next_descale"] is None:
                        raise ValueError("Missing descaling interval")
                await self.publish(group, values)
            except Exception:
                self.due[group] = self.clock() + self.RETRY
                logger.warning("Cannot refresh %s, retry in %d seconds",
                               group, self.RETRY, exc_info=True)
