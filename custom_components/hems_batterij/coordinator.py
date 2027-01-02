"""Coördinator: leest Home Assistant, maakt het plan en draait de regellus.

Standaard kijkt de integratie alleen mee: dan wordt niets naar de batterijen
gestuurd. Pas als er in de opties batterijen als "door HEMS gestuurd" staan én de
schakelaar "HEMS stuurt" aan staat, stuurt de regellus die batterijen via
actuator.py. Batterijen die HEMS niet stuurt, tellen met hun vermogen mee als
"andere regelaar". De vergelijking draait in die stand om: HEMS echt tegen
simpel zelfverbruik op papier (zie shadow_zelfverbruik.py).
"""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, State, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_change,
    async_track_time_interval,
)
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .actuator import Command, MarstekActuator
from .const import (
    BATTERY_ALARM_SUFFIXES,
    BATTERY_ENTITY_PATTERNS,
    BATTERY_HEARTBEAT_PATTERNS,
    CONF_BATTERIES,
    CONF_CONTROLLED,
    CONF_CURTAIL_BOILER_SWITCH,
    CONF_CURTAIL_BOILER_TARGET,
    CONF_CURTAIL_BOILER_TEMP,
    CONF_CURTAIL_DPEL_SWITCH,
    CONF_CURTAIL_MAX_W,
    CONF_CURTAIL_PV_POWER,
    CONF_CURTAIL_SECOND_LIMIT,
    CONF_DEFAULT_EFFICIENCY,
    CONF_DEFAULT_LOAD_W,
    CONF_DHW_PLAN,
    CONF_DHW_PLAN_CURRENT,
    CONF_DHW_POWER,
    CONF_DHW_RESERVE,
    CONF_FEED_IN_COST_CT,
    CONF_HEAT_FORECAST,
    CONF_HEAT_LEARNING,
    CONF_HEAT_PLAN,
    CONF_HEAT_PLAN_CLIMATE,
    CONF_HEAT_PLAN_WIND,
    CONF_HEAT_POWER,
    CONF_HELIOS_ENTITIES,
    CONF_INVESTMENT_EUR,
    CONF_LEARN_DHW_DEFROST,
    CONF_LEARN_FLOOR_MODE,
    CONF_LEARN_HUMIDITY,
    CONF_LEARN_KITCHEN,
    CONF_LEARN_LEAD,
    CONF_LEARN_OUTDOOR,
    CONF_LEARN_ROOM,
    CONF_LEARN_STATUS,
    CONF_LEARN_TANK,
    CONF_LEARN_UP1,
    CONF_LEARN_UP2,
    CONF_LEARN_VRC_ROOM,
    CONF_LEARN_WEATHER,
    CONF_LEARN_YIELD,
    CONF_NETTING_ACTIVE,
    CONF_NETTING_END,
    CONF_P1_POWER,
    CONF_PRICE_FORECAST,
    CONF_PRICE_FORECAST_JEROEN,
    CONF_PRICE_FORECAST_URL,
    CONF_PRICE_SENSOR,
    CONF_PV_HOUR_CORRECTION,
    CONF_PV_INVERTED,
    CONF_PV_POWER,
    CONF_PV_SOURCE,
    CONF_SOLAR_FIRST_CT,
    CONF_SOLCAST_FACTOR,
    CONF_SOLCAST_FIELD,
    CONF_SOLCAST_TODAY,
    CONF_SOLCAST_TOMORROW,
    CONF_TRADE_MARGIN_CT,
    CONF_WEAR_CT,
    CONF_WEAR_ENTITY,
    DECISION_LOG_SIZE,
    DEFAULTS,
    DOMAIN,
    FAST_LOOP_SECONDS,
    FULL_RESET_KWH,
    FULL_TOLERANCE_KWH,
    JEROEN_MCP_URL,
    OPEN_METEO_URL,
    PLAN_STEP_KWH,
    PRICE_FORECAST_MAX_AGE_HOURS,
    PRICE_FORECAST_TIMEOUT_SECONDS,
    PV_SOURCE_HELIOS,
    PV_SOURCE_SOLCAST,
    REST_AFTER_FULL_HOURS,
    RS485_DISABLED,
    STALE_BATTERY_SECONDS,
    STALE_P1_SECONDS,
    STORAGE_KEY,
    STORAGE_VERSION,
)
from .controller import (
    BatteryState,
    ControllerSettings,
    ControlResult,
    ControlTarget,
    PowerCapLearner,
    PulseFilter,
    control_step,
    dhw_exclusion_w,
    force_charge_target,
)
from .curtail import CurtailController
from .forecast import (
    LoadProfile,
    PvPeriod,
    parse_helios_forecast,
    parse_solcast_detailed,
    pv_kwh_between,
)
from .heat import HeatModel, daily_means, parse_open_meteo
from .planner import (
    MODE_SAFETY,
    MODE_SELF_CONSUMPTION,
    BatteryModel,
    Plan,
    PlanSlot,
    PlanStep,
    Priorities,
    break_even_spread,
    make_plan,
)
from .price_forecast import (
    EPEX_SOURCE,
    JEROEN_SOURCE,
    ForecastBlock,
    ForecastPoint,
    ForecastSkill,
    Tariff,
    default_tariff,
    fit_tariff,
    forecast_blocks,
    hourly_band,
    hourly_buy,
    jeroen_request,
    parse_epexpredictor,
    parse_jeroen,
)
from .prices import PriceSlot, parse_zonneplan_forecast, upcoming_slots
from .pv_actuator import EnphaseDimActuator
from .pv_correction import PvHourCorrection
from .shadow import ShadowBattery
from .shadow_zelfverbruik import self_consumption_step
from .warmte_leren import HeatLearner, Readings
from .warmteplanner import HeatHour, HouseParams, make_heat_plan, setpoint_at, summary as heat_plan_summary
from .warmwaterplanner import DhwHour, DhwParams, block_cost, plan_days, summary as dhw_plan_summary

_LOGGER = logging.getLogger(__name__)

# Een opgeslagen schaduwstand die ouder is dan dit, is na een herstart niet meer
# te vertrouwen: dan opnieuw beginnen bij de echte stand.
SHADOW_MAX_RESTORE_SECONDS = 2 * 3600


@dataclass
class HemsData:
    """Alles wat de sensoren tonen."""

    curtail: dict[str, Any] = field(default_factory=dict)

    result: ControlResult | None = None
    plan: Plan | None = None
    house_w: float | None = None
    p1_w: float | None = None
    pv_w: float | None = None
    battery_actual_w: float | None = None
    battery_actual_per: dict[str, float | None] = field(default_factory=dict)
    soc_total_kwh: float | None = None
    efficiency: float | None = None
    wear_eur_per_kwh: float | None = None
    break_even_ct: float | None = None
    expected_saving_eur: float | None = None
    actual_grid_cost_today_eur: float = 0.0
    baseline_cost_today_eur: float = 0.0
    saving_total_eur: float = 0.0
    saving_since: datetime | None = None
    investment_eur: float = 0.0
    profile_filled_bins: int = 0
    decision_log: list[dict[str, Any]] = field(default_factory=list)
    shadow_soc_kwh: float | None = None
    shadow_cost_today_eur: float = 0.0
    shadow_saving_total_eur: float = 0.0
    shadow_since: datetime | None = None
    shadow_result: ControlResult | None = None
    pv_source: str | None = None
    pv_correction: dict[str, Any] = field(default_factory=dict)
    price_source: str | None = None
    price_forecast: dict[str, Any] = field(default_factory=dict)
    heat_forecast: dict[str, Any] = field(default_factory=dict)
    heat_learning: dict[str, Any] = field(default_factory=dict)
    heat_plan: dict[str, Any] = field(default_factory=dict)
    dhw_plan: dict[str, Any] = field(default_factory=dict)
    control_active: bool = False
    controlled: list[str] = field(default_factory=list)
    commands: dict[str, Command] = field(default_factory=dict)
    control_errors: list[str] = field(default_factory=list)
    other_battery_w: float | None = None
    hems_saving_total_eur: float = 0.0


# Minder dan dit (kWh per kwartier) telt niet als gepland ontladen.
_MIN_PLANNED_DISCHARGE_KWH = 0.03


def _target(step: PlanStep | None) -> ControlTarget | None:
    if step is None:
        return None
    return ControlTarget(
        mode=step.mode,
        fixed_w=step.fixed_w,
        max_charge_w=step.max_charge_w,
        max_discharge_w=step.max_discharge_w,
        reason=step.reason,
    )


def _float_state(state: State | None) -> float | None:
    if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN, "", None):
        return None
    try:
        return float(state.state)
    except (TypeError, ValueError):
        return None


def _float_attr(state: State | None, attr: str) -> float | None:
    if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
        return None
    try:
        return float(state.attributes.get(attr))
    except (TypeError, ValueError):
        return None


