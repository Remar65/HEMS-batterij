from custom_components.hems_batterij.controller import (
    BatteryState,
    ControllerSettings,
    ControlTarget,
    allocate,
    control_step,
    desired_total_w,
    dhw_exclusion_w,
)
from custom_components.hems_batterij.planner import (
    MODE_GRID_CHARGE,
    MODE_HOLD,
    MODE_SAFETY,
    MODE_SELF_CONSUMPTION,
    MODE_SELL,
)

SETTINGS = ControllerSettings(smoothing=0.0)


def bat(name, soc, power=0.0, eff=0.8, **kw):
    return BatteryState(
        name=name,
        soc_pct=soc,
        capacity_kwh=5.12,
        ac_power_w=power,
        max_charge_w=2500,
        max_discharge_w=2500,
        soc_min_pct=12,
        soc_max_pct=100,
        efficiency=eff,
        **kw,
    )


SELF = ControlTarget(MODE_SELF_CONSUMPTION, max_charge_w=5000, max_discharge_w=5000)


def test_self_consumption_brings_p1_to_zero():
    # Huis neemt 600 W af uit het net, batterijen staan stil: 600 W ontladen.
    result = control_step(SELF, 600, [bat("m1", 50), bat("m2", 50)], None, SETTINGS)
    assert result.total_w == 600
    # Klein vermogen: maar één batterij, bij gelijke stand die met het beste rendement.
    assert sorted(result.per_battery_w.values()) == [0, 600]


def test_small_power_goes_to_fullest_battery():
    split = allocate(500, [bat("m1", 80), bat("m2", 40)], SETTINGS)
    assert split == {"m1": 500, "m2": 0}
    split = allocate(-500, [bat("m1", 80), bat("m2", 40)], SETTINGS)
    assert split == {"m1": 0, "m2": -500}


def test_large_power_split_and_capped():
    split = allocate(4000, [bat("m1", 90), bat("m2", 50)], SETTINGS)
    assert sum(split.values()) == 4000
    assert split["m1"] > split["m2"]
    assert max(split.values()) <= 2500
    split = allocate(6000, [bat("m1", 90), bat("m2", 50)], SETTINGS)
    assert split == {"m1": 2500, "m2": 2500}


def test_empty_battery_not_discharged():
    split = allocate(1000, [bat("m1", 12), bat("m2", 60)], SETTINGS)
    assert split["m1"] == 0 and split["m2"] == 1000


def test_hold_blocks_discharge_but_allows_pv_charge():
    hold = ControlTarget(MODE_HOLD, max_charge_w=5000, max_discharge_w=0)
    assert control_step(hold, 800, [bat("m1", 70), bat("m2", 70)], None, SETTINGS).total_w == 0
    assert control_step(hold, -900, [bat("m1", 70), bat("m2", 70)], None, SETTINGS).total_w == -900


def test_grid_charge_fixed_power():
    target = ControlTarget(MODE_GRID_CHARGE, fixed_w=-3000, max_charge_w=3000)
    result = control_step(target, 200, [bat("m1", 30), bat("m2", 40)], None, SETTINGS)
    assert result.total_w == -3000
    assert result.per_battery_w["m1"] < result.per_battery_w["m2"] < 0  # leegste krijgt meer


def test_safety_when_p1_missing():
    result = control_step(SELF, None, [bat("m1", 50), bat("m2", 50)], None, SETTINGS)
    assert result.mode == MODE_SAFETY
    assert result.total_w == 0
    assert any("P1" in r for r in result.safety_reasons)


def test_alarm_excludes_battery():
    batteries = [bat("m1", 50, alarms=["BMS-beveiliging actief"]), bat("m2", 50)]
    result = control_step(SELF, 3000, batteries, None, SETTINGS)
    assert result.per_battery_w["m1"] == 0
    assert result.per_battery_w["m2"] == 2500
    assert result.safety_reasons


