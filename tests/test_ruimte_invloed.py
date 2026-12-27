"""Ruimte-invloed VRC: blokken beoordelen, drempel leren, advies en kachel herkennen."""

from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from homeassistant.components import persistent_notification
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
import pytest

from custom_components.hems_batterij import meetlogger, ruimte_invloed as ri, vaillant_actuator
from custom_components.hems_batterij.ruimte_invloed_ha import RoomInfluence

TZ = dt_util.get_time_zone("Europe/Amsterdam")
COLS = [
    "tijd",
    "ruimte_invloed",
    "vrc_setpoint_c",
    "vrc_kamer_c",
    "keuken_c",
    "buiten_gem_c",
    "wind_kmh",
    "pv_aiko_w",
    "pv_jinko_w",
    "kachel_c",
]


def _night(start: datetime, setting: str, t_out: float, vrc, kitchen=None, stove=None, wind=5.0):
    """40 kwartieren van 22:00 tot 08:00; vrc/kitchen/stove mogen een functie van i zijn."""
    rows = []
    for i in range(40):
        t = start + timedelta(minutes=15 * i)
        v = vrc(i) if callable(vrc) else vrc
        k = kitchen(i) if callable(kitchen) else (kitchen if kitchen is not None else v)
        s = stove(i) if callable(stove) else stove
        rows.append(
            [
                t.isoformat(),
                setting,
                "20",
                str(v),
                str(k),
                str(t_out),
                str(wind),
                "0",
                "0",
                "" if s is None else str(s),
            ]
        )
    return rows


def _blocks(rows, now=None):
    quarters = ri.quarters_from_rows(COLS, rows)
    return ri.make_blocks(quarters, now or datetime(2027, 1, 1, tzinfo=TZ))


def test_expanded_cold_night_means_active_better():
    rows = _night(datetime(2026, 11, 20, 22, tzinfo=TZ), "expanded", 5.3, lambda i: 20.1 if i < 12 else 19.6)
    [b] = _blocks(rows)
    assert b.part == "nacht" and b.setting == "expanded"
    assert b.label == "actief_beter" and b.cold_q == 28


def test_active_overshoot_from_stove_does_not_count():
    start = datetime(2026, 11, 21, 22, tzinfo=TZ)
    # kachel brandt de eerste 3 uur; kamer en keuken lopen op tot 21,5
    rows = _night(
        start,
        "active",
        9.0,
        lambda i: 21.5 if i < 24 else 20.2,
        lambda i: 21.0 if i < 24 else 20.1,
        stove=lambda i: 45 if i < 12 else 24,
    )
    [b] = _blocks(rows)
    assert b.warm_q == 0 and b.label == "actief_ok"


def test_active_overshoot_without_stove_means_expanded_better():
    rows = _night(datetime(2026, 11, 22, 22, tzinfo=TZ), "active", 11.0, 20.9, 20.6, stove=22)
    [b] = _blocks(rows)
    assert b.label == "uitgebreid_beter" and b.warm_q == 40


def test_unfinished_block_is_skipped():
    start = datetime(2026, 11, 20, 22, tzinfo=TZ)
    rows = _night(start, "expanded", 5.0, 19.5)
    assert _blocks(rows, now=start + timedelta(hours=5)) == []


def test_stove_detection_with_and_without_sensor():
    t = datetime(2026, 11, 20, 18, tzinfo=TZ)
    qs = [
        ri.Quarter(t + timedelta(minutes=15 * i), "active", 20, 20, 20, 5, 0, 0, 22 + (10 if i >= 4 else 0))
        for i in range(6)
    ]
    assert ri.stove_flags(qs) == [False] * 4 + [True] * 2
    q = ri.Quarter(t, "active", 20, 21.5, 20.0, 5, 0, 0, None)
    assert ri.stove_flags([q]) == [True]
    sunny = ri.Quarter(t, "active", 20, 21.5, 20.0, 5, 0, 2000, None)
    assert ri.stove_flags([sunny]) == [False]


