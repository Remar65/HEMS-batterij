"""Zonnepanelen dimmen als terugleveren geld kost (curtail.py) en wat de planner ermee doet."""

from datetime import datetime, timedelta

from custom_components.hems_batterij.controller import BatteryState
from custom_components.hems_batterij.curtail import CurtailController, batteries_full
from custom_components.hems_batterij.planner import BatteryModel, PlanSlot, Priorities, make_plan

T0 = datetime(2027, 5, 1, 12, 0)


def _bat(soc: float, power: float = 0.0, name: str = "m1") -> BatteryState:
    return BatteryState(
        name=name,
        soc_pct=soc,
        capacity_kwh=5.12,
        ac_power_w=power,
        max_charge_w=2500.0,
        max_discharge_w=2500.0,
        soc_min_pct=12.0,
        soc_max_pct=100.0,
    )


def _run(ctl, t, *, sell=-0.03, p1=-800.0, pv=1500.0, bats=None, enabled=True, boiler=False, hold=False):
    return ctl.step(
        t,
        enabled=enabled,
        sell_now=sell,
        p1_w=p1,
        pv_w=pv,
        batteries=bats or [_bat(100), _bat(99.5)],
        max_w=2400,
        loads_waiting=boiler,
        hold_raise=hold,
    )


def test_raises_enphase_only_after_ds3_is_back_up():
    ctl = CurtailController()
    _run(ctl, T0)
    d = _run(ctl, T0 + timedelta(seconds=60))
    assert d.active and d.limit_w == 750
    # Huis gaat meer verbruiken: 200 W afname. DS3 staat nog gedimd: Enphase blijft staan.
    t = T0 + timedelta(seconds=120)
    d = _run(ctl, t, p1=200.0, pv=750.0, hold=True)
    assert d.limit_w == 750 and not d.send and "DS3" in ctl.reason
    # DS3 weer open: Enphase mag omhoog.
    d = _run(ctl, t + timedelta(seconds=30), p1=200.0, pv=750.0)
    assert d.send and d.limit_w > 750


def test_hold_gives_way_when_the_house_imports_too_much_or_too_long():
    ctl = CurtailController()
    _run(ctl, T0)
    _run(ctl, T0 + timedelta(seconds=60))
    t = T0 + timedelta(seconds=120)
    assert _run(ctl, t, p1=500.0, pv=750.0, hold=True).send  # 500 W afname: niet wachten
    ctl2 = CurtailController()
    _run(ctl2, T0)
    _run(ctl2, T0 + timedelta(seconds=60))
    assert not _run(ctl2, t, p1=200.0, pv=750.0, hold=True).send
    assert _run(ctl2, t + timedelta(seconds=900), p1=200.0, pv=750.0, hold=True).send  # na 15 min toch


def test_gives_the_boiler_a_chance_before_dimming():
    ctl = CurtailController()
    for i in range(0, 480, 5):
        d = _run(ctl, T0 + timedelta(seconds=i), boiler=True)
        assert not d.active and not d.send
    assert "boiler" in ctl.reason
    # Boiler nam het na 8 minuten nog niet op (zijn eigen voorwaarden): dan toch dimmen.
    assert _run(ctl, T0 + timedelta(seconds=480), boiler=True).active


def test_batteries_full_means_full_or_charging_at_max():
    c = CurtailController().settings
    assert batteries_full([_bat(100), _bat(99.5)], c)
    assert not batteries_full([_bat(100), _bat(80, power=-500)], c)
    assert batteries_full([_bat(100), _bat(80, power=-2400)], c)
    broken = _bat(50)
    broken.available = False
    assert batteries_full([_bat(100), broken], c)


def test_never_dims_when_switched_off_or_price_not_negative():
    ctl = CurtailController()
    for i in range(30):
        assert not _run(ctl, T0 + timedelta(seconds=5 * i), enabled=False).active
        assert not _run(ctl, T0 + timedelta(seconds=5 * i), sell=0.0).active


