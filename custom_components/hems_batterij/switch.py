"""Schakelaar "HEMS stuurt": de enige knop waarmee HEMS echt gaat aansturen.

Staat standaard uit. Aan betekent: de batterijen die in de opties als "door HEMS
gestuurd" staan, volgen HEMS. Uit zetten zet die batterijen meteen stil, zodat
een handmatige knop of terugval-automatisering ze kan overnemen. De stand blijft
bewaard over een herstart heen.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import HemsConfigEntry
from .coordinator import HemsCoordinator
from .sensor import device_info


async def async_setup_entry(
    hass: HomeAssistant, entry: HemsConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    entities: list[SwitchEntity] = [
        HemsControlSwitch(coordinator),
        HemsForceChargeSwitch(coordinator),
        HemsCurtailSwitch(coordinator),
    ]
    if getattr(coordinator, "room_influence", None) is not None:
        entities.append(HemsRoomInfluenceAutoSwitch(coordinator))
    async_add_entities(entities)


class HemsControlSwitch(CoordinatorEntity[HemsCoordinator], SwitchEntity, RestoreEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "sturing"

    def __init__(self, coordinator: HemsCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.entry.entry_id}_sturing"
        self._attr_device_info = device_info(coordinator)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None and last.state == STATE_ON:
            # Alleen de stand terugzetten; de eerste regelronde volgt bij het opstarten.
            self.coordinator.control_enabled = True

    @property
    def is_on(self) -> bool:
        return self.coordinator.control_enabled

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "gestuurde_batterijen": self.coordinator.controlled_prefixes,
            "actief": self.coordinator.control_active,
        }

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_control(True)
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_control(False)
        self.async_write_ha_state()


class HemsForceChargeSwitch(CoordinatorEntity[HemsCoordinator], SwitchEntity):
    """Knop "Nu laden": de gestuurde batterijen vol vermogen laden, ook uit het net.

    Gaat vanzelf uit zodra het doel (getal "Nu laden tot") bereikt is; daarna volgt
    HEMS weer het plan. Blijft bewust niet bewaard over een herstart.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "nu_laden"
    _attr_icon = "mdi:battery-charging-high"

    def __init__(self, coordinator: HemsCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.entry.entry_id}_nu_laden"
        self._attr_device_info = device_info(coordinator)

    @property
    def is_on(self) -> bool:
        return self.coordinator.force_charge

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"laden_tot_pct": self.coordinator.force_charge_target_pct}

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_force_charge(True)
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_force_charge(False)
        self.async_write_ha_state()


class HemsRoomInfluenceAutoSwitch(CoordinatorEntity[HemsCoordinator], SwitchEntity, RestoreEntity):
    """Schakelaar "Ruimte-invloed automatisch": HEMS zet Actief/Uitgebreid zelf via ebusd.

    Staat standaard uit; dan geeft HEMS alleen advies en een melding. De stand blijft
    bewaard over een herstart heen.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "ruimte_invloed_automatisch"
    _attr_icon = "mdi:home-thermometer"

    def __init__(self, coordinator: HemsCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.entry.entry_id}_ruimte_invloed_automatisch"
        self._attr_device_info = device_info(coordinator)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None and last.state == STATE_ON:
            self.coordinator.room_influence.auto_enabled = True

    @property
    def is_on(self) -> bool:
        return self.coordinator.room_influence.auto_enabled

    async def async_turn_on(self, **kwargs: Any) -> None:
        self.coordinator.room_influence.auto_enabled = True
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        self.coordinator.room_influence.auto_enabled = False
        self.async_write_ha_state()


class HemsCurtailSwitch(CoordinatorEntity[HemsCoordinator], SwitchEntity, RestoreEntity):
    """Schakelaar "Zonnepanelen dimmen": Enphase dimmen als terugleveren geld kost.

    Alleen bij een negatieve terugleverprijs, als de batterijen vol zijn, en altijd met een
    klein restje teruglevering zodat het huis gedekt blijft (zie curtail.py). Staat standaard
    uit; de stand blijft bewaard over een herstart heen.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "pv_dimmen"
    _attr_icon = "mdi:solar-power-variant-outline"

    def __init__(self, coordinator: HemsCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.entry.entry_id}_pv_dimmen"
        self._attr_device_info = device_info(coordinator)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None and last.state == STATE_ON:
            self.coordinator.curtail_enabled = True

    @property
    def is_on(self) -> bool:
        return self.coordinator.curtail_enabled

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return dict(self.coordinator.data.curtail) if self.coordinator.data else {}

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_curtail(True)
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_curtail(False)
        self.async_write_ha_state()