def test_prior_until_enough_blocks():
    fitted = ri.fit([])
    assert not fitted.reliable and fitted.threshold == ri.PRIOR_THRESHOLD
    assert ri.advise("expanded", fitted, 5.0, 5.0)[0] == "active"
    assert ri.advise("active", fitted, 8.3, 5.0)[0] == "active"  # binnen hysterese
    assert ri.advise("active", fitted, 9.0, 5.0)[0] == "expanded"


def test_fit_learns_threshold_from_blocks():
    rows = []
    day = datetime(2026, 11, 1, 22, tzinfo=TZ)
    # koude nachten op Uitgebreid te koud, zachte nachten op Uitgebreid prima, warme op Actief te warm
    for n, t_out in enumerate((2, 3, 4, 5)):
        rows += _night(day + timedelta(days=n), "expanded", t_out, 19.5)
    for n, t_out in enumerate((7.5, 8, 9, 10)):
        rows += _night(day + timedelta(days=4 + n), "expanded", t_out, 20.1)
    for n, t_out in enumerate((11, 12)):
        rows += _night(day + timedelta(days=8 + n), "active", t_out, 20.8, 20.6, stove=22)
    fitted = ri.fit(_blocks(rows))
    assert fitted.reliable
    assert 5 < fitted.threshold <= 7.5
    assert fitted.errors == 0
    summary = ri.summary(_blocks(rows), fitted, "expanded", "active", 4.0, {"buiten_c": 4.0, "wind_kmh": 5})
    assert summary["advies"] == "actief" and summary["betrouwbaar"] is True
    assert len(summary["recente_blokken"]) == 10


def test_wind_explained_by_windchill():
    rows = []
    day = datetime(2026, 11, 1, 22, tzinfo=TZ)
    # zelfde buitentemperatuur; alleen stormachtige nachten zijn op Uitgebreid te koud
    for n in range(3):
        rows += _night(day + timedelta(days=n), "expanded", 9.0, 19.5, wind=45)
    for n in range(4):
        rows += _night(day + timedelta(days=3 + n), "expanded", 9.0, 20.1, wind=5)
    fitted = ri.fit(_blocks(rows))
    # windchill verklaart de wind al: geen extra windfactor nodig, geen fouten
    assert fitted.reliable and fitted.errors == 0


async def test_manager_learns_from_logger_and_notifies(hass: HomeAssistant, tmp_path: Path) -> None:
    hass.config.config_dir = str(tmp_path)
    folder = meetlogger.folder(hass)
    now = dt_util.now()
    start = (now - timedelta(days=2)).replace(hour=22, minute=0, second=0, microsecond=0)
    rows = _night(start, "expanded", 4.0, 19.5)
    header = list(meetlogger.HEADER)
    for r in rows:
        rec = dict(zip(COLS, r, strict=True))
        meetlogger.append_row(folder, datetime.fromisoformat(rec["tijd"]), [rec.get(c, "") for c in header])
    hass.states.async_set("sensor.heating_ebusd_basv2_hc1roomtempmodulation", "expanded")

    class Coord:
        _temps = {
            dt_util.as_utc(now).replace(minute=0, second=0, microsecond=0) + timedelta(hours=h): 3.0
            for h in range(1, 13)
        }
        _wind = {}

    manager = RoomInfluence(hass, Coord())
    with patch.object(vaillant_actuator, "async_set_room_influence") as setter:
        await manager.async_update(now)
    setter.assert_not_called()  # automatisch staat uit
    assert manager.data["advies"] == "actief"
    assert manager.data["recente_blokken"][-1]["oordeel"] == "actief_beter"
    assert manager._notified == "active"


