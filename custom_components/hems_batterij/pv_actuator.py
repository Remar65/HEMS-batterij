"""Dimmen van de Enphase-panelen via de Envoy-installateursintegratie.

Het enige bestand dat de Envoy aanstuurt, en alleen met enphase_envoy.enable_dpel
(productielimiet) en enphase_envoy.disable_dpel. Wanneer en hoe ver: zie curtail.py.
De Envoy reageert traag, dus opdrachten lopen op de achtergrond; loopt er nog een,
dan wordt alleen de nieuwste onthouden en daarna gestuurd.
"""

from __future__ import annotations

import asyncio
import logging

from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)

DOMAIN = "enphase_envoy"


class EnphaseDimActuator:
    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.last_error: str | None = None
        self._task: asyncio.Task | None = None
        self._wanted: tuple[float | None] | None = None

    @property
    def available(self) -> bool:
        return self.hass.services.has_service(DOMAIN, "enable_dpel")

    async def async_send(self, limit_w: float | None, wait: bool = False) -> None:
        """limit_w in W, of None om de begrenzing op te heffen."""
        if not self.available:
            self.last_error = "Envoy-installateursintegratie (enphase_envoy.enable_dpel) niet gevonden"
            return
        self._wanted = (limit_w,)
        if self._task is None or self._task.done():
            self._task = self.hass.async_create_task(self._async_worker())
        if wait:
            await self._task

    async def _async_worker(self) -> None:
        while self._wanted is not None:
            (limit_w,) = self._wanted
            self._wanted = None
            if limit_w is None:
                service, data = "disable_dpel", {}
            else:
                # Modus Production (export_limit False): een limiet op de opwek, die HEMS
                # zelf bijregelt op de P1-meter.
                service, data = "enable_dpel", {"watt": round(limit_w), "export_limit": False}
            try:
                await self.hass.services.async_call(DOMAIN, service, data, blocking=True)
                self.last_error = None
            except Exception as err:  # noqa: BLE001 - de Envoy mag HEMS nooit laten vastlopen
                self.last_error = f"{service}: {err}"
                _LOGGER.warning("Dimmen via de Envoy mislukt: %s", err)
