"""Storingsbewaking warmtepomp: alleen bij echte storingen een melding."""

from datetime import datetime, timedelta

from custom_components.hems_batterij import wp_bewaking as wb

T0 = datetime(2026, 12, 27, 6, 0)


def _run(n: int, **kw) -> list[wb.Sample]:
    return [wb.Sample(T0 + timedelta(minutes=15 * i), **kw) for i in range(n)]


def _now(samples: list[wb.Sample]) -> datetime:
    return samples[-1].t + timedelta(minutes=5)


def test_normal_operation_gives_nothing() -> None:
    # warmtevraag met lichte pendel (175-450 W), en bewust stil zonder warmtevraag (5-9 W)
    s = _run(8, demand_c=25.0, wp_w=180.0) + [
        wb.Sample(T0 + timedelta(hours=2, minutes=15 * i), 0.0, 5.0) for i in range(20)
    ]
    assert wb.faults(s, _now(s)) == []


def test_not_starting_with_demand() -> None:
    s = _run(5, demand_c=25.0, wp_w=8.0)
    assert wb.faults(s, _now(s)) == []  # 75 minuten: nog niet
    s = _run(6, demand_c=25.0, wp_w=8.0)
    found = wb.faults(s, _now(s))
    assert [f["soort"] for f in found] == ["gaat_niet_aan"] and found[0]["uren"] == 1.5


def test_missing_data_and_stale_log() -> None:
    s = _run(4, demand_c=25.0, wp_w=None)
    assert [f["soort"] for f in wb.faults(s, _now(s))] == ["geen_gegevens"]
    # meetlogger zelf stil (HA uit): geen uitspraak
    assert wb.faults(s, s[-1].t + timedelta(hours=2)) == []


def test_high_power_and_heating_a_warm_room() -> None:
    s = _run(1, demand_c=25.0, wp_w=2980.0) + _run(1, demand_c=25.0, wp_w=3500.0)
    assert wb.faults(s, _now(s)) == []  # één kwartier boven 3,3 kW: nog niet
    s = _run(2, demand_c=25.0, wp_w=3500.0)
    assert [f["soort"] for f in wb.faults(s, _now(s))] == ["hoog_vermogen"]
    warm = _run(12, demand_c=27.0, wp_w=600.0, room=22.6, setpoint=21.0)
    assert [f["soort"] for f in wb.faults(warm, _now(warm))] == ["verwarmt_warme_kamer"]
    stove = _run(12, demand_c=27.0, wp_w=600.0, room=23.5, setpoint=21.0, excused=True)
    assert wb.faults(stove, _now(stove)) == []