class HemsCoordinator(DataUpdateCoordinator[HemsData]):
    """Plant per kwartier en rekent elke paar seconden het gewenste vermogen uit."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(hass, _LOGGER, name=DOMAIN, update_interval=None, config_entry=entry)
        self.entry = entry
        self.settings = ControllerSettings()
        self._last_prices: list[PriceSlot] = []
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, f"{STORAGE_KEY}.{entry.entry_id}")
        self._unsubs: list[CALLBACK_TYPE] = []
        self._log: deque[dict[str, Any]] = deque(maxlen=DECISION_LOG_SIZE)
        self.profile = LoadProfile(default_w=float(self._conf(CONF_DEFAULT_LOAD_W)))
        self._plan: Plan | None = None
        self._previous_total: float | None = None
        # Pulserend verbruik (inductie) herkennen en dan een vast basisniveau leveren.
        self.pulse_filter = PulseFilter()
        # Wat elke batterij echt kan leveren als dat minder is dan zijn ingestelde grens.
        self.power_caps = PowerCapLearner()
        self._last_commanded: dict[str, float] = {}
        self._last_mode: str | None = None
        self._last_tick: datetime | None = None
        self._quarter_start: datetime | None = None
        self._quarter_energy_wh = 0.0
        self._quarter_seconds = 0.0
        self._cost_day: date | None = None
        self._cost_today = 0.0
        self._baseline_today = 0.0
        self._saving_total = 0.0
        self._saving_since: datetime | None = None
        # Laatste eindtijd van de bekende Zonneplan-prijzen: alleen als die verder komt, opnieuw plannen.
        self._last_price_end: datetime | None = None
        # Prijsvoorspelling voor de dagen na de bekende prijzen, en hoe goed die tot nu toe was.
        self._forecast_points: list[ForecastPoint] = []
        self._forecast_fetched: datetime | None = None
        self._forecast_error: str | None = None
        self._forecast_source: str | None = None
        self._tariff: Tariff | None = None
        self.forecast_skill = ForecastSkill()
        # Verwarming apart: kWh per dag tegen de buitentemperatuur, en per uur van de dag.
        self.heat_model = HeatModel()
        self._temps: dict[datetime, float] = {}
        self._wind: dict[datetime, float] = {}
        self._humid: dict[datetime, float] = {}
        self._weather_fetched: datetime | None = None
        self._weather_error: str | None = None
        self._heat_day: date | None = None
        self._heat_hourly = [0.0] * 24
        self._heat_seconds = 0.0
        self._heat_days: dict[date, float] = {}
        self._heat_line: tuple[float, float] | None = None
        self._heat_tz: Any = None
        # Zon: per uur van de dag leren hoe ver Solcast en Helios naast de opbrengst zitten.
        self.pv_correction = PvHourCorrection()
        # Zelflerend warmtemodel (COP, huis, vat) met voorstellen; stuurt niets.
        self.heat_learner = HeatLearner()
        self._pv_hour_start: datetime | None = None
        self._pv_hour_wh = 0.0
        self._pv_hour_seconds = 0.0
        self._pv_hour_forecast: dict[str, float] = {}
        self.shadow = ShadowBattery()
        self._shadow_cost_today = 0.0
        self._shadow_saving_total = 0.0
        self._shadow_plan: Plan | None = None
        self._shadow_result: ControlResult | None = None
        self._shadow_previous_total: float | None = None
        self._hems_saving_total = 0.0
        self._full_since: datetime | None = None  # sinds wanneer de batterijen vol zijn
        # Schakelaar "HEMS stuurt" (switch.py zet dit; standaard uit).
        self.control_enabled = False
        # Knop "Nu laden": vol laden tot dit percentage, los van het plan (standaard uit).
        self.force_charge = False
        self.force_charge_target_pct = 100.0
        # Loopt er nu een warmwaterrun die we uit het net laten komen?
        self._dhw_from_grid = False
        self._control_was_active = False
        self._actuators: dict[str, MarstekActuator] = {}
        self._tick_lock = asyncio.Lock()
        # Zonnepanelen dimmen als terugleveren geld kost (switch.py zet dit; standaard uit).
        self.curtail_enabled = False
        self.curtail = CurtailController()
        self._curtail_left_on = False  # stond het dimmen aan toen HEMS stopte?
        self.pv_actuator = EnphaseDimActuator(hass)
        self.data = HemsData()

    # ------------------------------------------------------------------ config
    def _conf(self, key: str) -> Any:
        if key in self.entry.options:
            return self.entry.options[key]
        return self.entry.data.get(key, DEFAULTS.get(key))

    @property
    def battery_prefixes(self) -> list[str]:
        raw = self._conf(CONF_BATTERIES) or ""
        return [p.strip() for p in str(raw).split(",") if p.strip()]

    @property
    def controlled_prefixes(self) -> list[str]:
        """Batterijen die HEMS mag sturen (uit de opties, en alleen bekende batterijen)."""
        raw = self._conf(CONF_CONTROLLED) or []
        if isinstance(raw, str):
            raw = [p.strip() for p in raw.split(",")]
        wanted = {str(p).strip() for p in raw if str(p).strip()}
        return [p for p in self.battery_prefixes if p in wanted]

    @property
    def control_active(self) -> bool:
        return self.control_enabled and bool(self.controlled_prefixes)

    def _actuator(self, prefix: str) -> MarstekActuator:
        if prefix not in self._actuators:
            self._actuators[prefix] = MarstekActuator(self.hass, prefix)
        return self._actuators[prefix]

    async def async_set_control(self, enabled: bool) -> None:
        """Schakelaar "HEMS stuurt" aan of uit."""
        self.control_enabled = enabled
        await self._async_fast_tick(dt_util.now())

    async def async_set_force_charge(self, enabled: bool) -> None:
        """Knop "Nu laden" aan of uit."""
        now = dt_util.now()
        if enabled and not self.control_active:
            self._add_log(now, "info", "Nu laden kan alleen als HEMS stuurt aan staat")
            self.force_charge = False
            self.async_update_listeners()
            return
        if enabled != self.force_charge:
            self.force_charge = enabled
            what = f"aangezet (tot {self.force_charge_target_pct:.0f}%)" if enabled else "uitgezet"
            self._add_log(now, "info", f"Nu laden {what}")
        await self._async_fast_tick(now)
        if not enabled:
            await self.async_replan("Nu laden klaar")

    # --------------------------------------------------------------- lifecycle
    async def async_start(self) -> None:
        stored = await self._store.async_load() or {}
        self.profile = LoadProfile.from_dict(
            stored.get("profile"), default_w=float(self._conf(CONF_DEFAULT_LOAD_W))
        )
        today = dt_util.now().date()
        if stored.get("cost_day") == today.isoformat():
            self._cost_day = today
            self._cost_today = float(stored.get("cost_today", 0.0))
            self._baseline_today = float(stored.get("baseline_today", 0.0))
            self._shadow_cost_today = float(stored.get("shadow_cost_today", self._cost_today))
        else:
            self._cost_day = today
        self._saving_total = float(stored.get("saving_total", 0.0))
        since = stored.get("saving_since")
        self._saving_since = dt_util.parse_datetime(since) if since else dt_util.now()
        self._shadow_saving_total = float(stored.get("shadow_saving_total", 0.0))
        self._hems_saving_total = float(stored.get("hems_saving_total", self._shadow_saving_total))
        saved_at = dt_util.parse_datetime(stored.get("saved_at") or "")
        if saved_at and (dt_util.now() - saved_at).total_seconds() <= SHADOW_MAX_RESTORE_SECONDS:
            self.shadow = ShadowBattery.from_dict(stored.get("shadow"))
        elif stored.get("shadow"):
            self._add_log(dt_util.now(), "info", "schaduwbatterij te oud; opnieuw gestart bij de echte stand")
        self._last_prices = _prices_from_store(stored.get("prices"))
        forecast = stored.get("price_forecast") or {}
        self._forecast_fetched = dt_util.parse_datetime(forecast.get("fetched") or "")
        self._forecast_points = _forecast_from_store(forecast.get("points"))
        self._forecast_source = forecast.get("source")
        self._tariff = Tariff.from_list(forecast.get("tariff"))
        self.forecast_skill = ForecastSkill.from_dict(stored.get("forecast_skill"))
        self.pv_correction = PvHourCorrection.from_dict(stored.get("pv_correction"))
        heat = stored.get("heat") or {}
        self.heat_model = HeatModel.from_dict(heat.get("model"))
        self._temps = _temps_from_store(heat.get("temps"))
        self._weather_fetched = dt_util.parse_datetime(heat.get("fetched") or "")
        self._heat_day = _date_or_none(heat.get("day"))
        hourly = heat.get("hourly")
        if isinstance(hourly, list) and len(hourly) == 24:
            self._heat_hourly = [float(x) for x in hourly]
        self._heat_seconds = float(heat.get("seconds") or 0.0)
        self.heat_learner = HeatLearner.from_dict(stored.get("heat_learning"))
        self._update_heat_learning()
        self._curtail_left_on = bool(stored.get("curtail_active"))

        self._unsubs.append(
            async_track_time_interval(self.hass, self._async_fast_tick, timedelta(seconds=FAST_LOOP_SECONDS))
        )
        self._unsubs.append(
            async_track_time_change(self.hass, self._async_quarter_tick, minute=[0, 15, 30, 45], second=5)
        )
        self._unsubs.append(
            async_track_state_change_event(
                self.hass, [self._conf(CONF_PRICE_SENSOR)], self._async_price_changed
            )
        )
        self._unsubs.append(
            async_track_time_change(self.hass, self._async_fetch_forecast, minute=7, second=30)
        )
        await self._async_fetch_forecast(dt_util.now())
        await self.async_replan("opstart")
        await self._async_fast_tick(dt_util.now())

    async def async_stop(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        if self._control_was_active:
            # Bij afsluiten of herladen niets achterlaten dat doorloopt: batterijen stil.
            await self._async_stop_controlled(dt_util.now(), "HEMS-integratie stopt")
        if self.curtail.active:
            # Ook geen gedimde panelen achterlaten.
            self.curtail.step(
                dt_util.now(), enabled=False, sell_now=None, p1_w=None, pv_w=None, batteries=[], max_w=0.0
            )
            await self._async_send_curtail(None, wait=True)
        await self._store.async_save(self._storage_payload())

    async def _async_stop_controlled(self, now: datetime, reason: str) -> None:
        # Wat HEMS echt heeft aangestuurd, ook als de opties intussen zijn gewijzigd.
        for prefix in list(self._actuators) or self.controlled_prefixes:
            await self._actuator(prefix).async_stop(now)
        self._add_log(now, "info", f"gestuurde batterijen stilgezet: {reason}")

    def _storage_payload(self) -> dict[str, Any]:
        return {
            "profile": self.profile.to_dict(),
            "cost_day": self._cost_day.isoformat() if self._cost_day else None,
            "cost_today": self._cost_today,
            "baseline_today": self._baseline_today,
            "saving_total": self._saving_total,
            "saving_since": self._saving_since.isoformat() if self._saving_since else None,
            "shadow": self.shadow.to_dict(),
            "shadow_cost_today": self._shadow_cost_today,
            "shadow_saving_total": self._shadow_saving_total,
            "hems_saving_total": self._hems_saving_total,
            "saved_at": dt_util.now().isoformat(),
            "curtail_active": self.curtail.active,
            "prices": [
                [p.start.isoformat(), p.end.isoformat(), p.buy, p.buy_ex_tax] for p in self._last_prices
            ],
            "price_forecast": {
                "fetched": self._forecast_fetched.isoformat() if self._forecast_fetched else None,
                "source": self._forecast_source,
                "points": [
                    [p.start.isoformat(), p.end.isoformat(), p.raw, p.low, p.high]
                    for p in self._forecast_points
                ],
                "tariff": self._tariff.to_list() if self._tariff else None,
            },
            "forecast_skill": self.forecast_skill.to_dict(),
            "pv_correction": self.pv_correction.to_dict(),
            "heat_learning": self.heat_learner.to_dict(),
            "heat": {
                "model": self.heat_model.to_dict(),
                "temps": [[int(t.timestamp()), v] for t, v in sorted(self._temps.items())],
                "fetched": self._weather_fetched.isoformat() if self._weather_fetched else None,
                "day": self._heat_day.isoformat() if self._heat_day else None,
                "hourly": [round(x, 4) for x in self._heat_hourly],
                "seconds": self._heat_seconds,
            },
        }

    # ------------------------------------------------------------- read state
    def _state(self, entity_id: str) -> State | None:
        return self.hass.states.get(entity_id)

    def _fresh(self, state: State | None, max_age: float, now: datetime) -> bool:
        if state is None:
            return False
        seen = getattr(state, "last_reported", None) or state.last_updated
        return (now - seen).total_seconds() <= max_age

    def _read_p1(self, now: datetime) -> float | None:
        state = self._state(self._conf(CONF_P1_POWER))
        value = _float_state(state)
        if value is None or not self._fresh(state, STALE_P1_SECONDS, now):
            return None
        return value

    def _read_pv(self) -> float | None:
        entities = self._conf(CONF_PV_POWER) or []
        if isinstance(entities, str):
            entities = [entities]
        inverted = bool(self._conf(CONF_PV_INVERTED))
        total = 0.0
        seen = False
        for entity_id in entities:
            value = _float_state(self._state(entity_id))
            if value is None:
                continue
            seen = True
            total += max(0.0, -value if inverted else value)
        return total if seen else None

    def _read_batteries(self, now: datetime) -> list[BatteryState]:
        default_eff = float(self._conf(CONF_DEFAULT_EFFICIENCY))
        batteries: list[BatteryState] = []
        for prefix in self.battery_prefixes:
            ent = {k: v.format(p=prefix) for k, v in BATTERY_ENTITY_PATTERNS.items()}
            soc_state = self._state(ent["soc"])
            power_state = self._state(ent["ac_power"])
            soc = _float_state(soc_state)
            power = _float_state(power_state)
            capacity = _float_state(self._state(ent["capacity"])) or 5.12
            eff_pct = _float_state(self._state(ent["efficiency"]))
            efficiency = eff_pct / 100.0 if eff_pct and 50.0 <= eff_pct <= 100.0 else default_eff
            soc_min = _float_state(self._state(ent["soc_min"]))
            soc_max = _float_state(self._state(ent["soc_max"]))
            alarms = [
                text
                for suffix, text in BATTERY_ALARM_SUFFIXES.items()
                if (s := self._state(f"binary_sensor.{prefix}_{suffix}")) is not None and s.state == "on"
            ]
            rs485 = self._state(ent["rs485_mode"])
            if rs485 is not None and rs485.state == RS485_DISABLED:
                alarms.append("RS485-besturing staat uit (batterij volgt geen opdrachten)")
            heartbeat = any(
                self._fresh(self._state(pattern.format(p=prefix)), STALE_BATTERY_SECONDS, now)
                for pattern in BATTERY_HEARTBEAT_PATTERNS
            )
            available = soc is not None and power is not None and heartbeat
            batteries.append(
                BatteryState(
                    name=prefix,
                    soc_pct=soc,
                    capacity_kwh=capacity,
                    ac_power_w=power,
                    max_charge_w=_float_state(self._state(ent["max_charge"])) or 2500.0,
                    max_discharge_w=_float_state(self._state(ent["max_discharge"])) or 2500.0,
                    soc_min_pct=soc_min if soc_min is not None else 12.0,
                    soc_max_pct=soc_max if soc_max is not None else 100.0,
                    available=available,
                    alarms=alarms,
                    efficiency=efficiency,
                )
            )
        return batteries

    def _planned_batteries(self, batteries: list[BatteryState]) -> list[BatteryState]:
        """Waarover het plan gaat: bij sturen alleen de gestuurde batterijen, anders alle."""
        if self.control_active:
            controlled = set(self.controlled_prefixes)
            return [b for b in batteries if b.name in controlled]
        return batteries

    def _wear_eur_per_kwh(self) -> float:
        entity_id = self._conf(CONF_WEAR_ENTITY)
        if entity_id:
            value = _float_state(self._state(entity_id))
            if value is not None and 0.0 <= value <= 50.0:
                return value / 100.0
        return float(self._conf(CONF_WEAR_CT)) / 100.0

    def _battery_model(self, batteries: list[BatteryState]) -> BatteryModel | None:
        usable = [b for b in batteries if b.soc_pct is not None]
        if not usable:
            return None
        capacity = sum(b.capacity_kwh for b in usable)
        efficiency = sum(b.efficiency * b.capacity_kwh for b in usable) / capacity
        return BatteryModel(
            capacity_kwh=capacity,
            soc_min_kwh=sum(b.capacity_kwh * b.soc_min_pct / 100.0 for b in usable),
            soc_max_kwh=sum(b.capacity_kwh * b.soc_max_pct / 100.0 for b in usable),
            max_charge_kw=sum(b.max_charge_w for b in usable) / 1000.0,
            max_discharge_kw=sum(b.max_discharge_w for b in usable) / 1000.0,
            roundtrip_efficiency=efficiency,
            wear_eur_per_kwh=self._wear_eur_per_kwh(),
        )

    def _netting_end(self) -> datetime:
        raw = str(self._conf(CONF_NETTING_END))
        try:
            day = date.fromisoformat(raw)
        except ValueError:
            day = date(2027, 1, 1)
        return dt_util.start_of_local_day(day)

    # ---------------------------------------------------------------- planning
    def _helios_raw(self, now: datetime) -> tuple[list[PvPeriod], list[str]]:
        """Helios-verwachting (alle velden opgeteld) en de velden zonder verwachting.

        Helios telt alleen als elk ingesteld veld een verwachting voor de komende
        tijd heeft; met één veld zou de verwachting maar half zo groot zijn.
        """
        field_name = str(self._conf(CONF_SOLCAST_FIELD))
        entities = self._conf(CONF_HELIOS_ENTITIES) or []
        if isinstance(entities, str):
            entities = [entities]
        periods: list[PvPeriod] = []
        missing = []
        for entity_id in entities:
            state = self._state(entity_id)
            found = parse_helios_forecast(state.attributes if state else None, field_name)
            if not any(p.end > now for p in found):
                missing.append(entity_id)
            periods.extend(found)
        if not entities:
            missing.append("geen sensoren")
        return periods, missing

    def _solcast_raw(self) -> list[PvPeriod]:
        field_name = str(self._conf(CONF_SOLCAST_FIELD))
        periods: list[PvPeriod] = []
        for key in (CONF_SOLCAST_TODAY, CONF_SOLCAST_TOMORROW):
            state = self._state(self._conf(key))
            periods.extend(parse_solcast_detailed(state.attributes if state else None, field_name))
        return periods

    def _corrected(self, periods: list[PvPeriod], source: str) -> list[PvPeriod]:
        """Zonverwachting met de geleerde factor per uur van de dag.

        Zolang een uur nog niet genoeg dagen heeft, geldt voor Solcast de vaste
        correctiefactor (Solcast zat ~30% te hoog) en voor Helios niets.
        """
        default = float(self._conf(CONF_SOLCAST_FACTOR)) if source == PV_SOURCE_SOLCAST else 1.0
        learned = self._conf(CONF_PV_HOUR_CORRECTION)
        result = []
        for period in periods:
            factor = None
            if learned:
                factor = self.pv_correction.factor(source, dt_util.as_local(period.start).hour)
            result.append(replace(period, kw=period.kw * (default if factor is None else factor)))
        return result

    def _pv_periods(self, now: datetime) -> tuple[list[PvPeriod], str]:
        """Zonverwachting uit de gekozen bron, met de andere als terugval."""
        if self._conf(CONF_PV_SOURCE) == PV_SOURCE_HELIOS:
            periods, missing = self._helios_raw(now)
            if not missing:
                return self._corrected(periods, PV_SOURCE_HELIOS), PV_SOURCE_HELIOS
            reason = f" (terugval: geen Helios-verwachting van {', '.join(missing)})"
            return self._corrected(self._solcast_raw(), PV_SOURCE_SOLCAST), PV_SOURCE_SOLCAST + reason
        solcast = self._solcast_raw()
        if any(p.end > now for p in solcast):
            return self._corrected(solcast, PV_SOURCE_SOLCAST), PV_SOURCE_SOLCAST
        periods, missing = self._helios_raw(now)
        if not missing:
            reason = " (terugval: geen Solcast-verwachting)"
            return self._corrected(periods, PV_SOURCE_HELIOS), PV_SOURCE_HELIOS + reason
        return self._corrected(solcast, PV_SOURCE_SOLCAST), PV_SOURCE_SOLCAST

    def _learn_pv(self, now: datetime, pv_w: float | None, dt: float) -> None:
        """Zonopbrengst per uur optellen; na elk uur per bron de verwachting ernaast leggen.

        De verwachting voor een uur is wat de bron aan het begin van dat uur gaf
        (ongecorrigeerd), zodat de factor precies corrigeert wat de planner gebruikt.
        """
        hour = dt_util.as_local(now).replace(minute=0, second=0, microsecond=0)
        if hour != self._pv_hour_start:
            # Alleen uren met genoeg metingen (een herstart midden in een uur telt niet).
            if self._pv_hour_start is not None and self._pv_hour_seconds >= 2700:
                actual = self._pv_hour_wh / 1000.0 * 3600.0 / self._pv_hour_seconds
                for source, kwh in self._pv_hour_forecast.items():
                    self.pv_correction.record(source, self._pv_hour_start, actual, kwh)
                self._store.async_delay_save(self._storage_payload, 60)
            self._pv_hour_start = hour
            self._pv_hour_wh = 0.0
            self._pv_hour_seconds = 0.0
            end = hour + timedelta(hours=1)
            self._pv_hour_forecast = {}
            solcast = self._solcast_raw()
            if any(p.end > hour for p in solcast):
                self._pv_hour_forecast[PV_SOURCE_SOLCAST] = pv_kwh_between(solcast, hour, end)
            helios, missing = self._helios_raw(now)
            if not missing:
                self._pv_hour_forecast[PV_SOURCE_HELIOS] = pv_kwh_between(helios, hour, end)
        if pv_w is not None and dt:
            self._pv_hour_wh += pv_w * dt / 3600.0
            self._pv_hour_seconds += dt

    async def _async_fetch_weather(self, now: datetime) -> None:
        """Uurweer ophalen (elk uur) voor de verwachte verwarming en de warmteplanner."""
        if not self._conf(CONF_HEAT_FORECAST) and not self._conf(CONF_HEAT_PLAN):
            return
        url = OPEN_METEO_URL.format(lat=self.hass.config.latitude, lon=self.hass.config.longitude)
        try:
            session = async_get_clientsession(self.hass)
            async with asyncio.timeout(PRICE_FORECAST_TIMEOUT_SECONDS), session.get(url) as response:
                response.raise_for_status()
                payload = await response.json(content_type=None)
                temps = parse_open_meteo(payload)
        except Exception as err:  # noqa: BLE001 - zonder nieuw weer gewoon verder met het oude
            if self._weather_error is None:
                self._add_log(now, "info", f"weersverwachting niet opgehaald: {err}")
            self._weather_error = str(err)
            return
        if not temps:
            self._weather_error = "lege of onleesbare weersverwachting"
            return
        self._weather_error = None
        self._weather_fetched = now
        # Bewaren wat we hadden (voor het daggemiddelde van gisteren) plus het nieuwe.
        horizon = now - timedelta(days=3)
        self._temps = {t: v for t, v in self._temps.items() if t >= horizon}
        self._temps.update(temps)
        self._wind = parse_open_meteo(payload, "wind_speed_10m")
        self._humid = parse_open_meteo(payload, "relative_humidity_2m")

    async def _async_fetch_forecast(self, now: datetime) -> None:
        """Haal de prijsvoorspelling op (elk uur) en leer van eerdere voorspellingen.

        Eerst jeroen.nl (met 80%-band); lukt dat niet, dan EpexPredictor via de ingestelde URL.
        """
        await self._async_fetch_weather(now)
        if not self._conf(CONF_PRICE_FORECAST):
            return
        session = async_get_clientsession(self.hass)
        errors: list[str] = []
        points: list[ForecastPoint] = []
        source = ""
        if self._conf(CONF_PRICE_FORECAST_JEROEN):
            try:
                async with (
                    asyncio.timeout(PRICE_FORECAST_TIMEOUT_SECONDS),
                    session.post(
                        JEROEN_MCP_URL,
                        json=jeroen_request(),
                        headers={"Accept": "application/json, text/event-stream"},
                    ) as response,
                ):
                    response.raise_for_status()
                    points = parse_jeroen(await response.json(content_type=None))
                if not points:
                    errors.append(f"{JEROEN_SOURCE}: lege of onleesbare voorspelling")
            except Exception as err:  # noqa: BLE001 - elke fout: door naar de terugval
                errors.append(f"{JEROEN_SOURCE}: {err}")
            source = JEROEN_SOURCE
        url = str(self._conf(CONF_PRICE_FORECAST_URL) or "")
        if not points and url:
            try:
                async with asyncio.timeout(PRICE_FORECAST_TIMEOUT_SECONDS), session.get(url) as response:
                    response.raise_for_status()
                    points = parse_epexpredictor(await response.json(content_type=None))
                if not points:
                    errors.append(f"{EPEX_SOURCE}: lege of onleesbare voorspelling")
            except Exception as err:  # noqa: BLE001 - elke fout: gewoon zonder (nieuwe) voorspelling verder
                errors.append(f"{EPEX_SOURCE}: {err}")
            source = EPEX_SOURCE
        error = "; ".join(errors) or None
        if error and error != self._forecast_error:
            self._add_log(now, "info", f"prijsvoorspelling: {error}")
        self._forecast_error = error
        if not points:
            return
        self._forecast_points = points
        self._forecast_fetched = now
        self._forecast_source = source
        tariff = fit_tariff(self._last_prices, points)
        if tariff is not None:
            self._tariff = tariff
        # Leren: de eerste voorspelling van elke dag bewaren voor wat Zonneplan nog niet kent,
        # en eerdere voorspellingen naast de echte prijzen leggen.
        known_until = max((p.end for p in self._last_prices), default=now)
        tariff_now = self._tariff or default_tariff()
        hourly = {
            hour: buy
            for hour, (buy, _ex) in hourly_buy(points, tariff_now, now.tzinfo).items()
            if hour >= known_until
        }
        # jeroen.nl rekent rond 03:00 UTC; vóór 06:00 is het nog de run van gisteren.
        upcoming = [p.buy for p in self._last_prices if p.end > now]
        reference = sum(upcoming) / len(upcoming) if upcoming else None
        if now.hour >= 6:
            self.forecast_skill.record(
                now, hourly, hourly_band(points, tariff_now, now.tzinfo), reference=reference
            )
        self.forecast_skill.score(self._last_prices, now.tzinfo)
        await self._store.async_save(self._storage_payload())

    def _prepare_heat(self, now: datetime) -> None:
        """Daggemiddelden en de geleerde lijn klaarzetten voor _load_kwh (één keer per plan)."""
        info: dict[str, Any] = {"actief": bool(self._conf(CONF_HEAT_FORECAST))}
        self.data.heat_forecast = info
        self._heat_days = {}
        self._heat_line = None
        if not info["actief"]:
            return
        info.update(self.heat_model.summary())
        info["weer_opgehaald"] = self._weather_fetched.isoformat() if self._weather_fetched else None
        info["fout"] = self._weather_error
        fresh = (
            self._weather_fetched is not None
            and (now - self._weather_fetched).total_seconds() <= PRICE_FORECAST_MAX_AGE_HOURS * 3600
        )
        if not fresh:
            return
        tz = self._heat_tz = now.tzinfo
        self._heat_days = {d: t for d, t in daily_means(self._temps, tz).items() if d >= now.date()}
        self._heat_line = self.heat_model.fit()
        info["per_dag"] = [
            {
                "datum": d.isoformat(),
                "buiten_gem": round(t, 1),
                "verwarming_kwh": round(self.heat_model.day_kwh(t, self._heat_line), 1),
            }
            for d, t in sorted(self._heat_days.items())
        ]

    def _load_kwh(self, start: datetime, end: datetime) -> float:
        """Verwacht huisverbruik: het profiel (zonder verwarming) plus verwachte verwarming."""
        load = self.profile.kwh_between(start, end)
        if self._heat_days and self._conf(CONF_HEAT_FORECAST):
            load += self.heat_model.kwh_between(start, end, self._heat_days, self._heat_tz, self._heat_line)
        return load

    def _forecast_slots(
        self,
        prices: list[PriceSlot],
        now: datetime,
        netting_end: datetime,
        feed_in_cost: float,
        pv_periods: list[PvPeriod],
    ) -> list[PlanSlot]:
        """Uurblokken met (gedempte) voorspelde prijzen na de bekende prijzen."""
        info: dict[str, Any] = {"actief": bool(self._conf(CONF_PRICE_FORECAST))}
        self.data.price_forecast = info
        if not info["actief"]:
            return []
        info["bron"] = self._forecast_source
        info["opgehaald"] = self._forecast_fetched.isoformat() if self._forecast_fetched else None
        info["fout"] = self._forecast_error
        info["per_dag_vooruit"] = self.forecast_skill.summary()
        fresh = (
            self._forecast_fetched is not None
            and (now - self._forecast_fetched).total_seconds() <= PRICE_FORECAST_MAX_AGE_HOURS * 3600
        )
        if not fresh or not self._forecast_points or not prices:
            return []
        tariff = self._tariff or default_tariff()
        info["omrekening"] = "geleerd" if tariff.fitted_on else "standaard"
        reference = sum(p.buy for p in prices) / len(prices)
        blocks = forecast_blocks(
            self._forecast_points, tariff, self.forecast_skill, prices[-1].end, now, reference
        )
        if not blocks:
            return []
        info["tot"] = blocks[-1].end.isoformat()
        bands = hourly_band(self._forecast_points, tariff, now.tzinfo)
        per_day: dict[str, list[ForecastBlock]] = {}
        for block in blocks:
            per_day.setdefault(block.start.date().isoformat(), []).append(block)
        days: list[dict[str, Any]] = []
        for day, group in per_day.items():
            entry: dict[str, Any] = {
                "datum": day,
                "gemiddeld_ct": round(sum(b.buy_raw for b in group) / len(group) * 100, 1),
                "laagste_ct": round(min(b.buy_raw for b in group) * 100, 1),
                "hoogste_ct": round(max(b.buy_raw for b in group) * 100, 1),
                "vertrouwen": group[0].trust,
                "vertrouwen_patroon": group[0].shape_trust,
            }
            day_bands = [bands[b.start] for b in group if b.start in bands]
            if day_bands:
                entry["band_80pct_ct"] = [
                    round(sum(lo for lo, _ in day_bands) / len(day_bands) * 100, 1),
                    round(sum(hi for _, hi in day_bands) / len(day_bands) * 100, 1),
                ]
            days.append(entry)
        info["dagen"] = days
        slots: list[PlanSlot] = []
        for block in blocks:
            if block.start < netting_end:
                sell = block.buy
            else:
                sell = block.buy_ex_tax - feed_in_cost
            slots.append(
                PlanSlot(
                    start=block.start,
                    end=block.end,
                    buy=block.buy,
                    sell=sell,
                    pv_kwh=pv_kwh_between(pv_periods, block.start, block.end),
                    load_kwh=self._load_kwh(block.start, block.end),
                    forecast=True,
                )
            )
        return slots

    async def async_replan(self, trigger: str) -> None:
        now = dt_util.now()
        all_batteries = self._read_batteries(now)
        # Met geleerde grenzen: een batterij die maar 800 W kan ontladen, plannen we zo.
        batteries = self.power_caps.apply(self._planned_batteries(all_batteries), now)
        model = self._battery_model(batteries)
        price_state = self._state(self._conf(CONF_PRICE_SENSOR))
        fresh = parse_zonneplan_forecast(price_state.attributes if price_state else None)
        if fresh:
            self._last_prices = fresh
            self.data.price_source = "zonneplan"
        else:
            # Zonder internet zet Zonneplan de sensor op 'niet beschikbaar', terwijl de
            # prijzen tot en met morgen vaak al binnen waren: blijf daarmee plannen.
            fresh = self._last_prices
            self.data.price_source = "laatst bekend (Zonneplan niet bereikbaar)" if fresh else None
        prices = upcoming_slots(fresh, now)
        if model is None or not prices:
            self._plan = None
            self._shadow_plan = None
            missing = "geen prijzen" if not prices else "geen batterijdata"
            self._add_log(now, MODE_SAFETY, f"geen plan: {missing}")
            return

        pv_periods, self.data.pv_source = self._pv_periods(now)
        self.data.pv_correction = {
            source: {"dagen": self.pv_correction.days(source), "per_uur": self.pv_correction.factors(source)}
            for source in (PV_SOURCE_SOLCAST, PV_SOURCE_HELIOS)
        } | {"actief": bool(self._conf(CONF_PV_HOUR_CORRECTION))}
        self._prepare_heat(now)

        # Tijdens saldering is terugleveren evenveel waard als afnemen; daarna (of als
        # die optie uit staat, bijvoorbeeld bij een jaaroverschot) de kale prijs.
        netting_end = self._netting_end() if self._conf(CONF_NETTING_ACTIVE) else now
        feed_in_cost = float(self._conf(CONF_FEED_IN_COST_CT)) / 100.0
        slots: list[PlanSlot] = []
        for price in prices:
            start = max(price.start, now)
            end = price.end
            if (end - start).total_seconds() < 30:
                continue
            if price.start < netting_end:
                sell = price.buy  # saldering: belasting komt terug
            else:
                sell = price.buy_ex_tax - feed_in_cost  # alleen kale prijs, minus eventuele kosten
            slots.append(
                PlanSlot(
                    start=start,
                    end=end,
                    buy=price.buy,
                    sell=sell,
                    pv_kwh=pv_kwh_between(pv_periods, start, end),
                    load_kwh=self._load_kwh(start, end),
                )
            )
        slots.extend(self._forecast_slots(prices, now, netting_end, feed_in_cost, pv_periods))
        if self.curtail_enabled:
            # Wat gedimd kan worden, hoeft bij een negatieve prijs niet tegen betaling het net op;
            # dan hoeft HEMS daar ook niet vooraf goedkoop voor te verkopen.
            max_kw = float(self._conf(CONF_CURTAIL_MAX_W)) / 1000.0
            slots = [replace(slot, curtail_kwh=max_kw * slot.hours) for slot in slots]
        soc_now = sum(b.soc_kwh for b in batteries if b.soc_pct is not None)
        priorities = Priorities(
            solar_first_eur_per_kwh=float(self._conf(CONF_SOLAR_FIRST_CT)) / 100.0,
            trade_margin_eur_per_kwh=float(self._conf(CONF_TRADE_MARGIN_CT)) / 100.0,
            rest_until=self._rest_until(soc_now, model.soc_max_kwh, now),
        )
        plan = await self.hass.async_add_executor_job(
            make_plan, slots, model, soc_now, now, PLAN_STEP_KWH, priorities
        )
        self._plan = plan
        await self._async_heat_plan(now, slots)
        self._dhw_plan(now, slots)
        if self.control_active:
            # Bij echt sturen doet de schaduw simpel zelfverbruik; daar hoort geen tweede HEMS-plan bij.
            self._shadow_plan = None
        else:
            # Tweede, losse plan vanaf de schaduwstand: alleen voor de besparingsvergelijking.
            self.shadow.sync(batteries, now)
            shadow_soc = sum(b.soc_kwh for b in self.shadow.apply(batteries) if b.soc_pct is not None)
            self._shadow_plan = await self.hass.async_add_executor_job(
                make_plan, slots, model, shadow_soc, now, PLAN_STEP_KWH, priorities
            )
        saving = plan.expected_saving_eur(soc_now)
        self.data.expected_saving_eur = saving
        first = plan.steps[0] if plan.steps else None
        self._add_log(
            now,
            first.mode if first else MODE_SAFETY,
            f"nieuw plan ({trigger}): {len(plan.steps)} kwartieren, verwachte besparing "
            f"€{saving:.2f}, zon: {self.data.pv_source}; nu: {first.reason if first else '-'}",
        )

    def _rest_until(self, soc_now: float, soc_max: float, now: datetime) -> datetime | None:
        """Tot wanneer de batterijen na vol laden stil moeten blijven (balanceren)."""
        if soc_now >= soc_max - FULL_TOLERANCE_KWH:
            if self._full_since is None:
                self._full_since = now
        elif soc_now < soc_max - FULL_RESET_KWH:
            self._full_since = None
        if self._full_since is None:
            return None
        until = self._full_since + timedelta(hours=REST_AFTER_FULL_HOURS)
        return until if until > now else None

    def _hour_value(self, series: dict[datetime, float], moment: datetime) -> float | None:
        key = moment.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
        return series.get(key)

    def _heat_params(self) -> HouseParams:
        learned = self.heat_learner.planner_inputs() if self._conf(CONF_HEAT_LEARNING) else {}
        wind = _float_state(self._state(self._conf(CONF_HEAT_PLAN_WIND)))
        kwargs: dict[str, Any] = {k: v for k, v in learned.items() if v is not None}
        if wind is not None and 0 <= wind <= 1:
            kwargs["wind_factor"] = wind
        parts = sorted(
            {
                "huis" if "loss_w_per_k" in learned else "",
                "cop" if "cop_a" in learned else "",
                "draaiuur" if "run_kwh_heat" in learned else "",
            }
            - {""}
        )
        kwargs["source"] = "geleerd: " + ", ".join(parts) if parts else "standaard"
        return HouseParams(**kwargs)

    async def _async_heat_plan(self, now: datetime, slots: list[PlanSlot]) -> None:
        """Warmteplan per uur: wanneer stoken het goedkoopst is. Alleen advies, stuurt niets."""
        if not self._conf(CONF_HEAT_PLAN):
            self.data.heat_plan = {}
            return
        room = _float_state(self._state(self._conf(CONF_LEARN_ROOM)))
        if room is None or not -10 < room < 40:
            self.data.heat_plan = {"advies": "geen plan", "reden": "geen kamertemperatuur"}
            return
        climate = self._state(self._conf(CONF_HEAT_PLAN_CLIMATE))
        program = climate.attributes.get("time_program_heating") if climate else None
        t_now = _float_state(self._state(self._conf(CONF_LEARN_OUTDOOR)))
        # Kwartierprijzen per uur middelen (gewogen naar duur).
        by_hour: dict[datetime, list[Any]] = {}
        for slot in slots:
            hour = slot.start.replace(minute=0, second=0, microsecond=0)
            secs = (slot.end - slot.start).total_seconds()
            entry = by_hour.setdefault(hour, [0.0, 0.0, 0.0, False])
            entry[0] += slot.buy * secs
            entry[1] += secs
            entry[2] += slot.pv_kwh
            entry[3] = entry[3] or slot.forecast
        hours: list[HeatHour] = []
        default_sp = setpoint_at(program, now, 20.0)
        for hour in sorted(by_hour):
            price_secs, secs, pv, forecast = by_hour[hour]
            if secs <= 0:
                continue
            t_out = self._hour_value(self._temps, hour)
            if t_out is None:
                t_out = t_now
            if t_out is None:
                break  # zonder buitentemperatuur geen zinnige planning meer
            hours.append(
                HeatHour(
                    start=hour,
                    price=price_secs / secs,
                    t_out=t_out,
                    setpoint=setpoint_at(program, hour + timedelta(minutes=30), default_sp),
                    wind=self._hour_value(self._wind, hour) or 0.0,
                    humidity=self._hour_value(self._humid, hour),
                    pv_kwh=pv,
                    forecast=bool(forecast),
                )
            )
        if not hours:
            self.data.heat_plan = {"advies": "geen plan", "reden": "geen prijzen of weer"}
            return
        params = self._heat_params()
        status = self._state(self._conf(CONF_LEARN_STATUS))
        running = bool(status and status.state == "heat_compressor_active")
        plan = await self.hass.async_add_executor_job(make_heat_plan, hours, params, room, running)
        info = heat_plan_summary(plan, params, room)
        vrc = _float_state(self._state(self._conf(CONF_LEARN_VRC_ROOM)))
        kitchen = _float_state(self._state(self._conf(CONF_LEARN_KITCHEN)))
        info["kachel"] = vrc is not None and kitchen is not None and vrc - kitchen > 1.0
        info["berekend"] = now.isoformat()
        self.data.heat_plan = info

    def _dhw_plan(self, now: datetime, slots: list[PlanSlot]) -> None:
        """Warmwaterplan met eigen zon. Alleen rekenen en vergelijken, stuurt niets."""
        if not self._conf(CONF_DHW_PLAN):
            self.data.dhw_plan = {}
            return
        # Kwartieren per uur: prijzen gewogen middelen, zon en verbruik optellen.
        by_hour: dict[datetime, list[Any]] = {}
        for slot in slots:
            hour = slot.start.replace(minute=0, second=0, microsecond=0)
            secs = (slot.end - slot.start).total_seconds()
            e = by_hour.setdefault(hour, [0.0, 0.0, 0.0, 0.0, 0.0, False])
            e[0] += slot.buy * secs
            e[1] += slot.sell * secs
            e[2] += secs
            e[3] += slot.pv_kwh
            e[4] += slot.load_kwh
            e[5] = e[5] or slot.forecast
        t_now = _float_state(self._state(self._conf(CONF_LEARN_OUTDOOR)))
        hours: list[DhwHour] = []
        for hour in sorted(by_hour):
            buy_s, sell_s, secs, pv, load, forecast = by_hour[hour]
            if secs <= 0:
                continue
            t_out = self._hour_value(self._temps, hour)
            if t_out is None:
                t_out = t_now
            if t_out is None:
                break
            hours.append(
                DhwHour(
                    start=hour,
                    buy=buy_s / secs,
                    sell=sell_s / secs,
                    pv_kwh=pv,
                    load_kwh=load,
                    t_out=t_out,
                    forecast=bool(forecast),
                )
            )
        params = (
            DhwParams(**self.heat_learner.dhw_planner_inputs())
            if self._conf(CONF_HEAT_LEARNING)
            else DhwParams()
        )
        tz = dt_util.get_default_time_zone()
        plans = plan_days(hours, params, tz)
        current = None
        cur_state = self._state(self._conf(CONF_DHW_PLAN_CURRENT))
        cur_start = dt_util.parse_datetime(cur_state.state) if cur_state else None
        if cur_start is not None:
            if cur_start.tzinfo is None:
                cur_start = cur_start.replace(tzinfo=tz)
            first = next((i for i, h in enumerate(hours) if h.start == cur_start.astimezone(UTC)), None)
            if first is not None:
                current = block_cost(hours[first : first + params.block_hours], params)
        info = dhw_plan_summary(plans, tz, current)
        info["berekend"] = now.isoformat()
        self.data.dhw_plan = info

    @callback
    def _async_price_changed(self, event: Event) -> None:
        new_state: State | None = event.data.get("new_state")
        slots = parse_zonneplan_forecast(new_state.attributes if new_state else None)
        if not slots:
            return
        last_end = max(s.end for s in slots)
        if self._last_price_end is None or last_end > self._last_price_end:
            # Nieuwe prijzen (bijvoorbeeld die van morgen) binnen: opnieuw plannen. Zonneplan
            # laat elk uur ook het verstreken uur vallen; dat is geen reden om midden in een
            # kwartier opnieuw te plannen (dat gaf elk uur ~4 minuten zelfverbruik i.p.v.
            # vasthouden, omdat een restkwartier van een paar minuten te klein is voor de planner).
            self._last_price_end = last_end
            self.hass.async_create_task(self.async_replan("nieuwe prijzen"))

    async def _async_quarter_tick(self, now: datetime) -> None:
        await self.async_replan("kwartier")

    # ---------------------------------------------------------------- fast loop
    async def _async_fast_tick(self, now: datetime) -> None:
        # Niet twee regelrondes door elkaar (de schakelaar start er ook een).
        async with self._tick_lock:
            await self._async_fast_tick_locked()

    async def _async_fast_tick_locked(self) -> None:
        now = dt_util.now()
        batteries = self._read_batteries(now)
        p1 = self._read_p1(now)
        pv = self._read_pv()
        battery_total = sum(b.ac_power_w or 0.0 for b in batteries)
        house = None
        if p1 is not None:
            house = p1 + (pv or 0.0) + battery_total

        active = self.control_active
        if active != self._control_was_active:
            await self._async_control_changed(now, active)
        controlled_names = set(self.controlled_prefixes) if active else set()
        planned = [b for b in batteries if b.name in controlled_names] if active else batteries
        others_w = sum(b.ac_power_w or 0.0 for b in batteries if b.name not in controlled_names)
        planned_w = sum(b.ac_power_w or 0.0 for b in planned)
        # Schaduw: bij meekijken HEMS op papier voor alle batterijen; bij sturen simpel
        # zelfverbruik op papier voor de gestuurde batterijen.
        shadow_basis = planned if active else batteries

        dt = (now - self._last_tick).total_seconds() if self._last_tick else 0.0
        if not 0 < dt <= 60:
            dt = 0.0
        prev_shadow = self._shadow_result
        self.shadow.sync(shadow_basis, now)
        if prev_shadow is not None:
            # Het vorige schaduwvoorstel gold tot nu: laat het op de schaduwstand inwerken.
            self.shadow.integrate(prev_shadow.per_battery_w, dt, shadow_basis)
        shadow_grid = None
        if p1 is not None and prev_shadow is not None:
            # Netmeting als de schaduw het voor het zeggen had gehad.
            shadow_grid = p1 + planned_w - prev_shadow.total_w
        self._learn_pv(now, pv, dt)
        self._learn_heat_model(now, pv, dt)
        self._learn(now, house, p1, battery_total, shadow_grid, hems_is_real=active)

        step = self._plan.step_at(now) if self._plan else None
        target = _target(step)
        target = self._with_dhw_reserve(target, now)
        if self.force_charge:
            forced = force_charge_target(planned, self.force_charge_target_pct) if active else None
            if forced is not None:
                target = forced
            else:
                # Doel bereikt (of HEMS stuurt niet meer): knop uit en weer volgens plan.
                self.force_charge = False
                reached = "doel bereikt" if active else "HEMS stuurt staat uit"
                self._add_log(now, "info", f"Nu laden gestopt: {reached}")
                self.hass.async_create_task(self.async_replan("Nu laden klaar"))
        if active:
            for b in planned:
                asked = self._last_commanded.get(b.name, 0.0)
                note = self.power_caps.observe(b.name, asked, b.ac_power_w, now)
                if note:
                    mode = target.mode if target else MODE_SAFETY
                    self._add_log(now, mode, f"{note}; rest naar de andere batterij")
            planned = self.power_caps.apply(planned, now)
        else:
            self._last_commanded.clear()
        pulse_floor = self.pulse_filter.update(now, (p1 + planned_w) if (p1 is not None and active) else None)
        result = control_step(
            target,
            p1,
            planned,
            self._previous_total,
            self.settings,
            other_battery_w=others_w if active else 0.0,
            pulse_floor_w=pulse_floor,
        )
        self._previous_total = result.total_w if result.mode != MODE_SAFETY else None

        commands: dict[str, Command] = {}
        errors: list[str] = []
        if active:
            for b in planned:
                watt = result.per_battery_w.get(b.name, 0.0) if b.usable else 0.0
                max_w = b.max_discharge_w if watt > 0 else b.max_charge_w
                actuator = self._actuator(b.name)
                commands[b.name] = await actuator.async_apply(watt, max_w, now)
                self._last_commanded[b.name] = max(-max_w, min(max_w, watt))
                if actuator.last_error:
                    errors.append(actuator.last_error)

        if active:
            shadow_batteries = self.shadow.apply(shadow_basis)
            residual = (p1 + planned_w) if p1 is not None else 0.0
            per = (
                self_consumption_step(residual, shadow_batteries, self.settings)
                if p1 is not None
                else {b.name: 0.0 for b in shadow_batteries}
            )
            self._shadow_result = ControlResult(
                mode=MODE_SELF_CONSUMPTION,
                total_w=round(sum(per.values()), 0),
                per_battery_w=per,
                reason="schaduw: simpel zelfverbruik",
            )
        else:
            shadow_step = self._shadow_plan.step_at(now) if self._shadow_plan else None
            shadow_result = control_step(
                _target(shadow_step),
                p1,
                self.shadow.apply(batteries),
                self._shadow_previous_total,
                self.settings,
            )
            self._shadow_previous_total = shadow_result.total_w if shadow_result.mode != MODE_SAFETY else None
            self._shadow_result = shadow_result

        if result.mode != self._last_mode:
            self._add_log(now, result.mode, result.reason, total_w=result.total_w)
            self._last_mode = result.mode

        await self._curtail_tick(now, p1, batteries)

        model = self._battery_model(planned)
        data = self.data
        data.result = result
        data.plan = self._plan
        data.p1_w = p1
        data.pv_w = pv
        data.house_w = house
        data.battery_actual_w = planned_w if planned else None
        data.battery_actual_per = {b.name: b.ac_power_w for b in batteries}
        data.soc_total_kwh = sum(b.soc_kwh for b in batteries if b.soc_pct is not None)
        data.efficiency = model.roundtrip_efficiency if model else None
        data.wear_eur_per_kwh = model.wear_eur_per_kwh if model else None
        if model and step:
            data.break_even_ct = 100.0 * break_even_spread(
                step.buy, model.roundtrip_efficiency, model.wear_eur_per_kwh
            )
        data.actual_grid_cost_today_eur = self._cost_today
        data.baseline_cost_today_eur = self._baseline_today
        data.saving_total_eur = self._saving_total
        data.saving_since = self._saving_since
        data.investment_eur = float(self._conf(CONF_INVESTMENT_EUR))
        data.profile_filled_bins = self.profile.filled_bins
        data.decision_log = list(self._log)
        data.shadow_soc_kwh = self.shadow.total_kwh
        data.shadow_result = self._shadow_result
        data.shadow_cost_today_eur = self._shadow_cost_today
        data.shadow_saving_total_eur = self._shadow_saving_total
        data.hems_saving_total_eur = self._hems_saving_total
        data.shadow_since = self.shadow.since
        data.control_active = active
        data.controlled = sorted(controlled_names)
        data.commands = commands
        data.control_errors = errors
        data.other_battery_w = others_w if active else None
        data.curtail = self.curtail.as_dict() | {
            "ingeschakeld": self.curtail_enabled,
            "fout": self.pv_actuator.last_error,
        }
        self.async_set_updated_data(data)

    # ---------------------------------------------------------------- dimmen
    def _sell_now(self, now: datetime) -> float | None:
        """Wat terugleveren nu per kWh oplevert (negatief = het kost geld)."""
        slot = next((p for p in self._last_prices if p.start <= now < p.end), None)
        if slot is None:
            return None
        netting_end = self._netting_end() if self._conf(CONF_NETTING_ACTIVE) else now
        if slot.start < netting_end:
            return slot.buy
        return slot.buy_ex_tax - float(self._conf(CONF_FEED_IN_COST_CT)) / 100.0

    async def async_set_curtail(self, enabled: bool) -> None:
        self.curtail_enabled = enabled
        self._add_log(dt_util.now(), "info", f"Zonnepanelen dimmen {'aan' if enabled else 'uit'}gezet")
        await self.async_replan("dimmen " + ("aan" if enabled else "uit"))

    async def _curtail_tick(self, now: datetime, p1: float | None, batteries: list[BatteryState]) -> None:
        if self._curtail_left_on and not self.curtail.active:
            # HEMS stopte terwijl er gedimd werd (bijvoorbeeld een herstart): eerst opruimen.
            self._curtail_left_on = False
            dpel = self._state(self._conf(CONF_CURTAIL_DPEL_SWITCH))
            if dpel is None or dpel.state != "off":
                self._add_log(now, "info", "dimmen van vóór de herstart opgeheven")
                await self._async_send_curtail(None)
        pv_state = self._state(self._conf(CONF_CURTAIL_PV_POWER))
        pv = _float_state(pv_state) if self._fresh(pv_state, STALE_P1_SECONDS * 4, now) else None
        was_active = self.curtail.active
        decision = self.curtail.step(
            now,
            enabled=self.curtail_enabled,
            sell_now=self._sell_now(now),
            p1_w=p1,
            pv_w=abs(pv) if pv is not None else None,
            batteries=batteries,
            max_w=float(self._conf(CONF_CURTAIL_MAX_W)),
            loads_waiting=self._boiler_can_take_surplus(),
            hold_raise=self._second_dimmer_down(),
        )
        if decision.active != was_active:
            self._add_log(now, "dimmen" if decision.active else "info", decision.reason)
        if decision.send:
            await self._async_send_curtail(decision.limit_w)

    def _second_dimmer_down(self) -> bool:
        """Staat de DS3 (in %) nog gedimd? Onbekend of onbereikbaar telt als niet gedimd."""
        entity = self._conf(CONF_CURTAIL_SECOND_LIMIT)
        if not entity:
            return False
        value = _float_state(self._state(entity))
        return value is not None and value < 99.0

    def _boiler_can_take_surplus(self) -> bool:
        """Staat de boiler uit terwijl hij nog niet op temperatuur is?"""
        switch = self._state(self._conf(CONF_CURTAIL_BOILER_SWITCH))
        if switch is None or switch.state != "off":
            return False
        temp = _float_state(self._state(self._conf(CONF_CURTAIL_BOILER_TEMP)))
        target = _float_state(self._state(self._conf(CONF_CURTAIL_BOILER_TARGET)))
        if temp is None or target is None:
            return False
        return temp < target

    async def _async_send_curtail(self, limit_w: float | None, wait: bool = False) -> None:
        await self.pv_actuator.async_send(limit_w, wait=wait)

    def _best_later_buy(self, now: datetime) -> float | None:
        """Hoogste prijs waarop het plan hierna nog wil ontladen (€/kWh)."""
        if self._plan is None:
            return None
        prices = [
            s.buy for s in self._plan.steps if s.start > now and s.battery_ac_kwh > _MIN_PLANNED_DISCHARGE_KWH
        ]
        return max(prices) if prices else None

    def _with_dhw_reserve(self, target: ControlTarget | None, now: datetime) -> ControlTarget | None:
        """Warm water maken uit het net halen zolang de batterij later meer opbrengt."""
        if target is None or not self._conf(CONF_DHW_RESERVE):
            return target
        dhw_w = _float_state(self._state(self._conf(CONF_DHW_POWER)))
        step = self._plan.step_at(now) if self._plan else None
        watt = dhw_exclusion_w(
            dhw_w,
            target.mode,
            step.buy if step else 0.0,
            self._best_later_buy(now),
            float(self._conf(CONF_TRADE_MARGIN_CT)) / 100.0,
        )
        if watt <= 0:
            if self._dhw_from_grid:
                self._dhw_from_grid = False
                self._add_log(now, target.mode, "warmwaterrun voorbij; weer gewoon zelfverbruik")
            return target
        if not self._dhw_from_grid:
            self._dhw_from_grid = True
            self._add_log(now, target.mode, f"warm water ({watt:.0f} W) uit het net; batterij bewaren")
        return replace(
            target,
            exclude_load_w=watt,
            reason=f"{target.reason}; warm water ({watt:.0f} W) uit het net, batterij bewaren voor later",
        )

    async def _async_control_changed(self, now: datetime, active: bool) -> None:
        """Overgang tussen meekijken en sturen: schaduw en vergelijking opnieuw beginnen."""
        self._control_was_active = active
        if active:
            self._add_log(now, "info", f"HEMS stuurt nu: {', '.join(self.controlled_prefixes)}")
        else:
            await self._async_stop_controlled(now, "schakelaar uit of geen gestuurde batterijen meer")
            self._actuators.clear()
        # De schaduw wisselt van betekenis (HEMS op papier <-> zelfverbruik op papier).
        self.shadow = ShadowBattery()
        self._shadow_result = None
        self._shadow_previous_total = None
        self._previous_total = None
        self._shadow_cost_today = self._cost_today
        await self.async_replan("sturen aan" if active else "sturen uit")

    def _learn(
        self,
        now: datetime,
        house_w: float | None,
        p1_w: float | None,
        battery_w: float,
        shadow_grid_w: float | None = None,
        hems_is_real: bool = False,
    ) -> None:
        """Huisverbruik per kwartier leren, en netkosten met en zonder batterij optellen.

        shadow_grid_w is de netmeting als de schaduw aan het stuur had gezeten: bij
        meekijken HEMS op papier, bij sturen simpel zelfverbruik op papier. hems_is_real zegt welke van
        de twee (echt of schaduw) de HEMS-kant van de vergelijking is.
        """
        dt = (now - self._last_tick).total_seconds() if self._last_tick else 0.0
        self._last_tick = now
        if dt <= 0 or dt > 60:
            dt = 0.0

        if self._cost_day != now.date():
            self._cost_day = now.date()
            self._cost_today = 0.0
            self._baseline_today = 0.0
            self._shadow_cost_today = 0.0
        if p1_w is not None and dt and self._plan:
            step = self._plan.step_at(now)
            if step:
                kwh = p1_w * dt / 3_600_000.0
                actual = kwh * (step.buy if kwh >= 0 else step.sell)
                # Zonder batterij was de netmeting P1 + wat de batterij leverde (of minus wat hij laadde).
                base_kwh = (p1_w + battery_w) * dt / 3_600_000.0
                baseline = base_kwh * (step.buy if base_kwh >= 0 else step.sell)
                self._cost_today += actual
                self._baseline_today += baseline
                self._saving_total += baseline - actual
                if shadow_grid_w is not None:
                    shadow_kwh = shadow_grid_w * dt / 3_600_000.0
                    shadow = shadow_kwh * (step.buy if shadow_kwh >= 0 else step.sell)
                    self._shadow_cost_today += shadow
                    self._shadow_saving_total += baseline - shadow
                    self._hems_saving_total += baseline - (actual if hems_is_real else shadow)

        heat_w = self._learn_heat(now, dt)
        if house_w is not None and heat_w is not None:
            # Het profiel leert het verbruik zonder verwarming; die komt uit het weermodel.
            house_w = max(0.0, house_w - heat_w)

        quarter = now.replace(minute=(now.minute // 15) * 15, second=0, microsecond=0)
        if self._quarter_start is None:
            self._quarter_start = quarter
        if quarter != self._quarter_start:
            # Alleen kwartieren met genoeg metingen meenemen in het profiel.
            if self._quarter_seconds >= 600:
                avg_w = self._quarter_energy_wh / (self._quarter_seconds / 3600.0)
                self.profile.update(self._quarter_start, avg_w)
                self._store.async_delay_save(self._storage_payload, 60)
            self._quarter_start = quarter
            self._quarter_energy_wh = 0.0
            self._quarter_seconds = 0.0
        if house_w is not None and dt:
            self._quarter_energy_wh += house_w * dt / 3600.0
            self._quarter_seconds += dt

    def _learn_heat(self, now: datetime, dt: float) -> float | None:
        """Stroom voor verwarming per uur optellen; bij een nieuwe dag de vorige leren.

        Geeft het huidige vermogen voor verwarming (W), of None als dat niet meetelt.
        """
        if not self._conf(CONF_HEAT_FORECAST):
            return None
        today = now.date()
        if self._heat_day != today:
            if self._heat_day is not None and self._heat_seconds >= 20 * 3600:
                mean = daily_means(self._temps, now.tzinfo).get(self._heat_day)
                if mean is not None:
                    self.heat_model.add_day(self._heat_day, sum(self._heat_hourly), mean, self._heat_hourly)
                    self._store.async_delay_save(self._storage_payload, 60)
            self._heat_day = today
            self._heat_hourly = [0.0] * 24
            self._heat_seconds = 0.0
        heat_w = _float_state(self._state(self._conf(CONF_HEAT_POWER)))
        if heat_w is None or heat_w < 0:
            return None
        if dt:
            self._heat_hourly[now.hour] += heat_w * dt / 3_600_000.0
            self._heat_seconds += dt
        return heat_w

    def _learn_heat_model(self, now: datetime, pv_w: float | None, dt: float) -> None:
        """Metingen voor het zelflerende warmtemodel; elk afgerond uur opnieuw doorrekenen."""
        if not self._conf(CONF_HEAT_LEARNING):
            return

        def temp(key: str) -> float | None:
            value = _float_state(self._state(self._conf(key)))
            # Tuya geeft bij een herstart eenmalig -20; onzinwaarden niet meenemen.
            return value if value is not None and -30 < value < 90 else None

        status = self._state(self._conf(CONF_LEARN_STATUS))
        mode = self._state(self._conf(CONF_LEARN_FLOOR_MODE))
        weather = self._state(self._conf(CONF_LEARN_WEATHER))
        humidity = _float_state(self._state(self._conf(CONF_LEARN_HUMIDITY)))
        if humidity is not None and not 0 <= humidity <= 100:
            humidity = None
        readings = Readings(
            t_out=temp(CONF_LEARN_OUTDOOR),
            room=temp(CONF_LEARN_ROOM),
            vrc_room=temp(CONF_LEARN_VRC_ROOM),
            kitchen=temp(CONF_LEARN_KITCHEN),
            heat_w=_float_state(self._state(self._conf(CONF_HEAT_POWER))),
            dhw_w=_float_state(self._state(self._conf(CONF_DHW_POWER))),
            yield_kw=_float_state(self._state(self._conf(CONF_LEARN_YIELD))),
            status=status.state if status else None,
            pv_w=pv_w,
            tank=temp(CONF_LEARN_TANK),
            laden=bool(mode and mode.state == "laden"),
            humidity=humidity if humidity is not None else _float_attr(weather, "humidity"),
            wind=_float_attr(weather, "wind_speed"),
            up1=temp(CONF_LEARN_UP1),
            up2=temp(CONF_LEARN_UP2),
        )
        if self.heat_learner.add(now, dt, readings):
            self._update_heat_learning()
            self._store.async_delay_save(self._storage_payload, 60)

    def _update_heat_learning(self) -> None:
        if not self._conf(CONF_HEAT_LEARNING):
            self.data.heat_learning = {}
            return
        settings = {
            "voorsprong": _float_state(self._state(self._conf(CONF_LEARN_LEAD))),
            "ontdooicorrectie_ww": _float_state(self._state(self._conf(CONF_LEARN_DHW_DEFROST))),
        }
        self.data.heat_learning = self.heat_learner.summary(settings)

    def _add_log(self, now: datetime, mode: str, reason: str, **extra: Any) -> None:
        entry = {"tijd": now.isoformat(timespec="seconds"), "modus": mode, "reden": reason}
        entry.update({k: v for k, v in extra.items() if v is not None})
        self._log.append(entry)
        _LOGGER.info(
            "HEMS Batterij (%s): %s - %s", "stuurt" if self._control_was_active else "meekijken", mode, reason
        )
        self.data.decision_log = list(self._log)


def _prices_from_store(raw: Any) -> list[PriceSlot]:
    """Bewaarde prijzen terug; iets onleesbaars betekent gewoon geen reserve."""
    slots: list[PriceSlot] = []
    for item in raw or []:
        try:
            start, end = dt_util.parse_datetime(item[0]), dt_util.parse_datetime(item[1])
            if start and end:
                slots.append(PriceSlot(start, end, float(item[2]), float(item[3])))
        except (TypeError, ValueError, IndexError):
            continue
    return slots


def _forecast_from_store(raw: Any) -> list[ForecastPoint]:
    """Bewaarde voorspelling terug; iets onleesbaars betekent gewoon geen voorspelling."""
    points: list[ForecastPoint] = []
    for item in raw or []:
        try:
            start, end = dt_util.parse_datetime(item[0]), dt_util.parse_datetime(item[1])
            if start and end:
                low = float(item[3]) if len(item) > 4 and item[3] is not None else None
                high = float(item[4]) if len(item) > 4 and item[4] is not None else None
                points.append(ForecastPoint(start, end, float(item[2]), low, high))
        except (TypeError, ValueError, IndexError):
            continue
    return points


def _temps_from_store(raw: Any) -> dict[datetime, float]:
    temps: dict[datetime, float] = {}
    for item in raw or []:
        try:
            temps[datetime.fromtimestamp(int(item[0]), tz=dt_util.UTC)] = float(item[1])
        except (TypeError, ValueError, IndexError, OverflowError):
            continue
    return temps


def _date_or_none(raw: Any) -> date | None:
    try:
        return date.fromisoformat(str(raw)) if raw else None
    except ValueError:
        return None