def test_waits_for_full_batteries_before_dimming():
    ctl = CurtailController()
    bats = [_bat(100), _bat(70, power=-600)]
    for i in range(30):
        d = _run(ctl, T0 + timedelta(seconds=5 * i), bats=bats)
        assert not d.active and not d.send
    assert "kunnen nog laden" in ctl.reason


def test_starts_after_a_minute_and_leaves_a_little_export():
    ctl = CurtailController()
    assert not _run(ctl, T0).send
    assert not _run(ctl, T0 + timedelta(seconds=30)).send
    d = _run(ctl, T0 + timedelta(seconds=60))
    assert d.active and d.send
    # 1500 W opwek, 800 W teruglevering: limiet zo dat er 50 W teruglevering overblijft.
    assert d.limit_w == 750


def test_follows_house_load_and_removes_offsets():
    ctl = CurtailController()
    _run(ctl, T0)
    _run(ctl, T0 + timedelta(seconds=60))  # limiet 750
    # Waterkoker aan: nu 1200 W afname. De limiet gaat omhoog zodat het huis gedekt blijft.
    d = _run(ctl, T0 + timedelta(seconds=95), p1=1200.0, pv=740.0)
    assert d.send and d.limit_w == 740 + 300  # hooguit 300 W boven de huidige opwek per stap
    # Te klein verschil of te snel na de vorige opdracht: niets sturen.
    assert not _run(ctl, T0 + timedelta(seconds=100), p1=-70.0, pv=1040.0).send
    # Envoy meet anders dan de HomeWizard-meter: blijvend 40 W afname wordt weggeregeld.
    d = _run(ctl, T0 + timedelta(seconds=130), p1=40.0, pv=990.0)
    assert d.limit_w == 1040 + 90 or not d.send


def test_stops_when_price_turns_positive_or_switch_goes_off():
    ctl = CurtailController()
    _run(ctl, T0)
    _run(ctl, T0 + timedelta(seconds=60))
    d = _run(ctl, T0 + timedelta(seconds=65), sell=0.01)
    assert not d.active and d.send and d.limit_w is None
    ctl = CurtailController()
    _run(ctl, T0)
    _run(ctl, T0 + timedelta(seconds=60))
    d = _run(ctl, T0 + timedelta(seconds=65), enabled=False)
    assert d.send and d.limit_w is None
    # Zonder actuele meting ook loslaten.
    ctl = CurtailController()
    _run(ctl, T0)
    _run(ctl, T0 + timedelta(seconds=60))
    d = ctl.step(
        T0 + timedelta(seconds=65),
        enabled=True,
        sell_now=-0.03,
        p1_w=None,
        pv_w=1000.0,
        batteries=[],
        max_w=2400,
    )
    assert d.send and d.limit_w is None


def test_releases_when_the_limit_no_longer_bites():
    ctl = CurtailController()
    _run(ctl, T0)
    _run(ctl, T0 + timedelta(seconds=60))
    # Wolk of veel verbruik: alles wordt gebruikt, de limiet begrenst niets meer.
    t = T0 + timedelta(seconds=60)
    for _ in range(80):
        t += timedelta(seconds=5)
        d = _run(ctl, t, p1=600.0, pv=400.0)
        if not d.active:
            break
    assert not d.active and d.send and "niet meer nodig" in d.reason
    assert (t - (T0 + timedelta(seconds=60))).total_seconds() >= 300


def _may_day(curtail_kwh: float) -> list[PlanSlot]:
    slots = []
    start = datetime(2027, 5, 1, 0, 0)
    for q in range(96):
        s = start + timedelta(minutes=15 * q)
        pv = 1.2 if 10 <= s.hour < 16 else (0.4 if 8 <= s.hour < 18 else 0.0)
        sell = -0.05 if 11 <= s.hour < 15 else 0.08
        buy = 0.13 + sell * 1.21 if sell < 0 else 0.25
        slots.append(PlanSlot(s, s + timedelta(minutes=15), buy, sell, pv, 0.1, curtail_kwh=curtail_kwh))
    return slots