async def test_auto_switch_only_when_reliable(hass: HomeAssistant) -> None:
    manager = RoomInfluence(hass, None)
    manager.auto_enabled = True
    now = dt_util.now()
    with (
        patch.object(vaillant_actuator, "async_set_room_influence", return_value=True) as setter,
        patch.object(vaillant_actuator, "async_request_read", return_value=True),
    ):
        await manager._async_act(now, "expanded", "active", reliable=False, stove_now=False)
        setter.assert_not_called()
        await manager._async_act(now, "expanded", "active", reliable=True, stove_now=False)
        setter.assert_called_once_with(hass, "active")
        await manager._async_act(
            now + timedelta(hours=1), "active", "expanded", reliable=True, stove_now=False
        )
        assert setter.call_count == 1  # niet binnen 12 uur naar Uitgebreid


async def test_stove_switches_to_active_and_holds(hass: HomeAssistant) -> None:
    """Kachel aan: meteen Actief, ook zonder betrouwbaar advies; niet terug tijdens stoken."""
    manager = RoomInfluence(hass, None)
    manager.auto_enabled = True
    now = dt_util.now()
    with (
        patch.object(vaillant_actuator, "async_set_room_influence", return_value=True) as setter,
        patch.object(vaillant_actuator, "async_request_read", return_value=True),
    ):
        await manager._async_act(now, "expanded", "expanded", reliable=False, stove_now=True)
        setter.assert_called_once_with(hass, "active")
        # kachel brandt nog: advies Uitgebreid wordt niet uitgevoerd
        later = now + timedelta(hours=13)
        await manager._async_act(later, "active", "expanded", reliable=True, stove_now=True)
        assert setter.call_count == 1


async def test_stove_rule_needs_auto_switch(hass: HomeAssistant) -> None:
    manager = RoomInfluence(hass, None)
    now = dt_util.now()
    with patch.object(vaillant_actuator, "async_set_room_influence") as setter:
        await manager._async_act(now, "expanded", "expanded", reliable=True, stove_now=True)
    setter.assert_not_called()


def test_live_stove_detection() -> None:
    manager = RoomInfluence(None, None)
    t0 = dt_util.utcnow()
    assert manager.stove_burning(t0, 18.0) is False
    assert manager.stove_burning(t0 + timedelta(minutes=30), 22.0) is False
    assert manager.stove_burning(t0 + timedelta(hours=1), 24.5) is True  # 6,5 boven minimum
    assert manager.stove_burning(t0 + timedelta(hours=8), 33.0) is True  # boven 32
    manager._stove_seen = t0
    assert manager.stove_recent(t0 + timedelta(hours=2, minutes=59)) is True
    assert manager.stove_recent(t0 + timedelta(hours=3, minutes=1)) is False


async def test_set_rejects_other_values(hass: HomeAssistant) -> None:
    with pytest.raises(ValueError):
        await vaillant_actuator.async_set_room_influence(hass, "inactive")
    assert await vaillant_actuator.async_request_read(hass) is False  # geen mqtt in de test


def test_windchill_floor_forces_active() -> None:
    low = ri.Fit(-2.5, 0.0, 0.0, True, 4, 30, 9, 0.0)
    # 10 °C zonder wind: geleerde drempel -2,5 -> Uitgebreid
    assert ri.advise("expanded", low, 10.0, 3.0)[0] == "expanded"
    # 10 °C met 30 km/h: windchill ~6,6 -> Actief
    assert round(ri.windchill(10.0, 30.0), 1) == 6.6
    assert ri.advise("expanded", low, 10.0, 30.0)[0] == "active"
    # hysterese: net boven de grens blijft Actief
    assert ri.advise("active", low, 8.3, 3.0)[0] == "active"
    assert ri.advise("active", low, 9.0, 3.0)[0] == "expanded"


def test_floor_lifts_only_with_cold_evidence() -> None:
    learned = ri.Fit(-2.5, 0.0, 0.0, True, 4, 30, 9, 0.0, floor=False)
    assert ri.advise("expanded", learned, 5.0, 3.0)[0] == "expanded"
    assert ri.advise("expanded", learned, -4.0, 3.0)[0] == "active"


