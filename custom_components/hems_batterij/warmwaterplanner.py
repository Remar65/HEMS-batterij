"""Warmwaterplanner: wanneer het vat laden het minst kost, met eigen zon (Marco, 24 dec 2026).

Vanaf 1 januari 2027 vervalt de saldering. Een kWh eigen zonnestroom die teruggaat levert
dan alleen de kale marktprijs op, terwijl dezelfde kWh 's nachts kopen ~25 ct kost. Het
warme water is de grootste lading die makkelijk te verschuiven is (1,3-1,9 kWh stroom per
dag), dus dat moet op zonnige dagen 's middags op eigen zon.

Per kandidaat-blok (standaard 2 uur) rekent deze planner:

- stroom per uur = (warmte per lading / bloklengte) / COP(buitentemperatuur);
- het deel dat het verwachte zon-overschot (zon - huisverbruik) dekt kost wat die stroom
  anders zou opleveren: de terugleverprijs (tijdens saldering = inkoopprijs);
- de rest komt uit het net tegen de inkoopprijs.

Per kalenderdag kiest hij het goedkoopste blok. Dekt de zon minstens `solar_buffer_share`
van de stroom, dan adviseert hij de zonbuffer (vat naar 55 in plaats van 50 °C), zodat de
volgende ochtend geen nachtlading nodig is. Daarnaast noemt hij de uren waarin het
elektrische element (1500 W) zinvol is: zon-overschot over na de warmtepomp en terugleveren
levert minder op dan warmte uit de warmtepomp later zou kosten.

Alleen rekenen, geen Home Assistant-imports: los te testen. In v0.11 stuurt het niets; het
staat naast de bestaande warmwater-automatiseringen om te vergelijken (schaduw).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, tzinfo
from typing import Any

# 192 l vat: 0,223 kWh warmte per graad.
TANK_KWH_PER_K = 192 * 1.163 / 1000


@dataclass
class DhwHour:
    """Invoer voor één uur."""

    start: datetime
    buy: float  # €/kWh
    sell: float  # €/kWh, wat een teruggeleverde kWh oplevert
    pv_kwh: float
    load_kwh: float  # verwacht huisverbruik (zonder deze lading)
    t_out: float
    forecast: bool = False  # prijs is een voorspelling

    @property
    def surplus_kwh(self) -> float:
        return max(0.0, self.pv_kwh - self.load_kwh)


@dataclass
class DhwParams:
    heat_kwh: float = 4.0  # warmte per volle lading (vat ~42 -> 50 °C plus verlies onderweg)
    block_hours: int = 2
    cop_a: float = 2.3  # zelfde vuistregel als de automatisering: 2,3 + 0,05 x T
    cop_b: float = 0.05
    cop_min: float = 1.8
    cop_max: float = 3.5
    normal_target: float = 50.0
    buffer_target: float = 55.0
    solar_buffer_share: float = 0.8  # zonbuffer als de zon minstens zoveel van de stroom dekt
    earliest_hour: int = 0  # blok mag beginnen vanaf dit uur van de dag
    latest_end_hour: int = 24  # en moet klaar zijn voor dit uur
    element_kw: float = 1.5

    def cop(self, t_out: float) -> float:
        return max(self.cop_min, min(self.cop_max, self.cop_a + self.cop_b * t_out))


@dataclass
class DhwBlock:
    start: datetime
    hours: int
    cost_eur: float
    elec_kwh: float
    solar_kwh: float
    heat_kwh: float
    forecast: bool = False

    @property
    def end(self) -> datetime:
        return self.start + timedelta(hours=self.hours)

    @property
    def solar_share(self) -> float:
        return self.solar_kwh / self.elec_kwh if self.elec_kwh > 0 else 0.0

    @property
    def ct_per_kwh_heat(self) -> float:
        return 100.0 * self.cost_eur / self.heat_kwh if self.heat_kwh > 0 else 0.0

    def as_dict(self, tz: tzinfo | None = None) -> dict[str, Any]:
        return {
            "start": self.start.astimezone(tz).isoformat() if tz else self.start.isoformat(),
            "eind": self.end.astimezone(tz).isoformat() if tz else self.end.isoformat(),
            "kosten_eur": round(self.cost_eur, 3),
            "ct_per_kwh_warmte": round(self.ct_per_kwh_heat, 1),
            "stroom_kwh": round(self.elec_kwh, 2),
            "zon_kwh": round(self.solar_kwh, 2),
            "zon_deel": round(self.solar_share, 2),
            "voorspelde_prijs": self.forecast,
        }


@dataclass
class DhwDayPlan:
    day: date
    best: DhwBlock
    best_grid: DhwBlock | None  # goedkoopste blok zonder (noemenswaardige) zon, ter vergelijking
    target: float
    element_hours: list[datetime] = field(default_factory=list)

    @property
    def on_solar(self) -> bool:
        return self.best.solar_share >= 0.5


def block_cost(hours: list[DhwHour], params: DhwParams) -> DhwBlock | None:
    """Kosten van één lading verspreid over deze opeenvolgende uren."""
    if not hours:
        return None
    heat_per_hour = params.heat_kwh / len(hours)
    cost = elec = solar = 0.0
    for h in hours:
        e = heat_per_hour / params.cop(h.t_out)
        own = min(e, h.surplus_kwh)
        cost += own * h.sell + (e - own) * h.buy
        elec += e
        solar += own
    return DhwBlock(
        start=hours[0].start,
        hours=len(hours),
        cost_eur=cost,
        elec_kwh=elec,
        solar_kwh=solar,
        heat_kwh=params.heat_kwh,
        forecast=any(h.forecast for h in hours),
    )


def _candidates(day_hours: list[DhwHour], params: DhwParams, tz: tzinfo | None) -> list[DhwBlock]:
    out: list[DhwBlock] = []
    n = params.block_hours
    for i in range(len(day_hours) - n + 1):
        run = day_hours[i : i + n]
        if any(run[k + 1].start - run[k].start != timedelta(hours=1) for k in range(n - 1)):
            continue
        first = run[0].start.astimezone(tz) if tz else run[0].start
        if first.hour < params.earliest_hour or first.hour + n > params.latest_end_hour:
            continue
        block = block_cost(run, params)
        if block is not None:
            out.append(block)
    return out


def plan_days(hours: list[DhwHour], params: DhwParams, tz: tzinfo | None = None) -> list[DhwDayPlan]:
    """Per kalenderdag het goedkoopste blok, met zonbuffer- en elementadvies."""
    by_day: dict[date, list[DhwHour]] = {}
    for h in sorted(hours, key=lambda x: x.start):
        local = h.start.astimezone(tz) if tz else h.start
        by_day.setdefault(local.date(), []).append(h)
    plans: list[DhwDayPlan] = []
    for day, day_hours in sorted(by_day.items()):
        cands = _candidates(day_hours, params, tz)
        if not cands:
            continue
        best = min(cands, key=lambda b: b.cost_eur)
        grid = [b for b in cands if b.solar_share < 0.1]
        best_grid = min(grid, key=lambda b: b.cost_eur) if grid else None
        target = (
            params.buffer_target if best.solar_share >= params.solar_buffer_share else params.normal_target
        )
        # Warmte uit de warmtepomp zonder zon: de maat voor het element.
        ref = best_grid if best_grid is not None else best
        heat_cost = ref.cost_eur / ref.heat_kwh if ref.heat_kwh > 0 else 0.0
        elem: list[datetime] = []
        if target == params.buffer_target:
            for h in day_hours:
                if h.start < best.end:
                    continue  # eerst de warmtepomp tot 55, daarna pas het element
                if h.surplus_kwh >= params.element_kw and h.sell < heat_cost:
                    elem.append(h.start)
        plans.append(DhwDayPlan(day=day, best=best, best_grid=best_grid, target=target, element_hours=elem))
    return plans


def summary(
    plans: list[DhwDayPlan],
    tz: tzinfo | None,
    current_choice: DhwBlock | None = None,
) -> dict[str, Any]:
    """Advies en attributen voor de sensor."""
    if not plans:
        return {"advies": "geen plan", "reden": "geen prijzen, zon of weer"}
    first = plans[0]
    best = first.best
    start = best.start.astimezone(tz) if tz else best.start
    end = best.end.astimezone(tz) if tz else best.end
    bron = "zon" if best.solar_share >= 0.8 else "deels zon" if best.solar_share >= 0.2 else "net"
    reden = (
        f"{start:%H:%M}-{end:%H:%M}: {best.ct_per_kwh_heat:.1f} ct per kWh warmte, "
        f"{round(best.solar_share * 100)}% uit eigen zon"
    )
    if first.best_grid is not None and first.best_grid is not best:
        g = first.best_grid
        gs = g.start.astimezone(tz) if tz else g.start
        reden += f"; zonder zon {gs:%H:%M} voor {g.ct_per_kwh_heat:.1f} ct"
    info: dict[str, Any] = {
        "advies": f"{start:%H:%M}-{end:%H:%M} {bron}",
        "reden": reden,
        "doel_temperatuur": first.target,
        "zonbuffer": first.target > 50.0,
        "dagen": [
            {
                "dag": p.day.isoformat(),
                "blok": p.best.as_dict(tz),
                "zonder_zon": p.best_grid.as_dict(tz) if p.best_grid else None,
                "doel_temperatuur": p.target,
                "element_uren": [(h.astimezone(tz) if tz else h).strftime("%H:%M") for h in p.element_hours],
            }
            for p in plans
        ],
    }
    if current_choice is not None:
        # Schaduwvergelijking met de blokkeuze van de automatisering voor dezelfde dag.
        cur_day = (current_choice.start.astimezone(tz) if tz else current_choice.start).date()
        same = next((p for p in plans if p.day == cur_day), None)
        info["huidige_keuze"] = current_choice.as_dict(tz)
        if same is not None:
            info["verschil_eur"] = round(current_choice.cost_eur - same.best.cost_eur, 3)
    return info
