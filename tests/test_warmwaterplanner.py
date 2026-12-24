"""Warmwaterplanner: warm water op eigen zon of in de goedkoopste uren."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from custom_components.hems_batterij.warmwaterplanner import (
    DhwHour,
    DhwParams,
    block_cost,
    plan_days,
    summary,
)

T0 = datetime(2027, 4, 14, 0, 0, tzinfo=UTC)
NIGHT = 0.20  # inkoop 's nachts
DAY = 0.25
SELL_SUN = 0.02  # kale prijs op een zonnige middag


def _day(
    pv: list[float], sell_mid: float = SELL_SUN, load: float = 0.3, t_out: float = 12.0
) -> list[DhwHour]:
    out = []
    for i in range(24):
        buy = NIGHT if i < 6 else DAY
        sell = sell_mid if 10 <= i < 16 else buy - 0.12
        out.append(
            DhwHour(
                start=T0 + timedelta(hours=i), buy=buy, sell=sell, pv_kwh=pv[i], load_kwh=load, t_out=t_out
            )
        )
    return out


SUNNY = [0] * 8 + [1, 2, 3, 4, 4.5, 4.5, 4, 3, 2, 1] + [0] * 6
GREY = [0] * 8 + [0.1, 0.2, 0.3, 0.3, 0.3, 0.3, 0.2, 0.1, 0.1, 0] + [0] * 6
HAZY = [0] * 8 + [0.2, 0.3, 0.4, 0.5, 0.5, 0.4, 0.3, 0.2, 0.1, 0] + [0] * 6


def test_sunny_day_loads_on_own_solar_with_buffer():
    plans = plan_days(_day(SUNNY), DhwParams())
    assert len(plans) == 1
    p = plans[0]
    assert 10 <= p.best.start.hour <= 14
    assert p.best.solar_share >= 0.99
    assert p.target == 55.0
    assert p.best_grid is not None and p.best_grid.start.hour < 6
    assert p.best.cost_eur < p.best_grid.cost_eur / 5


def test_grey_day_stays_at_night():
    p = plan_days(_day(GREY), DhwParams())[0]
    assert p.best.start.hour < 6
    assert p.target == 50.0
    assert p.element_hours == []


def test_a_little_sun_already_beats_the_night():
    # 0,4 kWh eigen zon in het middagblok maakt het goedkoper dan de nacht (25 vs 20 ct).
    p = plan_days(_day(HAZY), DhwParams())[0]
    assert 10 <= p.best.start.hour <= 14
    assert 0.2 < p.best.solar_share < 0.8
    assert p.target == 50.0


def test_netting_makes_sun_worth_the_same_as_buying():
    # Tijdens saldering is terugleveren evenveel waard als inkopen: zon wint dan niet.
    hours = _day(SUNNY)
    for h in hours:
        h.sell = h.buy
    p = plan_days(hours, DhwParams())[0]
    assert p.best.start.hour < 6


def test_partial_sun_counts_only_the_covered_part():
    hours = _day(SUNNY)
    block = block_cost(hours[12:14], DhwParams())
    assert block is not None and block.solar_share == 1.0
    weak = [
        DhwHour(start=h.start, buy=h.buy, sell=h.sell, pv_kwh=0.8, load_kwh=0.3, t_out=12.0)
        for h in hours[12:14]
    ]
    part = block_cost(weak, DhwParams())
    assert part is not None and 0.3 < part.solar_share < 1.0
    assert block.cost_eur < part.cost_eur


def test_element_only_after_heat_pump_and_when_export_is_worth_less():
    p = plan_days(_day(SUNNY), DhwParams())[0]
    assert p.element_hours, "zon-overschot >= 1,5 kW na de lading en kale prijs laag"
    assert all(h >= p.best.end for h in p.element_hours)
    # Levert terugleveren meer op dan warmtepompwarmte kost, dan geen element.
    p2 = plan_days(_day(SUNNY, sell_mid=0.15), DhwParams())[0]
    assert p2.element_hours == [] or p2.target == 50.0


def test_summary_compares_with_current_choice():
    hours = _day(SUNNY)
    params = DhwParams()
    plans = plan_days(hours, params, UTC)
    current = block_cost(hours[3:5], params)
    info = summary(plans, UTC, current)
    assert info["zonbuffer"] is True
    assert "eigen zon" in info["reden"]
    assert info["verschil_eur"] > 0
    assert info["dagen"][0]["blok"]["zon_deel"] >= 0.99


def test_empty_input_gives_no_plan():
    assert summary(plan_days([], DhwParams()), UTC)["advies"] == "geen plan"