def test_floor_stays_when_cold_evidence_is_only_from_active() -> None:
    rows = []
    day = datetime(2026, 12, 1, 22, tzinfo=TZ)
    # winderige nachten op Actief, te warm -> uitgebreid_beter, maar nooit op Uitgebreid getest
    for n in range(5):
        rows += _night(day + timedelta(days=n), "active", 8.0, 21.6, 21.4, stove=20, wind=30)
    for n in range(2):
        rows += _night(day + timedelta(days=5 + n), "expanded", 9.0, 19.4, wind=30)
    fitted = ri.fit(_blocks(rows))
    assert fitted.reliable and fitted.floor


def test_floor_stays_with_mixed_cold_evidence() -> None:
    rows = []
    day = datetime(2026, 12, 1, 22, tzinfo=TZ)
    for n in range(4):  # Uitgebreid ok bij windchill < 8
        rows += _night(day + timedelta(days=n), "expanded", 7.0, 20.1, wind=20)
    for n in range(2):  # maar ook twee keer te koud
        rows += _night(day + timedelta(days=4 + n), "expanded", 7.0, 19.4, wind=20)
    for n in range(4):
        rows += _night(day + timedelta(days=6 + n), "expanded", 12.0, 20.1, wind=3)
    fitted = ri.fit(_blocks(rows))
    assert fitted.reliable and fitted.floor
    more = rows
    for n in range(6):
        more += _night(day + timedelta(days=10 + n), "expanded", 7.0, 20.1, wind=20)
    assert not ri.fit(_blocks(more)).floor


def _q(t, wind, local=None):
    return ri.Quarter(t, "expanded", 20, 20, 20, 10, wind, 0, None, local)


def test_local_wind_factor_starts_at_prior_and_learns() -> None:
    t = datetime(2026, 12, 26, tzinfo=TZ)
    factor, n = ri.local_wind_factor([_q(t, 30.0)])
    assert (factor, n) == (ri.LOCAL_WIND_PRIOR, 0)
    # een week lang bij het huis de helft van het weerbericht
    week = [_q(t + timedelta(minutes=15 * i), 30.0, 15.0) for i in range(7 * 96)]
    factor, n = ri.local_wind_factor(week)
    assert n == 7 * 96 and 0.45 < factor < 0.5
    # windstille kwartieren (< 8 km/h verwachting) tellen niet mee
    assert ri.local_wind_factor([_q(t, 5.0, 5.0)])[1] == 0


def test_localize_wind_prefers_ws90() -> None:
    t = datetime(2026, 12, 26, tzinfo=TZ)
    out = ri.localize_wind([_q(t, 40.0), _q(t, 40.0, 12.0), _q(t, None)], 0.36)
    assert [q.wind for q in out] == [pytest.approx(14.4), 12.0, None]


def test_ws90_only_counts_when_fresh() -> None:
    cols = [*COLS, "wind_ws90_kmh", "ws90_vers"]
    t = datetime(2026, 12, 26, tzinfo=TZ).isoformat()
    base = [t, "expanded", "20", "20", "20", "10", "30", "0", "0", ""]
    fresh, stale = ri.quarters_from_rows(cols, [base + ["11", "on"], base + ["11", "off"]])
    assert fresh.wind_local == 11.0 and stale.wind_local is None


def test_corrected_wind_lifts_floor_on_sheltered_spot() -> None:
    """26-12: 10,8 °C met 38 km/h in het weerbericht gaf 7,2 °C windchill = Actief.

    Met de wind bij het huis (0,36 x 38 = 13,7 km/h) blijft het boven de ondergrens.
    """
    fitted = ri.fit([])
    assert ri.advise("expanded", fitted, 10.8, 38.0)[0] == ri.ACTIVE
    assert ri.advise("expanded", fitted, 10.8, 38.0 * ri.LOCAL_WIND_PRIOR)[0] == ri.EXPANDED