def _night_sold_kwh(curtail_kwh: float) -> float:
    bat = BatteryModel(10.24, 1.0, 10.24, 5.0, 5.0, 0.806, 0.047)
    plan = make_plan(_may_day(curtail_kwh), bat, 10.24, datetime(2027, 5, 1), 0.05, Priorities(0.03, 0.03))
    return sum(max(0.0, -st.grid_kwh) for st in plan.steps if st.start.hour < 8)


def test_planner_makes_room_before_negative_prices():
    # Zonder dimmen: batterij 's nachts leegverkopen om de negatieve uren op te vangen.
    assert _night_sold_kwh(0.0) > 5.0


def test_planner_does_not_sell_cheap_for_room_when_it_can_dim():
    # Met dimmen kost het overschot in de negatieve uren niets meer. Wat er 's nachts nog
    # verkocht wordt, loont ook zonder negatieve prijzen (de zon vult de batterij toch weer).
    assert _night_sold_kwh(0.6) < _night_sold_kwh(0.0) - 1.0
    assert abs(_night_sold_kwh(0.6) - _night_sold_kwh(5.0)) < 0.1


# ------------------------------------------------------------------ in Home Assistant
async def test_switch_dims_enphase_only_when_switched_on(hass) -> None:
    from homeassistant.helpers import entity_registry as er
    from homeassistant.util import dt as dt_util
    from pytest_homeassistant_custom_component.common import MockConfigEntry, async_mock_service

    from custom_components.hems_batterij.const import DOMAIN
    from custom_components.hems_batterij.curtail import CurtailSettings
    from custom_components.hems_batterij.prices import PriceSlot

    from .test_init import _set_states

    _set_states(hass)
    hass.states.async_set("sensor.p1_meter_power", "-800")
    hass.states.async_set("sensor.enphase_kwh_meter_productievermogen", "1500")
    for prefix in ("marstek_m1", "marstek_m2"):
        hass.states.async_set(f"sensor.{prefix}_battery_state_of_charge", "100")
    enable = async_mock_service(hass, "enphase_envoy", "enable_dpel")
    disable = async_mock_service(hass, "enphase_envoy", "disable_dpel")

    entry = MockConfigEntry(domain=DOMAIN, data={"batteries": "marstek_m1, marstek_m2"})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coordinator = entry.runtime_data
    coordinator.curtail.settings = CurtailSettings(start_after_s=0.0)
    now = dt_util.now()
    slot = PriceSlot(now - timedelta(minutes=5), now + timedelta(minutes=10), 0.10, -0.03)
    coordinator._last_prices = [slot]

    switch_id = er.async_get(hass).async_get_entity_id("switch", DOMAIN, f"{entry.entry_id}_pv_dimmen")
    assert hass.states.get(switch_id).state == "off"
    await coordinator._async_fast_tick(None)
    await hass.async_block_till_done()
    assert enable == [] and disable == []

    await hass.services.async_call("switch", "turn_on", {"entity_id": switch_id}, blocking=True)
    coordinator._last_prices = [slot]  # aanzetten plant opnieuw en leest de prijzen opnieuw in
    await coordinator._async_fast_tick(None)
    await hass.async_block_till_done()
    assert [c.data for c in enable] == [{"watt": 750, "export_limit": False}]
    assert hass.states.get(switch_id).attributes["actief"] is True

    await hass.services.async_call("switch", "turn_off", {"entity_id": switch_id}, blocking=True)
    await coordinator._async_fast_tick(None)
    await hass.async_block_till_done()
    assert len(disable) == 1
    assert await hass.config_entries.async_unload(entry.entry_id)
