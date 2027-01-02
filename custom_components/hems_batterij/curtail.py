"""Zonnepanelen dimmen (Enphase) als terugleveren geld kost.

Marco (2 jan 2027): bij een negatieve terugleverprijs niets terugleveren, alles zelf
gebruiken en het overschot wegdimmen. Voorwaarden: eerst moeten de batterijen vol zijn
(of al op hun maximum laden) en het huisverbruik moet gedekt blijven.

Hoe: HEMS zet via de Envoy een productielimiet (DPEL, modus Production) en regelt die
zelf bij op de P1-meter. Doel is een kleine teruglevering (standaard 50 W): zo komt het
huis nooit stroom tekort, een batterij met ruimte pakt dat restje vanzelf op (en de
limiet loopt dan mee omhoog), en de batterijen gaan niet ontladen om de limiet te vullen.
De Envoy-CT's zelf worden niet gebruikt; die kloppen bij Marco niet goed.

Geen Home Assistant-imports, zodat dit los te testen is. Tekens: P1 + = afname,
- = teruglevering; batterijvermogen + = ontladen, - = laden.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from .controller import BatteryState


@dataclass(frozen=True)
class CurtailSettings:
    target_export_w: float = 50.0  # zoveel teruglevering laten staan tijdens dimmen
    start_export_w: float = 150.0  # pas beginnen boven deze teruglevering
    start_after_s: float = 60.0  # ... die zo lang aanhoudt
    load_wait_s: float = 480.0  # kan de boiler het overschot nog opnemen: zo lang wachten
    full_margin_pct: float = 1.0  # binnen zoveel procent van de laadgrens telt als vol
    saturated_fraction: float = 0.9  # laden boven dit deel van het maximum telt als vol
    min_step_w: float = 50.0  # limiet pas aanpassen bij zoveel verschil
    min_interval_s: float = 30.0  # niet vaker een nieuwe limiet sturen
    release_after_s: float = 300.0  # zo lang limiet op maximum: dimmen stoppen
    rounding_w: float = 10.0
    headroom_w: float = 300.0  # limiet hooguit zoveel boven de huidige opwek
    # Omgekeerd vrijgeven: zolang een tweede dimmer (DS3) nog gedimd staat, Enphase niet verhogen,
    # behalve als het huis te veel van het net moet halen of het te lang duurt.
    hold_import_w: float = 300.0
    hold_max_s: float = 900.0


@dataclass(frozen=True)
class CurtailDecision:
    active: bool
    limit_w: float | None  # None = geen begrenzing
    send: bool  # moet er nu een opdracht naar de Envoy?
    reason: str


def batteries_full(batteries: list[BatteryState], settings: CurtailSettings) -> bool:
    """Kunnen de batterijen niets meer opnemen? Een onbruikbare batterij telt als vol."""
    for b in batteries:
        if not b.usable:
            continue
        if b.soc_pct is not None and b.soc_pct >= b.soc_max_pct - settings.full_margin_pct:
            continue
        charging = -(b.ac_power_w or 0.0)
        if b.max_charge_w > 0 and charging >= settings.saturated_fraction * b.max_charge_w:
            continue
        return False
    return True


class CurtailController:
    """Beslist per regelronde of en hoe ver de Enphase-panelen gedimd worden."""

    def __init__(self, settings: CurtailSettings | None = None) -> None:
        self.settings = settings or CurtailSettings()
        self.active = False
        self.limit_w: float | None = None
        self.reason = "uit"
        self._last_sent: datetime | None = None
        self._export_since: datetime | None = None
        self._at_max_since: datetime | None = None
        self._hold_since: datetime | None = None
        self._binding = True

    def as_dict(self) -> dict:
        return {
            "actief": self.active,
            "limiet_w": self.limit_w,
            "reden": self.reason,
            "laatste_opdracht": self._last_sent.isoformat() if self._last_sent else None,
        }

    def _stop(self, now: datetime, reason: str) -> CurtailDecision:
        was_active = self.active
        self.active = False
        self.limit_w = None
        self.reason = reason
        self._export_since = None
        self._at_max_since = None
        self._hold_since = None
        if was_active:
            self._last_sent = now
        return CurtailDecision(False, None, was_active, reason)

    def _limit(self, pv_w: float, export_w: float, max_w: float) -> float:
        """Nieuwe limiet. Bijregelen vanaf de vorige limiet (niet vanaf de meting), zodat
        een verschil tussen de Envoy-meting en de HomeWizard-meter vanzelf wegregelt.
        Nooit ver boven wat er nu wordt opgewekt, zodat de limiet niet wegloopt."""
        s = self.settings
        base = self.limit_w if self.limit_w is not None else pv_w
        raw = base - (export_w - s.target_export_w)
        # Begrenst de limiet nog iets? Niet als hij boven opwek + marge of het maximum uitkomt.
        self._binding = raw < min(max_w, pv_w + s.headroom_w)
        raw = min(raw, pv_w + s.headroom_w)
        raw = max(0.0, min(max_w, raw))
        return round(raw / s.rounding_w) * s.rounding_w

    def step(
        self,
        now: datetime,
        *,
        enabled: bool,
        sell_now: float | None,
        p1_w: float | None,
        pv_w: float | None,
        batteries: list[BatteryState],
        max_w: float,
        loads_waiting: bool = False,
        hold_raise: bool = False,
    ) -> CurtailDecision:
        s = self.settings
        if not enabled:
            return self._stop(now, "dimmen staat uit")
        if sell_now is None or p1_w is None or pv_w is None:
            return self._stop(now, "geen actuele prijs, P1- of zonmeting")
        if sell_now >= 0:
            return self._stop(now, f"terugleverprijs {sell_now * 100:.1f} ct, niet negatief")

        export_w = -p1_w
        if not self.active:
            if not batteries_full(batteries, s):
                self._export_since = None
                self.reason = "negatieve prijs, maar de batterijen kunnen nog laden"
                return CurtailDecision(False, None, False, self.reason)
            if export_w <= s.start_export_w:
                self._export_since = None
                self.reason = "negatieve prijs, batterijen vol, (bijna) geen teruglevering"
                return CurtailDecision(False, None, False, self.reason)
            if self._export_since is None:
                self._export_since = now
            wait_s = max(s.start_after_s, s.load_wait_s) if loads_waiting else s.start_after_s
            if (now - self._export_since).total_seconds() < wait_s:
                self.reason = (
                    "negatieve prijs, batterijen vol: eerst de boiler het overschot laten opnemen"
                    if loads_waiting
                    else "negatieve prijs, batterijen vol: teruglevering nog even aanzien"
                )
                return CurtailDecision(False, None, False, self.reason)
            self.active = True
            self.limit_w = self._limit(pv_w, export_w, max_w)
            self._last_sent = now
            self._at_max_since = None
            self.reason = (
                f"dimmen: terugleverprijs {sell_now * 100:.1f} ct, batterijen vol, "
                f"{export_w:.0f} W teruglevering"
            )
            return CurtailDecision(True, self.limit_w, True, self.reason)

        new = self._limit(pv_w, export_w, max_w)
        if self.limit_w is not None and new > self.limit_w and hold_raise:
            if self._hold_since is None:
                self._hold_since = now
            held_s = (now - self._hold_since).total_seconds()
            if -export_w <= s.hold_import_w and held_s < s.hold_max_s:
                self.reason = f"dimmen: limiet {self.limit_w:.0f} W vast, eerst de DS3 omhoog"
                return CurtailDecision(True, self.limit_w, False, self.reason)
        else:
            self._hold_since = None
        if not self._binding:
            if self._at_max_since is None:
                self._at_max_since = now
            if (now - self._at_max_since).total_seconds() >= s.release_after_s:
                return self._stop(now, "dimmen niet meer nodig: alles wordt verbruikt of opgeslagen")
        else:
            self._at_max_since = None
        self.reason = f"dimmen: limiet {new:.0f} W, terugleverprijs {sell_now * 100:.1f} ct"
        due = self._last_sent is None or (now - self._last_sent).total_seconds() >= s.min_interval_s
        if due and (self.limit_w is None or abs(new - self.limit_w) >= s.min_step_w):
            self.limit_w = new
            self._last_sent = now
            return CurtailDecision(True, new, True, self.reason)
        return CurtailDecision(True, self.limit_w, False, self.reason)