async def test_forecast_uses_metno_with_local_factor(hass: HomeAssistant) -> None:
    now = dt_util.utcnow()
    hourly = [
        {"datetime": (now + timedelta(hours=h)).isoformat(), "temperature": 10.0, "wind_speed": 40.0}
        for h in range(1, 13)
    ]

    async def get_forecasts(call):
        return {"weather.forecast_thuis": {"forecast": hourly}}

    from homeassistant.core import SupportsResponse

    hass.services.async_register(
        "weather", "get_forecasts", get_forecasts, supports_response=SupportsResponse.ONLY
    )
    manager = RoomInfluence(hass, None)
    fc = await manager._forecast(now, 0.36)
    assert fc == {
        "buiten_c": 10.0,
        "wind_kmh": 14.4,
        "wind_weerbericht_kmh": 40.0,
        "koudste_3u_buiten_c": 10.0,
        "koudste_3u_wind_kmh": 14.4,
        "bron": "met.no",
    }


def test_worst_window_takes_coldest_three_hours() -> None:
    # 9 uur zacht en rustig, daarna 3 uur harde wind: die tellen, niet het gemiddelde
    hours = [(10.5, 5.0)] * 9 + [(10.0, 30.0)] * 3
    assert ri.worst_window(hours, 0.0, 0.0) == (10.0, 30.0)
    assert ri.worst_window([(8.0, 10.0)], 0.0, 0.0) == (8.0, 10.0)


def test_room_guard_overrules_weather() -> None:
    fitted = ri.fit([])
    # zacht weer zegt Uitgebreid, maar de kamer zit 0,5 onder het setpoint
    assert ri.advise("expanded", fitted, 12.0, 3.0, room=20.6, setpoint=21.0)[0] == ri.EXPANDED
    assert ri.advise("expanded", fitted, 12.0, 3.0, room=20.5, setpoint=21.0)[0] == ri.ACTIVE
    # vanuit Actief niet naar Uitgebreid als de kamer al onder het setpoint zit
    assert ri.advise("active", fitted, 12.0, 3.0, room=20.7, setpoint=21.0)[0] == ri.ACTIVE
    assert ri.advise("active", fitted, 12.0, 3.0, room=20.9, setpoint=21.0)[0] == ri.EXPANDED
    assert ri.advise("active", fitted, 12.0, 3.0)[0] == ri.EXPANDED  # zonder kamerdata als vroeger


async def test_back_to_active_after_three_hours(hass: HomeAssistant) -> None:
    manager = RoomInfluence(hass, None)
    manager.auto_enabled = True
    now = dt_util.now()
    with (
        patch.object(vaillant_actuator, "async_set_room_influence", return_value=True) as setter,
        patch.object(vaillant_actuator, "async_request_read", return_value=True),
    ):
        await manager._async_act(now, "active", "expanded", reliable=True, stove_now=False)
        await manager._async_act(now + timedelta(hours=2), "expanded", "active", True, False)
        assert setter.call_count == 1  # binnen 3 uur nog niet
        await manager._async_act(now + timedelta(hours=3), "expanded", "active", True, False)
        assert setter.call_count == 2
        setter.assert_called_with(hass, "active")


async def test_guard_switches_within_lock(hass: HomeAssistant) -> None:
    """Situatie 25-12: 14:10 naar Uitgebreid, rond 23:00 kamer 20,5 bij setpoint 21."""
    manager = RoomInfluence(hass, None)
    manager.auto_enabled = True
    t0 = dt_util.utcnow()
    manager._last_switch = t0
    hass.states.async_set("sensor.heating_ebusd_basv2_hc1roomtempmodulation", "expanded")
    hass.states.async_set("climate.my_home_zone_wonen_circuit_0_climate", "heat", {"temperature": 21})
    with (
        patch.object(vaillant_actuator, "async_set_room_influence", return_value=True) as setter,
        patch.object(vaillant_actuator, "async_request_read", return_value=True),
    ):
        hass.states.async_set("sensor.my_home_zone_wonen_circuit_0_current_temperature", "20.6")
        await manager._async_guard(t0 + timedelta(hours=8))
        setter.assert_not_called()
        hass.states.async_set("sensor.my_home_zone_wonen_circuit_0_current_temperature", "20.5")
        await manager._async_guard(t0 + timedelta(hours=9))
        setter.assert_called_once_with(hass, "active")
        await manager._async_guard(t0 + timedelta(hours=9, minutes=15))
        assert setter.call_count == 1  # niet elk kwartier opnieuw
    assert manager.data["laatst_gezet_reden"] == "kamerbewaking"


