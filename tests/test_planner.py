from datetime import datetime, timedelta

import pytest

from custom_components.hems_batterij.planner import (
    MODE_GRID_CHARGE,
    MODE_HOLD,
    MODE_SELF_CONSUMPTION,
    MODE_SELL,
    BatteryModel,
    Plan,
    PlanSlot,
    PlanStep,
    Priorities,
    _classify,
    _top_up,
    break_even_spread,
    make_plan,
)

T0 = datetime.fromisoformat("2026-10-03T00:00:00+02:00")
Q = timedelta(minutes=15)

# Twee Marsteks samen, zoals bij Marco.
BATTERY = BatteryModel(
    capacity_kwh=10.24,
    soc_min_kwh=1.23,
    soc_max_kwh=10.24,
    max_charge_kw=5.0,
    max_discharge_kw=5.0,
    roundtrip_efficiency=0.806,
    wear_eur_per_kwh=0.047,
)


def slots(prices, pv=None, load=0.1, sell=None):
    pv = pv or [0.0] * len(prices)
    sell = sell or prices
    return [
        PlanSlot(T0 + i * Q, T0 + (i + 1) * Q, p, s, v, load)
        for i, (p, s, v) in enumerate(zip(prices, sell, pv, strict=True))
    ]


def test_break_even_matches_rekenmodel():
    # 25 ct inkoop, 80,6% rendement, 4,7 ct slijtage -> ca. 10,7 ct
    assert break_even_spread(0.25, 0.806, 0.047) == pytest.approx(0.1072, abs=1e-3)


def test_charges_cheap_and_covers_expensive_load():
    prices = [0.10] * 8 + [0.50] * 8
    plan = make_plan(slots(prices, load=0.5), BATTERY, soc_now_kwh=1.23, created=T0)
    modes = [s.mode for s in plan.steps]
    assert MODE_GRID_CHARGE in modes[:8]
    assert all(s.battery_ac_kwh >= -1e-9 for s in plan.steps[8:])
    assert sum(s.battery_ac_kwh for s in plan.steps[8:]) > 5.0
    assert plan.expected_saving_eur(1.23) > 0.5


def test_solar_first_stores_pv_even_with_small_spread():
    # Rangorde: zon zelf gebruiken gaat voor. Ook bij een klein prijsverschil en
    # saldering gaat het zon-overschot de batterij in in plaats van naar het net.
    prices = [0.25] * 8 + [0.30] * 8
    pv = [1.0] * 8 + [0.0] * 8
    plan = make_plan(slots(prices, pv=pv, load=0.1), BATTERY, soc_now_kwh=1.23, created=T0)
    assert plan.steps[7].soc_end_kwh > 5.0
    assert all(s.mode == MODE_SELF_CONSUMPTION for s in plan.steps[:8])


def test_without_solar_first_pv_is_exported_when_spread_too_small():
    # Zonder die voorrang is terugleveren met saldering voordeliger dan opslaan.
    prices = [0.25] * 8 + [0.30] * 8
    pv = [1.0] * 8 + [0.0] * 8
    plan = make_plan(
        slots(prices, pv=pv, load=0.1),
        BATTERY,
        soc_now_kwh=1.23,
        created=T0,
        priorities=Priorities(solar_first_eur_per_kwh=0.0, trade_margin_eur_per_kwh=0.0),
    )
    assert plan.steps[7].soc_end_kwh < 1.5


def test_trade_margin_blocks_marginal_arbitrage():
    # Verschil net boven break-even (~10,7 ct): zonder drempel handelen, met 3 ct drempel niet.
    prices = [0.25] * 8 + [0.365] * 8
    free = make_plan(
        slots(prices, load=0.1),
        BATTERY,
        soc_now_kwh=1.23,
        created=T0,
        priorities=Priorities(trade_margin_eur_per_kwh=0.0),
    )
    strict = make_plan(slots(prices, load=0.1), BATTERY, soc_now_kwh=1.23, created=T0)
    assert any(s.mode == MODE_GRID_CHARGE for s in free.steps)
    assert all(s.mode != MODE_GRID_CHARGE for s in strict.steps)