def test_stale_battery_data_all_batteries_means_safety():
    batteries = [bat("m1", 50, available=False), bat("m2", 50, available=False)]
    assert control_step(SELF, 500, batteries, None, SETTINGS).mode == MODE_SAFETY


def test_no_plan_falls_back_to_self_consumption():
    result = control_step(None, 400, [bat("m1", 50), bat("m2", 50)], None, SETTINGS)
    assert result.mode == MODE_SELF_CONSUMPTION
    assert result.total_w == 400


def test_tracks_existing_battery_power():
    # Batterijen leveren al 1000 W, P1 is nog 200 W afname: totaal naar 1200 W.
    result = control_step(SELF, 200, [bat("m1", 50, 500), bat("m2", 50, 500)], None, SETTINGS)
    assert result.total_w == 1200


def test_power_cap_learner_moves_shortfall_to_other_battery():
    from datetime import datetime, timedelta

    from custom_components.hems_batterij.controller import PowerCapLearner

    learner = PowerCapLearner()
    t0 = datetime(2026, 10, 23, 16, 0)
    # M2 krijgt 1500 W gevraagd maar levert 797 W (na een storing teruggevallen op 800 W).
    assert learner.observe("m2", 1500, 797, t0) is None
    assert learner.observe("m2", 1500, 797, t0 + timedelta(seconds=10)) is None
    note = learner.observe("m2", 1500, 797, t0 + timedelta(seconds=35))
    assert note and "797" in note
    now = t0 + timedelta(seconds=40)
    capped = learner.apply([bat("m1", 50), bat("m2", 50)], now)
    assert capped[1].max_discharge_w == 797
    assert capped[1].max_charge_w == 2500
    assert capped[0].max_discharge_w == 2500
    per = allocate(1900, capped, SETTINGS)
    assert per["m2"] == 797
    assert per["m1"] == 1103
    # Na een half uur opnieuw proberen met de gewone grens.
    later = learner.apply([bat("m2", 50)], t0 + timedelta(minutes=31))
    assert later[0].max_discharge_w == 2500


def test_power_cap_learner_ignores_ramp_and_small_commands():
    from datetime import datetime, timedelta

    from custom_components.hems_batterij.controller import PowerCapLearner

    learner = PowerCapLearner()
    t0 = datetime(2026, 10, 23, 16, 0)
    # Even achterlopen bij het opbouwen van vermogen is geen grens.
    learner.observe("m1", 2000, 300, t0)
    learner.observe("m1", 2000, 1950, t0 + timedelta(seconds=10))
    assert learner.observe("m1", 2000, 300, t0 + timedelta(seconds=35)) is None
    # Kleine opdrachten tellen niet mee.
    learner.observe("m1", 100, 0, t0)
    assert learner.observe("m1", 100, 0, t0 + timedelta(seconds=60)) is None
    assert learner.caps(t0 + timedelta(seconds=60)) == {}


def test_force_charge_until_target_then_none():
    from custom_components.hems_batterij.controller import force_charge_target

    m1 = BatteryState("marstek_m1", 40.0, 5.12, 0.0, 2500, 2500, 12, 100)
    m2 = BatteryState("marstek_m2", 95.0, 5.12, 0.0, 2500, 2500, 12, 100)
    target = force_charge_target([m1, m2], 90)
    assert target is not None
    assert target.mode == MODE_GRID_CHARGE
    assert target.fixed_w == -2500  # alleen M1 moet nog, M2 zit al boven 90%
    assert force_charge_target([m2], 90) is None
    # Eigen laadgrens van de batterij telt: 100% gevraagd, batterij stopt op 95%.
    capped = BatteryState("marstek_m2", 95.0, 5.12, 0.0, 2500, 2500, 12, 95)
    assert force_charge_target([capped], 100) is None
    alarm = BatteryState("marstek_m1", 40.0, 5.12, 0.0, 2500, 2500, 12, 100, alarms=["te warm"])
    assert force_charge_target([alarm], 100) is None