async def test_guard_needs_auto_switch(hass: HomeAssistant) -> None:
    manager = RoomInfluence(hass, None)
    hass.states.async_set("sensor.heating_ebusd_basv2_hc1roomtempmodulation", "expanded")
    hass.states.async_set("climate.my_home_zone_wonen_circuit_0_climate", "heat", {"temperature": 21})
    hass.states.async_set("sensor.my_home_zone_wonen_circuit_0_current_temperature", "20.0")
    with patch.object(vaillant_actuator, "async_set_room_influence") as setter:
        await manager._async_guard(dt_util.utcnow())
    setter.assert_not_called()


def _room_q(
    t: datetime, vrc: float, setting: str = "expanded", stove: float = 20.0, pv: float = 0.0
) -> ri.Quarter:
    return ri.Quarter(t, setting, 21.0, vrc, vrc, 10.0, 10.0, pv, stove)


def test_anomalies_cold_and_warm_without_stove() -> None:
    now = datetime(2026, 12, 26, 8, 0)
    start = now - timedelta(hours=12)
    qs = [_room_q(start + timedelta(minutes=15 * i), 21.0 - 0.02 * i) for i in range(48)]
    found = ri.anomalies(qs, now)
    assert [a["soort"] for a in found] == ["te_koud"]
    assert found[0]["stand"] == "uitgebreid" and found[0]["kamer_c"] < 20.5
    # te warm door de kachel telt niet
    warm = [_room_q(start + timedelta(minutes=15 * i), 22.5, "active", stove=40.0) for i in range(48)]
    assert ri.anomalies(warm, now) == []
    warm = [_room_q(start + timedelta(minutes=15 * i), 22.5, "active") for i in range(48)]
    assert [a["soort"] for a in ri.anomalies(warm, now)] == ["te_warm"]


def test_room_now_falls_back_to_ebusd(hass: HomeAssistant) -> None:
    manager = RoomInfluence(hass, None)
    hass.states.async_set("sensor.my_home_zone_wonen_circuit_0_current_temperature", "unavailable")
    hass.states.async_set("climate.my_home_zone_wonen_circuit_0_climate", "unavailable")
    hass.states.async_set("sensor.heating_ebusd_basv2_z1roomtemp", "20.4375")
    hass.states.async_set("sensor.heating_ebusd_basv2_z1tempdesired", "21")
    assert manager.room_now() == (20.4, 21.0)
    hass.states.async_set("sensor.my_home_zone_wonen_circuit_0_current_temperature", "20.6")
    hass.states.async_set("climate.my_home_zone_wonen_circuit_0_climate", "heat", {"temperature": 20.5})
    assert manager.room_now() == (20.6, 20.5)


async def test_fault_notification_once_and_dismissed(hass: HomeAssistant) -> None:
    manager = RoomInfluence(hass, None)
    fault = [{"soort": "gaat_niet_aan", "sinds": "2026-12-27T06:00", "uren": 1.5, "tekst": "x"}]
    with (
        patch.object(persistent_notification, "async_create") as create,
        patch.object(persistent_notification, "async_dismiss") as dismiss,
    ):
        manager._notify_faults(fault)
        manager._notify_faults(fault)
        assert create.call_count == 1
        manager._notify_faults([])
        dismiss.assert_called_once()
