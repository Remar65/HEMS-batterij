"""Borging: alleen actuator.py (batterijen), vaillant_actuator.py (ruimte-invloed) en
pv_actuator.py (Enphase dimmen) sturen.

Deze test faalt zodra er buiten actuator.py code bijkomt die services aanroept of
states zet. Of er echt gestuurd wordt, hangt af van de opties en de schakelaar
"HEMS stuurt" (zie test_init.py).
"""

from pathlib import Path
import re

PACKAGE = Path(__file__).parent.parent / "custom_components" / "hems_batterij"
ALLOWED = {"actuator.py", "vaillant_actuator.py", "pv_actuator.py"}
# Leesaanroepen die wel mogen: ze geven alleen data terug en sturen niets aan.
READ_ONLY_CALLS = {"ruimte_invloed_ha.py": [r'"weather",\s*"get_forecasts"']}
FORBIDDEN = [
    r"async_call\(",
    r"call_service",
    r"services\.call",
    r"states\.async_set",
    r"states\.set\(",
]


def test_no_service_calls_outside_actuator():
    offenders = []
    for path in PACKAGE.rglob("*.py"):
        if path.name in ALLOWED:
            continue
        text = path.read_text(encoding="utf-8")
        for allowed in READ_ONLY_CALLS.get(path.name, []):
            # precies één aanroep, en die moet de leesdienst zijn
            assert len(re.findall(r"async_call\(", text)) == 1, path.name
            assert re.search(r"async_call\(\s*#[^\n]*\n\s*" + allowed, text), path.name
            text = re.sub(r"async_call\(", "", text, count=1)
        for pattern in FORBIDDEN:
            if re.search(pattern, text):
                offenders.append(f"{path.name}: {pattern}")
    assert offenders == []


def test_actuator_only_touches_marstek_control_entities():
    text = (PACKAGE / "actuator.py").read_text(encoding="utf-8")
    # Alleen select.select_option en number.set_value, niets anders.
    assert set(re.findall(r'"(select|number)", "(\w+)"', text)) == {
        ("select", "select_option"),
        ("number", "set_value"),
    }
    assert "states.async_set" not in text


def test_vaillant_actuator_only_publishes_room_influence():
    text = (PACKAGE / "vaillant_actuator.py").read_text(encoding="utf-8")
    # Alleen mqtt.publish, en alleen naar het bericht van de kamerbijschakeling.
    assert set(re.findall(r'async_call\(\s*"(\w+)", "(\w+)"', text)) == {("mqtt", "publish")}
    assert set(re.findall(r'f"\{TOPIC\}/(\w+)"', text)) == {"get", "set"}
    assert 'TOPIC = "ebusd/basv2/Hc1RoomTempModulation"' in text
    # Debiet verwarmingswater: alleen opvragen (get), nooit zetten.
    assert set(re.findall(r'f"\{FLOW_TOPIC\}/(\w+)"', text)) == {"get"}
    assert 'FLOW_TOPIC = "ebusd/hmu/BuildingCircuitFlow"' in text
    assert "states.async_set" not in text


def test_room_influence_auto_is_off_by_default():
    from custom_components.hems_batterij.ruimte_invloed_ha import RoomInfluence

    assert RoomInfluence(None, None).auto_enabled is False  # type: ignore[arg-type]


def test_control_is_off_by_default():
    from custom_components.hems_batterij.const import CONF_CONTROLLED, DEFAULTS

    assert DEFAULTS[CONF_CONTROLLED] == []


def test_pv_actuator_only_sets_or_clears_the_envoy_production_limit():
    text = (PACKAGE / "pv_actuator.py").read_text(encoding="utf-8")
    assert len(re.findall(r"async_call\(", text)) == 1
    assert 'DOMAIN = "enphase_envoy"' in text
    assert set(re.findall(r'service, data = "(\w+)"', text)) == {"enable_dpel", "disable_dpel"}
    assert "states.async_set" not in text
