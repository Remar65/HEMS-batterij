"""Ruimte-invloed in Home Assistant: elk uur leren, advies geven en eventueel zetten.

Leest de kwartierregels van de meetlogger (zie meetlogger.py), laat ruimte_invloed.py
daaruit leren en kijkt met de weersverwachting van de coördinator vooruit. Wijkt het
advies af van de huidige stand, dan komt er één melding in Home Assistant. Staat de
schakelaar "Ruimte-invloed automatisch" aan (standaard uit), dan zet HEMS de stand zelf,
maar alleen met een betrouwbaar advies en niet tijdens het stoken. Naar Uitgebreid hooguit eens
per 12 uur, terug naar Actief al na 3 uur.

Kamerbewaking (Marco 27-12-2026): zakt de VRC op Uitgebreid een halve graad onder het setpoint,
dan zet HEMS (schakelaar aan) meteen Actief, ook binnen de wachttijd. Dat controleert hij elk
kwartier. Afwijkingen van de afgelopen 24 uur (kamer te koud of te warm) houdt hij bij voor de
wekelijkse terugblik, zonder melding. Een melding komt alleen bij een vermoedelijke storing van
de warmtepomp (wp_bewaking.py).

Kachelregel (wens Marco 19-12-2026): gaat de houtkachel aan, dan zet HEMS (met de schakelaar
aan) de VRC meteen op Actief. Op Uitgebreid slaat de warmtepomp anders uit zodra de woonkamer
warm is, en koelt de dekvloer in de rest van het huis af. HEMS kijkt daarvoor direct naar de
kachelsensor (boven 32 °C, of 6 graden boven het minimum van de 6 uur ervoor), niet pas bij
de uurlijkse beoordeling. Tot 3 uur na het stoken blijft het Actief; daarna geldt weer het
gewone advies.

Wind (Marco 26-12-2026): de verwachting komt van met.no (weather.forecast_thuis, per uur),
met de open-meteo-verwachting van de coördinator als terugval. Die wind geldt voor open veld;
HEMS rekent hem met een geleerde factor om naar de wind bij het huis (WS90), zie
ruimte_invloed.py.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from datetime import datetime, timedelta
import logging
from typing import Any

from homeassistant.components import persistent_notification
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
    async_track_time_change,
)
from homeassistant.util import dt as dt_util

from . import meetlogger, ruimte_invloed as ri, vaillant_actuator, wp_bewaking

_LOGGER = logging.getLogger(__name__)

SETTING_ENTITY = "sensor.heating_ebusd_basv2_hc1roomtempmodulation"
STOVE_ENTITY = "sensor.kachel_temperatuur"
STOVE_HISTORY = timedelta(hours=6)
LEARN_DAYS = 45
LOOKAHEAD_HOURS = 12
WEATHER_ENTITY = "weather.forecast_thuis"
ROOM_ENTITY = "sensor.my_home_zone_wonen_circuit_0_current_temperature"
SETPOINT_ENTITY = "climate.my_home_zone_wonen_circuit_0_climate"
# Terugval via ebusd (lokaal): MyVaillant is na een herstart of bij een cloudstoring soms weg.
ROOM_ENTITY_EBUS = "sensor.heating_ebusd_basv2_z1roomtemp"
SETPOINT_ENTITY_EBUS = "sensor.heating_ebusd_basv2_z1tempdesired"
NOTIFICATION_ID = "hems_ruimte_invloed"
FAULT_NOTIFICATION_ID = "hems_warmtepomp_storing"
GUARD_RETRY = timedelta(minutes=30)
START_DELAY_SECONDS = 180
COLUMNS = [
    "ruimte_invloed",
    "vrc_setpoint_c",
    "vrc_kamer_c",
    "keuken_c",
    "buiten_gem_c",
    "wind_kmh",
    "pv_aiko_w",
    "pv_jinko_w",
    "kachel_c",
    "wind_ws90_kmh",
    "ws90_vers",
    *wp_bewaking.COLUMNS,
]


class RoomInfluence:
    def __init__(self, hass: HomeAssistant, coordinator: Any) -> None:
        self.hass = hass
        self.coordinator = coordinator
        self.auto_enabled = False
        self.data: dict[str, Any] = {}
        self.advice: str | None = None
        self._notified: str | None = None
        self._last_switch: datetime | None = None
        self._stove_values: deque[tuple[datetime, float]] = deque()
        self._stove_seen: datetime | None = None  # laatste moment dat de kachel brandde
        self._stove_switch: datetime | None = None
        self._guard_switch: datetime | None = None
        self._fault_keys: set[str] = set()
        self._unsubs: list[Callable[[], None]] = []

    async def async_start(self) -> None:
        self._unsubs.append(async_track_time_change(self.hass, self._async_refresh, minute=2, second=40))
        self._unsubs.append(async_track_time_change(self.hass, self.async_update, minute=10, second=10))
        self._unsubs.append(
            async_track_time_change(self.hass, self._async_guard, minute=(25, 40, 55), second=20)
        )
        self._unsubs.append(
            async_track_state_change_event(self.hass, [STOVE_ENTITY], self._async_stove_changed)
        )
        await self._async_refresh(dt_util.now())
        # Eerste beoordeling pas als ebusd de actuele stand heeft teruggemeld, anders volgt een
        # melding op een verouderde stand.
        self._unsubs.append(async_call_later(self.hass, START_DELAY_SECONDS, self.async_update))

    def async_stop(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()

    async def _async_refresh(self, now: datetime) -> None:
        try:
            await vaillant_actuator.async_request_read(self.hass)
        except Exception as err:  # noqa: BLE001 - opvragen mag nooit de integratie breken
            _LOGGER.debug("Ruimte-invloed opvragen bij ebusd mislukt: %s", err)

    def current_setting(self) -> str | None:
        state = self.hass.states.get(SETTING_ENTITY)
        return state.state if state is not None and state.state in ri.SETTINGS else None

    def room_now(self) -> tuple[float | None, float | None]:
        """(kamertemperatuur VRC, setpoint) zoals Home Assistant ze nu kent."""

        def value(entity_id: str) -> float | None:
            state = self.hass.states.get(entity_id)
            return ri._num(state.state) if state is not None else None

        climate = self.hass.states.get(SETPOINT_ENTITY)
        setpoint = ri._num(climate.attributes.get("temperature")) if climate is not None else None
        room = value(ROOM_ENTITY)
        if room is None and (ebus := value(ROOM_ENTITY_EBUS)) is not None:
            room = round(ebus, 1)
        if setpoint is None:
            setpoint = value(SETPOINT_ENTITY_EBUS)
        return room, setpoint

    async def _async_guard(self, now: datetime) -> None:
        """Elk kwartier: op Uitgebreid en kamer te koud? Dan meteen Actief."""
        room, setpoint = self.room_now()
        current = self.current_setting()
        if current != ri.EXPANDED or not ri.room_too_cold(room, setpoint):
            return
        self.data["kamerbewaking"] = {"kamer_c": room, "setpoint_c": setpoint, "actief": True}
        await self._async_set_guard(dt_util.as_utc(now))

    async def _async_set_guard(self, now: datetime) -> None:
        if not self.auto_enabled:
            return
        if self._guard_switch is not None and now - self._guard_switch < GUARD_RETRY:
            return  # net al gezet; ebusd meldt de nieuwe stand nog terug
        try:
            if await vaillant_actuator.async_set_room_influence(self.hass, ri.ACTIVE):
                self._guard_switch = now
                self._last_switch = now
                await vaillant_actuator.async_request_read(self.hass)
                self.data["laatst_gezet"] = now.isoformat()
                self.data["laatst_gezet_reden"] = "kamerbewaking"
                _LOGGER.info("Kamer onder setpoint op Uitgebreid: ruimte-invloed naar Actief")
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Ruimte-invloed naar Actief (kamerbewaking) mislukt: %s", err)

    def _notify_faults(self, found: list[dict[str, Any]]) -> None:
        """Eén melding per nieuwe storing (soort + begin); weg als er geen storing meer is."""
        if not found:
            if self._fault_keys:
                persistent_notification.async_dismiss(self.hass, FAULT_NOTIFICATION_ID)
                self._fault_keys.clear()
            return
        keys = {f"{f['soort']}|{f['sinds']}" for f in found}
        if keys <= self._fault_keys:
            return
        self._fault_keys = keys
        lines = [f"- Sinds {f['sinds'][11:16]} ({f['uren']:g} uur): {f['tekst']}." for f in found]
        persistent_notification.async_create(
            self.hass,
            "HEMS ziet een mogelijke storing:\n" + "\n".join(lines),
            title="Warmtepomp: storing?",
            notification_id=FAULT_NOTIFICATION_ID,
        )

    def stove_burning(self, now: datetime, value: float) -> bool:
        """Kachel aan volgens de live sensorwaarde (zelfde regels als bij het leren)."""
        while self._stove_values and now - self._stove_values[0][0] > STOVE_HISTORY:
            self._stove_values.popleft()
        base = min((v for _, v in self._stove_values), default=value)
        self._stove_values.append((now, value))
        return value >= ri.STOVE_ABS or value - base >= ri.STOVE_RISE

    def stove_recent(self, now: datetime) -> bool:
        """Brandt de kachel, of brandde hij minder dan 3 uur geleden?"""
        return self._stove_seen is not None and now - self._stove_seen <= ri.STOVE_AFTER

    @callback
    def _async_stove_changed(self, event: Event[EventStateChangedData]) -> None:
        new = event.data["new_state"]
        try:
            value = float(new.state) if new is not None else None
        except ValueError:
            value = None
        if value is None:
            return
        now = dt_util.utcnow()
        if self.stove_burning(now, value):
            self._stove_seen = now
            self.hass.async_create_task(self.async_stove_active(now))

    async def async_stove_active(self, now: datetime, current: str | None = None) -> None:
        """Kachel brandt: met de schakelaar aan meteen naar Actief."""
        self.data["kachel_nu"] = True
        if current is None:
            current = self.current_setting()
        if not self.auto_enabled or current is None or current == ri.ACTIVE:
            return
        if self._stove_switch is not None and now - self._stove_switch < timedelta(minutes=30):
            return  # net al geprobeerd; ebusd meldt de nieuwe stand nog terug
        try:
            if await vaillant_actuator.async_set_room_influence(self.hass, ri.ACTIVE):
                self._stove_switch = now
                await vaillant_actuator.async_request_read(self.hass)
                self.data["laatst_gezet"] = now.isoformat()
                self.data["laatst_gezet_reden"] = "kachel aan"
                _LOGGER.info("Houtkachel aan: ruimte-invloed naar Actief")
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Ruimte-invloed naar Actief (kachel) mislukt: %s", err)

    async def _async_metno_hours(self, now: datetime) -> list[tuple[float, float | None]] | None:
        """(temperatuur, wind) per uur voor de komende uren uit met.no, of None."""
        # Alleen lezen: weather.get_forecasts geeft de verwachting terug en stuurt niets aan.
        # (v0.11.1 vroeg de entiteit direct; dat gaf in HA niets terug, dus altijd open-meteo.)
        try:
            resp = await self.hass.services.async_call(  # alleen lezen
                "weather",
                "get_forecasts",
                {"entity_id": WEATHER_ENTITY, "type": "hourly"},
                blocking=True,
                return_response=True,
            )
        except Exception as err:  # noqa: BLE001 - terugval op open-meteo
            _LOGGER.warning("Ruimte-invloed: met.no-verwachting niet beschikbaar: %s", err)
            return None
        items = ((resp or {}).get(WEATHER_ENTITY) or {}).get("forecast") or []
        start = dt_util.as_utc(now)
        end = start + timedelta(hours=LOOKAHEAD_HOURS)
        out: list[tuple[float, float | None]] = []
        for item in items:
            when = dt_util.parse_datetime(str(item.get("datetime", "")))
            if when is None or not start < dt_util.as_utc(when) <= end:
                continue
            try:
                temp = float(item["temperature"])
            except (KeyError, TypeError, ValueError):
                continue
            try:
                wind = float(item["wind_speed"]) if item.get("wind_speed") is not None else None
            except (TypeError, ValueError):
                wind = None
            out.append((temp, wind))
        return out if len(out) >= LOOKAHEAD_HOURS // 2 else None

    def _open_meteo_hours(self, now: datetime) -> list[tuple[float, float | None]] | None:
        temps: dict[datetime, float] = getattr(self.coordinator, "_temps", {}) or {}
        winds: dict[datetime, float] = getattr(self.coordinator, "_wind", {}) or {}
        start = dt_util.as_utc(now).replace(minute=0, second=0, microsecond=0)
        hours = [start + timedelta(hours=h) for h in range(1, LOOKAHEAD_HOURS + 1)]
        out = [(temps[h], winds.get(h)) for h in hours if h in temps]
        return out if len(out) >= LOOKAHEAD_HOURS // 2 else None

    @staticmethod
    def _wp_samples(raw: dict[str, Any], quarters: list[ri.Quarter]) -> list[wp_bewaking.Sample]:
        """Laatste 4 uur meetregels voor de storingsbewaking."""
        cols = {name: i for i, name in enumerate(raw["kolommen"])}
        rows = raw["rijen"][-16:]
        recent = quarters[-40:]  # met 6 uur aanloop voor de kachelherkenning
        flags, after = ri.stove_masks(recent)
        excused = {
            q.t: stove or post or (q.pv_w is not None and q.pv_w >= ri.SUN_W)
            for q, stove, post in zip(recent, flags, after, strict=True)
        }
        by_t = {q.t: q for q in recent}
        out = []
        for row in rows:
            try:
                t = datetime.fromisoformat(row[0])
            except ValueError:
                continue
            q = by_t.get(t)
            out.append(
                wp_bewaking.Sample(
                    t=t,
                    demand_c=wp_bewaking._num(row[cols["aanvoer_gewenst_c"]]),
                    wp_w=wp_bewaking._num(row[cols["wp_vermogen_w"]]),
                    room=q.vrc if q else None,
                    setpoint=q.setpoint if q else None,
                    excused=excused.get(t, False),
                )
            )
        return out

    async def _forecast(
        self, now: datetime, wind_factor: float, fitted: ri.Fit | None = None
    ) -> dict[str, Any] | None:
        """Temperatuur en wind bij het huis voor de komende uren: gemiddeld en de koudste 3 uur."""
        source = "met.no"
        hours = await self._async_metno_hours(now)
        if hours is None:
            source = "open-meteo"
            hours = self._open_meteo_hours(now)
        if hours is None:
            return None
        t = [h[0] for h in hours]
        w = [h[1] for h in hours if h[1] is not None]
        wind_open = sum(w) / len(w) if w else 0.0
        local = [(h[0], (h[1] if h[1] is not None else wind_open) * wind_factor) for h in hours]
        wf, sf = (fitted.wind_factor, fitted.sun_factor) if fitted is not None else (0.0, 0.0)
        worst_t, worst_w = ri.worst_window(local, wf, sf)
        return {
            "buiten_c": round(sum(t) / len(t), 1),
            "wind_kmh": round(wind_open * wind_factor, 1),
            "wind_weerbericht_kmh": round(wind_open, 1),
            "koudste_3u_buiten_c": round(worst_t, 1),
            "koudste_3u_wind_kmh": round(worst_w, 1),
            "bron": source,
        }

    async def async_update(self, now: datetime) -> None:
        local = dt_util.as_local(now)
        try:
            raw = await self.hass.async_add_executor_job(
                meetlogger.read_rows,
                meetlogger.folder(self.hass),
                local - timedelta(days=LEARN_DAYS),
                local,
                COLUMNS,
                LEARN_DAYS * 96 + 200,
            )
        except OSError as err:
            _LOGGER.warning("Ruimte-invloed: meetdata niet leesbaar: %s", err)
            return
        quarters = ri.quarters_from_rows(raw["kolommen"], raw["rijen"])
        wind_factor, wind_quarters = ri.local_wind_factor(quarters)
        quarters = ri.localize_wind(quarters, wind_factor)
        blocks = ri.make_blocks(quarters, local)
        fitted = ri.fit(blocks)
        current = self.current_setting()
        forecast = await self._forecast(now, wind_factor, fitted)
        room, setpoint = self.room_now()
        guard = current == ri.EXPANDED and ri.room_too_cold(room, setpoint)
        advice: str | None = None
        t_eff: float | None = None
        if forecast is not None:
            advice, t_eff = ri.advise(
                current,
                fitted,
                forecast["koudste_3u_buiten_c"],
                forecast["koudste_3u_wind_kmh"],
                room=room,
                setpoint=setpoint,
            )
        elif guard:
            advice = ri.ACTIVE
        self.advice = advice
        stove_now = bool(quarters) and ri.stove_flags(quarters[-25:])[-1]
        if stove_now:
            self._stove_seen = max(self._stove_seen or now, now)
        stove_now = stove_now or self.stove_recent(dt_util.as_utc(now))
        self.data = ri.summary(blocks, fitted, current, advice, t_eff, forecast)
        self.data["automatisch"] = self.auto_enabled
        self.data["laatst_gezet"] = self._last_switch.isoformat() if self._last_switch else None
        self.data["kachel_nu"] = stove_now
        if forecast is not None:
            self.data["windchill_komend_c"] = round(
                ri.windchill(forecast["buiten_c"], forecast["wind_kmh"]), 1
            )
        self.data["windfactor_huis"] = wind_factor
        self.data["windfactor_huis_kwartieren"] = wind_quarters
        self.data["ondergrens_windchill_c"] = ri.FLOOR_CHILL if fitted.floor else None
        self.data["kamerbewaking"] = {"kamer_c": room, "setpoint_c": setpoint, "actief": guard}
        self.data["afwijkingen_24u"] = ri.anomalies(quarters, local)
        found = wp_bewaking.faults(self._wp_samples(raw, quarters), local)
        self.data["storingen"] = found
        self._notify_faults(found)
        self.data["berekend"] = local.isoformat(timespec="minutes")
        if guard and not stove_now:
            await self._async_set_guard(dt_util.as_utc(now))
            return
        await self._async_act(now, current, advice, fitted.reliable, stove_now)

    async def _async_act(
        self, now: datetime, current: str | None, advice: str | None, reliable: bool, stove_now: bool
    ) -> None:
        if stove_now and self.auto_enabled and current not in (None, ri.ACTIVE):
            await self.async_stove_active(dt_util.as_utc(now), current)
            return
        if advice is None or current is None or advice == current:
            if advice == current and self._notified:
                persistent_notification.async_dismiss(self.hass, NOTIFICATION_ID)
                self._notified = None
            return
        if (
            self.auto_enabled
            and reliable
            and not stove_now
            and (
                self._last_switch is None
                or now - self._last_switch
                >= (ri.SWITCH_TO_ACTIVE if advice == ri.ACTIVE else ri.SWITCH_TO_EXPANDED)
            )
        ):
            try:
                if await vaillant_actuator.async_set_room_influence(self.hass, advice):
                    self._last_switch = now
                    await vaillant_actuator.async_request_read(self.hass)
                    self.data["laatst_gezet"] = now.isoformat()
            except Exception as err:  # noqa: BLE001
                _LOGGER.warning("Ruimte-invloed zetten mislukt: %s", err)
            return
        if self._notified == advice:
            return
        self._notified = advice
        name = ri.NAMES.get(advice, advice)
        reden = self.data.get("basis", "")
        persistent_notification.async_create(
            self.hass,
            (
                f"HEMS adviseert de ruimte-invloed van de VRC op **{name}** te zetten "
                f"(nu {ri.NAMES.get(current, current)}). Gevoelstemperatuur komende "
                f"{LOOKAHEAD_HOURS} uur (koudste 3 uur): {self.data.get('gevoelstemperatuur_komend_c')} °C, "
                f"drempel {self.data.get('drempel_c')} °C. Basis: {reden}."
            ),
            title="Ruimte-invloed VRC",
            notification_id=NOTIFICATION_ID,
        )