def test_small_spread_does_not_trade():
    # 5 ct verschil is minder dan de ~10 ct die nodig is: niet laden uit het net.
    prices = [0.25] * 8 + [0.30] * 8
    plan = make_plan(slots(prices, load=0.3), BATTERY, soc_now_kwh=1.23, created=T0)
    assert all(s.mode != MODE_GRID_CHARGE for s in plan.steps)
    assert all(s.battery_ac_kwh >= -1e-9 for s in plan.steps)


def test_pv_surplus_is_stored_for_evening_after_netting():
    # Na saldering levert terugleveren weinig op: zon opslaan, maar niet uit het net laden
    # (5 ct verschil is minder dan de ~10 ct die laden uit het net kost).
    prices = [0.25] * 8 + [0.30] * 8
    sell = [0.02] * 16
    pv = [1.0] * 8 + [0.0] * 8  # 4 kW zon, huis 0,4 kW
    plan = make_plan(slots(prices, pv=pv, load=0.1, sell=sell), BATTERY, soc_now_kwh=1.23, created=T0)
    assert plan.steps[7].soc_end_kwh > 5.0
    assert all(s.mode == MODE_SELF_CONSUMPTION for s in plan.steps[:8])
    assert all(s.mode != MODE_GRID_CHARGE for s in plan.steps)


def test_hold_before_peak():
    # Batterij vol, nu middelmatig, straks duur: niet nu al ontladen.
    prices = [0.25] * 4 + [0.33] * 20
    plan = make_plan(slots(prices, load=0.1), BATTERY, soc_now_kwh=7.0, created=T0)
    assert plan.steps[0].mode == MODE_HOLD
    assert plan.steps[0].max_discharge_w == 0
    assert "bewaren" in plan.steps[0].reason


def test_sell_on_extreme_peak_after_netting():
    # Na saldering: piek met hoge terugleverprijs, daarna goedkoop.
    prices = [0.80] * 2 + [0.10] * 10
    sell = [0.70] * 2 + [0.02] * 10
    plan = make_plan(slots(prices, load=0.05, sell=sell), BATTERY, soc_now_kwh=9.0, created=T0)
    assert plan.steps[0].mode == MODE_SELL
    assert plan.steps[0].fixed_w > 0


def test_limits_are_respected():
    prices = [0.05] * 4 + [0.60] * 4
    plan = make_plan(slots(prices, load=0.2), BATTERY, soc_now_kwh=1.23, created=T0)
    for s in plan.steps:
        assert BATTERY.soc_min_kwh - 1e-6 <= s.soc_end_kwh <= BATTERY.soc_max_kwh + 1e-6
        assert abs(s.battery_ac_kwh) / 0.25 <= 5.0 + 1e-6


def test_flat_prices_nothing_special():
    plan = make_plan(slots([0.30] * 16, load=0.2), BATTERY, soc_now_kwh=5.0, created=T0)
    assert all(s.mode in (MODE_SELF_CONSUMPTION, MODE_HOLD) for s in plan.steps)
    assert all(s.mode != MODE_GRID_CHARGE for s in plan.steps)


def test_empty_input():
    plan = make_plan([], BATTERY, soc_now_kwh=5.0, created=T0)
    assert plan.steps == []
    assert plan.expected_saving_eur(5.0) == 0.0


def test_full_day_is_fast_enough():
    import time

    prices = [0.2 + 0.2 * ((i % 96) / 96) for i in range(140)]
    start = time.perf_counter()
    make_plan(slots(prices, load=0.15), BATTERY, soc_now_kwh=5.0, created=T0, step_kwh=0.1)
    assert time.perf_counter() - start < 5.0


def test_no_selling_just_to_make_room_for_solar():
    # Les uit de HBC-ochtendverkoop: 's ochtends de batterij aan het net verkopen om
    # ruimte te maken voor zon die anders voor 31 ct teruggeleverd wordt, kost geld als de
    # avond duurder is. De zon-eerst-regel mag dat niet als winst laten tellen.
    prices = [0.38] * 4 + [0.31] * 28 + [0.42] * 12
    pv = [0.0] * 4 + [0.8] * 28 + [0.0] * 12
    plan = make_plan(slots(prices, pv=pv, load=0.1), BATTERY, soc_now_kwh=8.2, created=T0)
    assert all(s.mode != MODE_SELL for s in plan.steps[:4])
    assert plan.steps[3].soc_end_kwh > 7.5


