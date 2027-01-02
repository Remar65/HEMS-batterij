"""Planner: kiest per kwartier wat de batterijen (samen) het beste kunnen doen.

Werkwijze: dynamisch programmeren over de laadtoestand (kWh in de cellen) voor
alle bekende prijskwartieren. Per kwartier telt:

- netkosten: afname x inkoopprijs, teruglevering x terugleverprijs
  (tot het einde van de saldering is terugleveren evenveel waard als afnemen);
- slijtage: per kWh die uit de batterij komt (DC), bijvoorbeeld 4,7 ct;
- rendement: laden en ontladen kosten elk de wortel van het gemeten
  round-trip-rendement.

Daarbovenop telt een rangorde die Marco heeft vastgelegd (geen echte kosten,
alleen zwaarte in de afweging):

1. zon zelf gebruiken: zon-overschot dat naar het net gaat terwijl het de
   batterij in had gekund, krijgt een strafpost (`solar_first`);
2. batterijen benutten voor het eigen huis;
3. handelen: laden uit het net en ontladen naar het net moeten minstens
   `trade_margin` per kWh extra opleveren voordat de planner het doet.

Wat aan het einde van de horizon nog in de batterij zit, krijgt een
restwaarde (gemiddelde inkoopprijs x ontlaadrendement - slijtage), zodat de
planner de batterij niet om middernacht leeggooit omdat de prijzen van
morgen nog niet bekend zijn.

Puur Python (geen Home Assistant-imports), zodat dit los te testen is.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import math

# Modi voor de snelle regellus.
MODE_SELF_CONSUMPTION = "zelfverbruik"  # P1 naar 0 regelen binnen de grenzen
MODE_GRID_CHARGE = "net_laden"  # vast laadvermogen, ook uit het net
MODE_SELL = "verkopen"  # vast ontlaadvermogen, ook naar het net
MODE_HOLD = "vasthouden"  # niet ontladen, zon-overschot mag wel de batterij in
MODE_SAFETY = "vangnet"  # er klopt iets niet: niets voorstellen

ALL_MODES = [MODE_SELF_CONSUMPTION, MODE_GRID_CHARGE, MODE_SELL, MODE_HOLD, MODE_SAFETY]

# Kleine straf per kWh verplaatste energie, zodat de planner bij gelijke kosten
# kiest voor minder heen-en-weer schuiven.
_TIE_BREAK_EUR_PER_KWH = 0.0001
# Onder deze hoeveelheid (kWh per kwartier) telt iets als "niets".
_TOLERANCE_KWH = 0.03
# Netladen of verkopen kleiner dan dit per kwartier levert niets op (afrondingsrest van de
# planner) en ziet er alleen onlogisch uit; dan geldt gewoon vasthouden of zelfverbruik.
_MIN_GRID_ORDER_KWH = 0.1
# Netladen dat eindigt boven deze vulgraad (deel van soc_max) laadt door tot vol: de laatste
# procenten kosten bijna niets en een volle batterij helpt het BMS bij het balanceren (Marco 29-12).
_TOP_UP_FRACTION = 0.95
# ... maar een extra kwartier alleen als de prijs daar hooguit zoveel keer de laadprijs is.
_TOP_UP_PRICE_FACTOR = 2.0
# Vanaf zoveel verwacht zon-overschot (kWh, rest van de dag) telt verkopen als ruimte maken.
_SOLAR_AHEAD_KWH = 0.5
# Is het verwachte zon-overschot van een hele dag kleiner dan dit (kWh), dan rekent de planner
# er niet mee: geen batterij leegmaken voor een paar procent zon die misschien niet komt. Een
# volle batterij is dan meer waard (balanceren), en komt het overschot toch, dan slaat
# zelfverbruik het gewoon op als er plek is (Marco 2-1-2027).
_MIN_DAY_SURPLUS_KWH = 0.5


@dataclass(frozen=True)
class BatteryModel:
    """De batterijen samen gezien als één grote batterij."""

    capacity_kwh: float
    soc_min_kwh: float
    soc_max_kwh: float
    max_charge_kw: float
    max_discharge_kw: float
    roundtrip_efficiency: float
    wear_eur_per_kwh: float

    @property
    def charge_efficiency(self) -> float:
        return math.sqrt(self.roundtrip_efficiency)

    @property
    def discharge_efficiency(self) -> float:
        return math.sqrt(self.roundtrip_efficiency)


@dataclass(frozen=True)
class PlanSlot:
    """Invoer voor één kwartier."""

    start: datetime
    end: datetime
    buy: float  # €/kWh
    sell: float  # €/kWh
    pv_kwh: float
    load_kwh: float
    forecast: bool = False  # prijs is een (gedempte) voorspelling, nog niet door Zonneplan bekend
    # Zoveel zon-overschot kan HEMS in dit kwartier wegdimmen (Enphase) als terugleveren geld kost.
    curtail_kwh: float = 0.0

    @property
    def hours(self) -> float:
        return (self.end - self.start).total_seconds() / 3600.0


@dataclass
class PlanStep:
    """Uitkomst voor één kwartier."""

    start: datetime
    end: datetime
    buy: float
    sell: float
    pv_kwh: float
    load_kwh: float
    soc_start_kwh: float
    soc_end_kwh: float
    battery_ac_kwh: float  # + = ontladen naar huis/net, - = laden
    grid_kwh: float  # + = afname, - = teruglevering
    cost_eur: float  # netkosten + slijtage in dit kwartier
    baseline_cost_eur: float  # netkosten als de batterij niets zou doen
    mode: str = MODE_SELF_CONSUMPTION
    fixed_w: float | None = None  # alleen bij net_laden / verkopen
    max_charge_w: float = 0.0
    max_discharge_w: float = 0.0
    reason: str = ""
    forecast: bool = False
    topped_up: bool = False  # netladen doorgezet tot vol (zie _top_up)

    def as_dict(self) -> dict:
        data = {
            "start": self.start.isoformat(),
            "modus": self.mode,
            "batterij_kwh": round(self.battery_ac_kwh, 3),
            "soc_eind_kwh": round(self.soc_end_kwh, 2),
            "net_kwh": round(self.grid_kwh, 3),
            "prijs": round(self.buy, 4),
            "reden": self.reason,
        }
        if self.forecast:
            data["voorspeld"] = True
        return data


@dataclass
class Plan:
    created: datetime
    steps: list[PlanStep] = field(default_factory=list)
    terminal_value_eur_per_kwh: float = 0.0

    @property
    def cost_eur(self) -> float:
        return sum(s.cost_eur for s in self.steps)

    @property
    def baseline_cost_eur(self) -> float:
        return sum(s.baseline_cost_eur for s in self.steps)

    @property
    def soc_end_kwh(self) -> float:
        return self.steps[-1].soc_end_kwh if self.steps else 0.0

    def expected_saving_eur(self, soc_now_kwh: float) -> float:
        """Besparing t.o.v. niets doen, inclusief verschil in restwaarde."""
        if not self.steps:
            return 0.0
        stored_delta = (self.soc_end_kwh - soc_now_kwh) * self.terminal_value_eur_per_kwh
        return self.baseline_cost_eur - self.cost_eur + stored_delta

    def step_at(self, moment: datetime) -> PlanStep | None:
        for step in self.steps:
            if step.start <= moment < step.end:
                return step
        return None


def break_even_spread(buy_price: float, roundtrip_efficiency: float, wear: float) -> float:
    """Minimale prijsverschil (€/kWh) waarbij laden en later ontladen loont."""
    return buy_price * (1.0 / roundtrip_efficiency - 1.0) + wear


@dataclass(frozen=True)
class Priorities:
    """Rangorde zon > eigen huis > handel, uitgedrukt in €/kWh-strafposten."""

    solar_first_eur_per_kwh: float = 0.10
    trade_margin_eur_per_kwh: float = 0.03
    # Bovenin niet op de cent sturen: energie boven _TOP_UP_FRACTION ontladen moet minstens
    # zoveel meer opleveren dan bewaren (Marco 2-1-2027).
    top_margin_eur_per_kwh: float = 0.03
    # Rust na vol: tot dit moment kost ontladen deze extra marge, zodat de batterij stil op
    # 100% blijft om te balanceren en alleen een echt hoge prijs hem eerder laat ontladen.
    rest_until: datetime | None = None
    rest_margin_eur_per_kwh: float = 0.10


def _priority_penalty(
    grid_kwh: float, ac_kwh: float, slot: PlanSlot, prio: Priorities, solar_ahead: bool = False
) -> float:
    surplus = max(0.0, slot.pv_kwh - slot.load_kwh)
    export = max(0.0, -grid_kwh)
    solar_export = min(export, surplus)
    battery_export = export - solar_export
    grid_charge = max(0.0, -ac_kwh - surplus)
    # Batterij naar het net leegmaken terwijl er later vandaag nog zon-overschot komt, is
    # vooral ruimte maken voor die zon. Dat telt even zwaar als zon terugleveren, zodat de
    # zon-eerst-regel geen schijnwinst oplevert: alleen echte prijsverschillen beslissen dan.
    sell_weight = max(prio.trade_margin_eur_per_kwh, prio.solar_first_eur_per_kwh if solar_ahead else 0.0)
    return (
        solar_export * prio.solar_first_eur_per_kwh
        + battery_export * sell_weight
        + grid_charge * prio.trade_margin_eur_per_kwh
    )


def _planning_net_loads(slots: list[PlanSlot], min_kwh: float = _MIN_DAY_SURPLUS_KWH) -> list[float]:
    """Netto verbruik per slot voor de planning; een klein dag-overschot telt niet mee."""
    surplus_per_day: dict = {}
    for slot in slots:
        day = slot.start.date()
        surplus_per_day[day] = surplus_per_day.get(day, 0.0) + max(0.0, slot.pv_kwh - slot.load_kwh)
    result = []
    for slot in slots:
        net_load = slot.load_kwh - slot.pv_kwh
        if surplus_per_day[slot.start.date()] < min_kwh:
            net_load = max(0.0, net_load)
        result.append(net_load)
    return result


def _solar_ahead_today(slots: list[PlanSlot], min_kwh: float = _SOLAR_AHEAD_KWH) -> list[bool]:
    """Per slot: komt er vanaf hier nog vandaag (lokale dag) zon-overschot van betekenis?"""
    result = [False] * len(slots)
    remaining = 0.0
    day = None
    for i in range(len(slots) - 1, -1, -1):
        slot = slots[i]
        if slot.start.date() != day:
            day = slot.start.date()
            remaining = 0.0
        remaining += max(0.0, slot.pv_kwh - slot.load_kwh)
        result[i] = remaining >= min_kwh
    return result


def _grid_cost(grid_kwh: float, slot: PlanSlot) -> float:
    if grid_kwh >= 0:
        return grid_kwh * slot.buy
    if slot.sell < 0 and slot.curtail_kwh > 0:
        # Terugleveren kost geld, maar zon-overschot dat gedimd kan worden hoeft niet het net
        # op: dat deel kost niets (en levert niets op).
        surplus = max(0.0, slot.pv_kwh - slot.load_kwh)
        avoidable = min(-grid_kwh, surplus, slot.curtail_kwh)
        return (grid_kwh + avoidable) * slot.sell
    return grid_kwh * slot.sell


def make_plan(
    slots: list[PlanSlot],
    battery: BatteryModel,
    soc_now_kwh: float,
    created: datetime,
    step_kwh: float = 0.05,
    priorities: Priorities | None = None,
) -> Plan:
    """Bereken het goedkoopste laad/ontlaadschema over alle slots."""
    plan = Plan(created=created)
    prio = priorities or Priorities()
    if not slots:
        return plan

    lo, hi = battery.soc_min_kwh, battery.soc_max_kwh
    n_levels = max(1, int(round((hi - lo) / step_kwh))) + 1
    levels = [lo + i * (hi - lo) / (n_levels - 1) for i in range(n_levels)] if n_levels > 1 else [lo]
    level_step = levels[1] - levels[0] if n_levels > 1 else 1.0

    def nearest_level(soc: float) -> int:
        if n_levels == 1:
            return 0
        return min(n_levels - 1, max(0, int(round((soc - lo) / level_step))))

    eta_c, eta_d = battery.charge_efficiency, battery.discharge_efficiency
    avg_buy = sum(s.buy for s in slots) / len(slots)
    terminal_value = max(0.0, avg_buy * eta_d - battery.wear_eur_per_kwh)
    plan.terminal_value_eur_per_kwh = terminal_value

    n = len(slots)
    inf = float("inf")
    solar_ahead = _solar_ahead_today(slots)
    planning_net_load = _planning_net_loads(slots)
    top_band = _TOP_UP_FRACTION * hi
    # value[i][k] = minimale kosten vanaf slot i met laadtoestand levels[k]
    value_next = [-(lv - lo) * terminal_value for lv in levels]
    choices: list[list[int]] = [[0] * n_levels for _ in range(n)]

    for i in range(n - 1, -1, -1):
        slot = slots[i]
        max_up = battery.max_charge_kw * slot.hours * eta_c  # DC kWh erbij
        max_down = battery.max_discharge_kw * slot.hours / eta_d  # DC kWh eraf
        up_steps = int(max_up / level_step + 1e-9) if n_levels > 1 else 0
        down_steps = int(max_down / level_step + 1e-9) if n_levels > 1 else 0
        net_load = planning_net_load[i]
        resting = prio.rest_until is not None and slot.start < prio.rest_until
        value_here = [inf] * n_levels
        choice_here = choices[i]
        for k in range(n_levels):
            best, best_j = inf, k
            for j in range(max(0, k - down_steps), min(n_levels - 1, k + up_steps) + 1):
                delta = levels[j] - levels[k]
                if delta >= 0:
                    ac = -delta / eta_c
                    wear = 0.0
                else:
                    ac = -delta * eta_d
                    wear = -delta * battery.wear_eur_per_kwh
                    wear += max(0.0, levels[k] - max(levels[j], top_band)) * prio.top_margin_eur_per_kwh
                    if resting:
                        wear += -delta * prio.rest_margin_eur_per_kwh
                grid = net_load - ac
                cost = (
                    _grid_cost(grid, slot)
                    + wear
                    + _priority_penalty(grid, ac, slot, prio, solar_ahead[i])
                    + abs(delta) * _TIE_BREAK_EUR_PER_KWH
                )
                total = cost + value_next[j]
                if total < best:
                    best, best_j = total, j
            value_here[k] = best
            choice_here[k] = best_j
        value_next = value_here

    # Vooruit lopen vanaf de huidige laadtoestand.
    soc_clamped = min(hi, max(lo, soc_now_kwh))
    k = nearest_level(soc_clamped)
    for i, slot in enumerate(slots):
        j = choices[i][k]
        soc_start = soc_clamped if i == 0 else levels[k]
        soc_end = levels[j]
        delta = soc_end - soc_start
        if delta >= 0:
            ac = -delta / eta_c
            wear = 0.0
        else:
            ac = -delta * eta_d
            wear = -delta * battery.wear_eur_per_kwh
        net_load = slot.load_kwh - slot.pv_kwh
        grid = net_load - ac
        step = PlanStep(
            start=slot.start,
            end=slot.end,
            buy=slot.buy,
            sell=slot.sell,
            pv_kwh=slot.pv_kwh,
            load_kwh=slot.load_kwh,
            soc_start_kwh=soc_start,
            soc_end_kwh=soc_end,
            battery_ac_kwh=ac,
            grid_kwh=grid,
            cost_eur=_grid_cost(grid, slot) + wear,
            baseline_cost_eur=_grid_cost(net_load, slot),
            forecast=slot.forecast,
        )
        _classify(step, slot, battery)
        plan.steps.append(step)
        k = j

    _top_up(plan, slots, battery)
    _explain(plan, battery, prio)
    return plan


def _top_up(plan: Plan, slots: list[PlanSlot], battery: BatteryModel) -> None:
    """Laat een netlaadblok dat al boven 95% eindigt doorladen tot vol.

    De planner rekent in stappen van 0,05 kWh en ziet in de laatste procenten vaak geen
    voordeel. Die kosten echter bijna niets, en vol laden helpt bij het balanceren van de
    cellen. Past de rest niet meer in het laatste laadkwartier, dan mag het volgende
    kwartier erbij, maar alleen als de prijs daar hooguit 2x de laadprijs is (Marco 29-12).
    De extra energie blijft in de latere stappen staan (begrensd op vol); bij de volgende
    herplanning rekent de planner gewoon met de echte laadtoestand.
    """
    steps = plan.steps
    hi = battery.soc_max_kwh
    if hi <= 0:
        return
    eta_c = battery.charge_efficiency
    idx = 0
    while idx < len(steps):
        step = steps[idx]
        last_of_block = idx + 1 >= len(steps) or steps[idx + 1].mode != MODE_GRID_CHARGE
        if (
            step.mode != MODE_GRID_CHARGE
            or not last_of_block
            or step.soc_end_kwh < _TOP_UP_FRACTION * hi
            or step.soc_end_kwh >= hi - 1e-6
        ):
            idx += 1
            continue
        charge_price = step.buy
        extra_total = 0.0
        j = idx
        while j < len(steps) and steps[j].soc_end_kwh + extra_total < hi - 1e-6:
            cur = steps[j]
            if j > idx and cur.buy > _TOP_UP_PRICE_FACTOR * charge_price:
                break
            slot = slots[j]
            planned_up = max(0.0, cur.soc_end_kwh - cur.soc_start_kwh)
            room = battery.max_charge_kw * slot.hours * eta_c - planned_up
            extra = min(hi - (cur.soc_end_kwh + extra_total), max(0.0, room))
            if extra <= 1e-6:
                break
            extra_ac = extra / eta_c
            cur.soc_start_kwh = min(hi, cur.soc_start_kwh + extra_total)
            extra_total += extra
            cur.soc_end_kwh = min(hi, cur.soc_end_kwh + extra_total)
            cur.battery_ac_kwh -= extra_ac
            cur.grid_kwh += extra_ac
            cur.cost_eur += extra_ac * slot.buy
            cur.mode = MODE_GRID_CHARGE
            cur.fixed_w = cur.battery_ac_kwh / slot.hours * 1000.0
            cur.max_charge_w = -cur.fixed_w
            cur.topped_up = True
            j += 1
            if j > idx + 1:
                break  # hooguit één kwartier erbij
        for later in steps[j:]:
            later.soc_start_kwh = min(hi, later.soc_start_kwh + extra_total)
            later.soc_end_kwh = min(hi, later.soc_end_kwh + extra_total)
        idx = max(j, idx + 1)


def _classify(step: PlanStep, slot: PlanSlot, battery: BatteryModel) -> None:
    """Vertaal de geplande energie naar een opdracht voor de snelle regellus."""
    hours = slot.hours
    surplus = slot.pv_kwh - slot.load_kwh  # + = zon over
    ac = step.battery_ac_kwh
    full_charge_w = battery.max_charge_kw * 1000.0
    full_discharge_w = battery.max_discharge_kw * 1000.0

    if ac < -_TOLERANCE_KWH and -ac > max(surplus, 0.0) + _MIN_GRID_ORDER_KWH:
        step.mode = MODE_GRID_CHARGE
        step.fixed_w = ac / hours * 1000.0  # negatief = laden
        step.max_charge_w = -step.fixed_w
        return
    if ac > _TOLERANCE_KWH and ac > max(-surplus, 0.0) + _MIN_GRID_ORDER_KWH:
        step.mode = MODE_SELL
        step.fixed_w = ac / hours * 1000.0
        step.max_discharge_w = step.fixed_w
        return

    deficit = -surplus
    has_energy = step.soc_start_kwh > battery.soc_min_kwh + _TOLERANCE_KWH
    if has_energy and deficit > _TOLERANCE_KWH and ac < deficit - _TOLERANCE_KWH and ac <= _TOLERANCE_KWH:
        # Er is vraag, maar de planner bewaart de energie voor later.
        step.mode = MODE_HOLD
        step.max_discharge_w = 0.0
        step.max_charge_w = full_charge_w
        return

    step.mode = MODE_SELF_CONSUMPTION
    step.max_discharge_w = full_discharge_w
    if surplus > _TOLERANCE_KWH and -ac < surplus - _TOLERANCE_KWH:
        # Niet al het zon-overschot opslaan (bijvoorbeeld omdat later goedkoper laden kan).
        step.max_charge_w = max(0.0, -ac / hours * 1000.0)
    else:
        step.max_charge_w = full_charge_w


def _peak_later(later: list[PlanStep], default: float) -> tuple[float, str]:
    """Hoogste latere prijs, met ' (voorspeld)' als die uit de prijsvoorspelling komt."""
    best = max(later, key=lambda s: s.buy, default=None)
    if best is None:
        return default, ""
    return best.buy, " (voorspeld)" if best.forecast else ""


def _explain(plan: Plan, battery: BatteryModel, prio: Priorities) -> None:
    """Geef elke stap een korte, leesbare reden."""
    steps = plan.steps
    for idx, step in enumerate(steps):
        later = steps[idx + 1 :]
        if step.mode == MODE_GRID_CHARGE:
            peak, tag = _peak_later(later, step.buy)
            spread = peak - step.buy
            need = (
                break_even_spread(step.buy, battery.roundtrip_efficiency, battery.wear_eur_per_kwh)
                + prio.trade_margin_eur_per_kwh
            )
            step.reason = (
                f"laden uit net à {step.buy * 100:.1f} ct; later tot {peak * 100:.1f} ct{tag} "
                f"(verschil {spread * 100:.1f} ct, nodig {need * 100:.1f} ct)"
            )
            if step.topped_up:
                step.reason += "; doorladen tot vol (balanceren)"
        elif step.mode == MODE_SELL:
            step.reason = (
                f"verkopen à {step.sell * 100:.1f} ct: hoger dan wat de opgeslagen kWh later nog oplevert"
            )
        elif step.mode == MODE_HOLD and prio.rest_until is not None and step.start < prio.rest_until:
            step.reason = f"rust na vol: stil op 100% om te balanceren (tot {prio.rest_until:%H:%M})"
        elif step.mode == MODE_HOLD:
            peak, tag = _peak_later(later, step.buy)
            step.reason = (
                f"niet ontladen bij {step.buy * 100:.1f} ct; "
                f"bewaren voor later (tot {peak * 100:.1f} ct{tag})"
            )
        elif step.soc_end_kwh >= battery.soc_max_kwh - _TOLERANCE_KWH and step.pv_kwh > step.load_kwh:
            step.reason = "batterij vol: zon-overschot gaat naar het net"
        elif step.soc_start_kwh <= battery.soc_min_kwh + _TOLERANCE_KWH and step.load_kwh > step.pv_kwh:
            step.reason = "batterij op minimum: tekort uit het net"
        elif step.max_charge_w < battery.max_charge_kw * 1000.0 - 1:
            step.reason = f"zelfverbruik, zon-overschot deels terugleveren à {step.sell * 100:.1f} ct"
        else:
            step.reason = "zelfverbruik: overschot opslaan, tekort uit batterij"
