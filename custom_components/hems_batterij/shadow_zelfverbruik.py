"""Schaduw-zelfverbruik: wat een gewone zelfverbruik-regeling met de batterij had gedaan.

Zodra HEMS de batterijen echt aanstuurt, houden we op papier bij wat dezelfde
batterijen hadden gedaan met alleen simpel zelfverbruik: overschot opslaan, tekort
uit de batterij, nooit uit het net laden of verkopen. Zo is te zien wat het plannen
van HEMS bovenop gewoon zelfverbruik oplevert. (Voorheen speelde dit HBC na; HEMS
draait sinds v0.9.0 zonder HBC.)

Geen Home Assistant-imports, zodat dit los te testen is.
"""

from __future__ import annotations

from .controller import BatteryState, ControllerSettings, allocate


def self_consumption_total_w(residual_w: float, batteries: list[BatteryState]) -> float:
    """Gewenst totaalvermogen bij simpel zelfverbruik (+ = ontladen).

    residual_w: wat het huis zonder de batterijen van het net vraagt
    (+ = afname, - = overschot).
    """
    can_dis = sum(b.max_discharge_w for b in batteries if b.can_discharge())
    can_chg = sum(b.max_charge_w for b in batteries if b.can_charge())
    return max(-can_chg, min(can_dis, residual_w))


def self_consumption_step(
    residual_w: float,
    batteries: list[BatteryState],
    settings: ControllerSettings,
) -> dict[str, float]:
    """Vermogen per schaduwbatterij bij simpel zelfverbruik."""
    return allocate(self_consumption_total_w(residual_w, batteries), batteries, settings)