def test_morning_sale_still_allowed_when_it_really_pays():
    # Is de ochtendprijs echt hoog, dan blijft verkopen gewoon mogelijk.
    prices = [0.70] * 4 + [0.31] * 28 + [0.42] * 12
    pv = [0.0] * 4 + [0.8] * 28 + [0.0] * 12
    plan = make_plan(slots(prices, pv=pv, load=0.1), BATTERY, soc_now_kwh=8.2, created=T0)
    assert any(s.mode == MODE_SELL for s in plan.steps[:4])


def _step(ac_kwh, soc_start=3.0):
    return PlanStep(
        start=T0,
        end=T0 + Q,
        buy=0.24,
        sell=0.24,
        pv_kwh=0.0,
        load_kwh=0.1,
        soc_start_kwh=soc_start,
        soc_end_kwh=soc_start - ac_kwh,
        battery_ac_kwh=ac_kwh,
        grid_kwh=0.1 + ac_kwh,
        cost_eur=0.0,
        baseline_cost_eur=0.0,
    )


def test_tiny_grid_orders_are_not_worth_a_fixed_command():
    # 22 okt 05:15: plan wilde 0,05 kWh uit het net laden, verschil met de middag < 0,1 ct.
    slot = slots([0.24])[0]
    tiny = _step(-0.05)
    _classify(tiny, slot, BATTERY)
    assert tiny.mode == MODE_HOLD and tiny.fixed_w is None
    real = _step(-0.3)
    _classify(real, slot, BATTERY)
    assert real.mode == MODE_GRID_CHARGE and real.fixed_w == pytest.approx(-1200)
    tiny_sell = _step(0.15)  # huis vraagt 0,1, dus maar 0,05 kWh naar het net
    _classify(tiny_sell, slot, BATTERY)
    assert tiny_sell.mode == MODE_SELF_CONSUMPTION
    real_sell = _step(0.4)
    _classify(real_sell, slot, BATTERY)
    assert real_sell.mode == MODE_SELL


ONE = BatteryModel(
    capacity_kwh=5.12,
    soc_min_kwh=0.61,
    soc_max_kwh=5.12,
    max_charge_kw=2.5,
    max_discharge_kw=2.5,
    roundtrip_efficiency=0.81,
    wear_eur_per_kwh=0.02,
)


def _tstep(i, mode, soc_start, soc_end, ac):
    return PlanStep(
        start=T0 + i * Q,
        end=T0 + (i + 1) * Q,
        buy=0.15,
        sell=0.15,
        pv_kwh=0.0,
        load_kwh=0.1,
        soc_start_kwh=soc_start,
        soc_end_kwh=soc_end,
        battery_ac_kwh=ac,
        grid_kwh=0.1 - ac,
        cost_eur=0.0,
        baseline_cost_eur=0.0,
        mode=mode,
        fixed_w=ac * 4000 if mode == MODE_GRID_CHARGE else None,
    )


def test_grid_charge_above_95_percent_tops_up_to_full():
    plan = Plan(created=T0)
    plan.steps = [
        _tstep(0, MODE_GRID_CHARGE, 4.42, 4.72, -0.33),
        _tstep(1, MODE_GRID_CHARGE, 4.72, 5.02, -0.33),
        _tstep(2, MODE_HOLD, 5.02, 5.02, 0.0),
        _tstep(3, MODE_SELF_CONSUMPTION, 5.02, 4.80, 0.2),
    ]
    _top_up(plan, slots([0.15] * 4), ONE)
    last = plan.steps[1]
    assert last.soc_end_kwh == pytest.approx(5.12)
    assert last.topped_up and not plan.steps[0].topped_up
    assert last.fixed_w < -1320  # meer laadvermogen dan de oorspronkelijke 1320 W
    assert plan.steps[2].soc_start_kwh == pytest.approx(5.12)
    assert plan.steps[3].soc_end_kwh == pytest.approx(4.90)


def test_grid_charge_below_95_percent_is_left_alone():
    plan = Plan(created=T0)
    plan.steps = [_tstep(0, MODE_GRID_CHARGE, 4.0, 4.5, -0.55), _tstep(1, MODE_HOLD, 4.5, 4.5, 0.0)]
    _top_up(plan, slots([0.15] * 2), ONE)
    assert plan.steps[0].soc_end_kwh == pytest.approx(4.5)
    assert not plan.steps[0].topped_up