def test_dhw_exclusion_only_when_later_is_better():
    cheap, margin = 0.15, 0.03
    # Warm water loopt en het plan wil later voor 0,45 ontladen: uit het net halen.
    assert dhw_exclusion_w(1800.0, MODE_SELF_CONSUMPTION, cheap, 0.45, margin) == 1800.0
    assert dhw_exclusion_w(1800.0, MODE_HOLD, cheap, 0.45, margin) == 1800.0
    # Later nauwelijks duurder, geen run, of het plan heeft een vaste opdracht: niets doen.
    assert dhw_exclusion_w(1800.0, MODE_SELF_CONSUMPTION, cheap, 0.17, margin) == 0.0
    assert dhw_exclusion_w(1800.0, MODE_SELF_CONSUMPTION, cheap, None, margin) == 0.0
    assert dhw_exclusion_w(100.0, MODE_SELF_CONSUMPTION, cheap, 0.45, margin) == 0.0
    assert dhw_exclusion_w(None, MODE_SELF_CONSUMPTION, cheap, 0.45, margin) == 0.0
    assert dhw_exclusion_w(1800.0, MODE_SELL, cheap, 0.45, margin) == 0.0


def test_excluded_load_comes_from_the_grid_but_never_charges():
    settings = ControllerSettings(smoothing=0.0)
    # Huis vraagt 2000 W, waarvan 1800 W warm water: batterij dekt alleen de rest.
    target = ControlTarget(
        mode=MODE_SELF_CONSUMPTION, max_charge_w=2500.0, max_discharge_w=2500.0, exclude_load_w=1800.0
    )
    assert desired_total_w(target, 2000.0, 0.0, None, settings) == 200.0
    # Niet omslaan naar laden als de run groter is dan de vraag.
    assert desired_total_w(target, 500.0, 0.0, None, settings) == 0.0
    # Zon-overschot blijft gewoon de batterij in.
    assert desired_total_w(target, -1000.0, 0.0, None, settings) == -1000.0


# --- Pulserend verbruik (inductiekoken) ---------------------------------------

from datetime import datetime as _dt, timedelta as _td

from custom_components.hems_batterij.controller import PulseFilter as _PulseFilter


def _feed(values, step_s=5):
    f = _PulseFilter()
    t0 = _dt(2026, 12, 20, 17, 41)
    out = []
    for i, v in enumerate(values):
        out.append(f.update(t0 + _td(seconds=i * step_s), v))
    return f, out


def test_pulsfilter_rustig_verbruik_geen_filter():
    _, out = _feed([500, 520, 480, 510, 900, 910, 905, 600])
    assert all(o is None for o in out)


def test_pulsfilter_inductie_levert_basisniveau():
    # Vraag aan de batterijen wisselt elke ~10 s tussen ~600 W en ~1900 W.
    values = [600, 1900, 1850, 600, 650, 1900, 1880, 620, 600, 1950, 1900, 610]
    f, out = _feed(values)
    assert f.active
    assert out[-1] is not None and 590 <= out[-1] <= 660


def test_pulsfilter_over_nul_heen_doet_niets():
    values = [-500, 900, 850, -500, -450, 900, 880, -480, -500]
    _, out = _feed(values)
    assert out[-1] == 0.0


def test_pulsfilter_laat_los_na_rust():
    values = [600, 1900, 1850, 600, 650, 1900, 1880, 620] + [700] * 20
    f, out = _feed(values)
    assert out[-1] is None and not f.active


def test_pulsfilter_in_desired_total():
    from custom_components.hems_batterij.controller import (
        ControllerSettings as CS,
        ControlTarget as CT,
        desired_total_w as dtw,
    )
    from custom_components.hems_batterij.planner import MODE_SELF_CONSUMPTION as SC

    target = CT(mode=SC, max_charge_w=5000, max_discharge_w=5000, reason="x")
    # P1 nu -900 (pit uit, batterij levert te veel): met filter blijft het basisniveau staan.
    assert dtw(target, -900, 1500, 600, CS(smoothing=0.0), pulse_floor_w=600) == 600
