"""Storingsbewaking warmtepomp: alleen melden als er echt iets mis lijkt (Marco 27-12-2026).

Marco wil geen melding over een halve graad te warm of te koud (zon of kachel doen dat ook),
maar wel als de warmtepomp onverwacht veel verbruikt of niet aangaat terwijl dat wel moet,
bijvoorbeeld door een stroomuitval of een fout in de aansturing. Bewust stilstaan (Uitgebreid
zonder warmtevraag, gevraagde aanvoer 0) is geen storing; warm water maken en ontdooien ook niet.

Grenzen getoetst op 17-27 dec 2026 (uurgemiddelden): met warmtevraag (gevraagde aanvoer 25 of
meer) verbruikte de pomp elk uur minstens ~175 W, zonder warmtevraag 5-9 W stand-by. Het
hoogste momentvermogen in een maand was 2,98 kW (warm water). Daarop:

- gaat_niet_aan: 90 minuten warmtevraag (gevraagde aanvoer >= 20 °C) en de pomp < 50 W;
- geen_gegevens: 1 uur lang geen vermogen van de kWh-meter of geen gegevens van ebusd;
- hoog_vermogen: twee kwartieren achter elkaar boven 3,3 kW (meer dan de pomp normaal kan);
- verwarmt_warme_kamer: 3 uur verwarmen (>= 300 W met warmtevraag) terwijl de kamer al 1,5
  graad boven het setpoint zit, zonder kachel of zon.

Puur Python (geen Home Assistant-imports), zodat dit los te testen is.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

DEMAND_C = 20.0
OFF_W = 50.0
OFF_QUARTERS = 6  # 90 minuten
MISSING_QUARTERS = 4  # 1 uur
HIGH_W = 3300.0
HIGH_QUARTERS = 2
WARM_MARGIN = 1.5
WARM_HEAT_W = 300.0
WARM_QUARTERS = 12  # 3 uur
MAX_AGE = timedelta(minutes=40)  # laatste meetregel moet vers zijn (HA draaide)

COLUMNS = ["aanvoer_gewenst_c", "wp_vermogen_w"]

TEXT = {
    "gaat_niet_aan": "de warmtepomp gaat niet aan terwijl de VRC warmte vraagt",
    "geen_gegevens": "geen gegevens van de warmtepomp (stroom, kWh-meter of ebusd?)",
    "hoog_vermogen": "de warmtepomp verbruikt ongewoon veel (boven 3,3 kW)",
    "verwarmt_warme_kamer": "de warmtepomp blijft verwarmen terwijl de kamer al ruim te warm is",
}


@dataclass(frozen=True)
class Sample:
    t: datetime
    demand_c: float | None  # gevraagde aanvoer (ebusd); None = geen gegevens
    wp_w: float | None  # elektrisch vermogen (kWh-meter); None = geen gegevens
    room: float | None = None
    setpoint: float | None = None
    excused: bool = False  # kachel, nalooptijd kachel of zon


def _num(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _trailing(samples: Sequence[Sample], test) -> list[Sample]:
    run: list[Sample] = []
    for s in reversed(samples):
        if not test(s):
            break
        run.append(s)
    return list(reversed(run))


def faults(samples: Sequence[Sample], now: datetime) -> list[dict[str, Any]]:
    """Storingen die nu gaande zijn (achteraan de reeks), oudste kwartier eerst."""
    if not samples or now - samples[-1].t > MAX_AGE:
        return []  # HA of de meetlogger draaide niet: daar zeggen deze regels niets over
    rules = (
        (
            "gaat_niet_aan",
            OFF_QUARTERS,
            lambda s: (
                s.demand_c is not None and s.demand_c >= DEMAND_C and s.wp_w is not None and s.wp_w < OFF_W
            ),
        ),
        ("geen_gegevens", MISSING_QUARTERS, lambda s: s.wp_w is None or s.demand_c is None),
        ("hoog_vermogen", HIGH_QUARTERS, lambda s: s.wp_w is not None and s.wp_w > HIGH_W),
        (
            "verwarmt_warme_kamer",
            WARM_QUARTERS,
            lambda s: (
                not s.excused
                and s.room is not None
                and s.setpoint is not None
                and s.room >= s.setpoint + WARM_MARGIN
                and s.demand_c is not None
                and s.demand_c >= DEMAND_C
                and s.wp_w is not None
                and s.wp_w >= WARM_HEAT_W
            ),
        ),
    )
    out: list[dict[str, Any]] = []
    for kind, need, test in rules:
        run = _trailing(samples, test)
        if len(run) >= need:
            out.append(
                {
                    "soort": kind,
                    "sinds": run[0].t.isoformat(timespec="minutes"),
                    "uren": len(run) / 4,
                    "tekst": TEXT[kind],
                }
            )
    return out