def test_top_up_spills_into_next_quarter_only_if_price_at_most_double():
    def plan_with(next_price):
        plan = Plan(created=T0)
        plan.steps = [_tstep(0, MODE_GRID_CHARGE, 4.40, 4.90, -0.55), _tstep(1, MODE_HOLD, 4.90, 4.90, 0.0)]
        plan.steps[1].buy = next_price
        sl = slots([0.15, next_price])
        _top_up(plan, sl, ONE)
        return plan

    ok = plan_with(0.29)  # < 2x 0,15
    assert ok.steps[0].soc_end_kwh == pytest.approx(4.40 + 2.5 * 0.25 * 0.9)
    assert ok.steps[1].mode == MODE_GRID_CHARGE and ok.steps[1].topped_up
    assert ok.steps[1].soc_end_kwh == pytest.approx(5.12)
    too_dear = plan_with(0.31)  # > 2x 0,15
    assert too_dear.steps[1].mode == MODE_HOLD and not too_dear.steps[1].topped_up
    assert too_dear.steps[1].soc_end_kwh < 5.12


def _full_morning_case(pv_midday):
    # 2-1-2027: batterijen vol, ochtendkwartier 24,75 ct, daarna 26-33 ct, na saldering
    # levert terugleveren alleen de kale prijs op. Een klein zon-overschot rond de middag.
    prices = [0.2475] + [0.27] * 15 + [0.33] * 16
    sell = [p - 0.15 for p in prices]
    pv = [0.0] * 12 + [pv_midday] * 4 + [0.0] * 16
    return make_plan(
        slots(prices, pv=pv, load=0.15, sell=sell),
        BATTERY,
        soc_now_kwh=BATTERY.soc_max_kwh,
        created=T0,
        priorities=Priorities(solar_first_eur_per_kwh=0.03),
    )


def test_no_room_made_for_small_solar_surplus():
    # 4 x 0,1 kWh = 0,4 kWh overschot: te weinig om de volle batterij voor leeg te maken.
    plan = _full_morning_case(0.25)
    assert plan.steps[0].battery_ac_kwh <= 1e-9
    assert plan.steps[11].soc_end_kwh == pytest.approx(BATTERY.soc_max_kwh)


def test_room_still_made_for_real_solar_surplus():
    # 4 x 0,45 kWh = 1,8 kWh overschot: dan loont ruimte maken nog steeds.
    plan = _full_morning_case(0.6)
    assert plan.steps[11].soc_end_kwh < BATTERY.soc_max_kwh - 0.5


def test_rest_after_full_holds_unless_price_really_high():
    # Net vol geworden: de eerste 3 uur (12 kwartieren) blijft de batterij stil, ook al
    # is het kwartier iets duurder dan de rest.
    prices = [0.33] * 12 + [0.30] * 20
    rest = T0 + 12 * Q
    prio = Priorities(solar_first_eur_per_kwh=0.03, rest_until=rest)
    plan = make_plan(
        slots(prices, load=0.15), BATTERY, soc_now_kwh=BATTERY.soc_max_kwh, created=T0, priorities=prio
    )
    assert all(s.battery_ac_kwh <= 1e-9 for s in plan.steps[:12])
    assert plan.steps[0].mode == MODE_HOLD
    assert "rust na vol" in plan.steps[0].reason
    # Een echt hoge prijs mag de rust wel onderbreken.
    plan = make_plan(
        slots([0.60] * 12 + [0.30] * 20, load=0.15),
        BATTERY,
        soc_now_kwh=BATTERY.soc_max_kwh,
        created=T0,
        priorities=prio,
    )
    assert plan.steps[0].battery_ac_kwh > 0


def test_top_band_needs_margin_before_discharging():
    # Vol, nu 31 ct en straks 30 ct: het verschil is te klein om bovenin te ontladen.
    prices = [0.31] * 4 + [0.30] * 28
    plan = make_plan(slots(prices, load=0.15), BATTERY, soc_now_kwh=BATTERY.soc_max_kwh, created=T0)
    assert all(s.battery_ac_kwh <= 1e-9 for s in plan.steps[:4])
