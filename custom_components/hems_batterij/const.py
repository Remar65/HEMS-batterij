"""Constanten voor HEMS Batterij."""

from __future__ import annotations

DOMAIN = "hems_batterij"
NAME = "HEMS Batterij"

# Standaard kijkt de integratie alleen mee. Aansturen gebeurt pas als in de opties
# batterijen zijn aangewezen ("controlled_batteries") én de schakelaar "HEMS stuurt"
# aan staat. Alleen actuator.py roept services aan (zie tests/test_no_writes.py).

# Configuratie (config flow)
CONF_P1_POWER = "p1_power"
CONF_PV_POWER = "pv_power"
CONF_PV_INVERTED = "pv_inverted"
CONF_PRICE_SENSOR = "price_sensor"
CONF_SOLCAST_TODAY = "solcast_today"
CONF_SOLCAST_TOMORROW = "solcast_tomorrow"
CONF_BATTERIES = "batteries"

# Opties
CONF_WEAR_ENTITY = "wear_entity"
CONF_WEAR_CT = "wear_ct"
CONF_DEFAULT_EFFICIENCY = "default_efficiency"
CONF_NETTING_END = "netting_end"
CONF_NETTING_ACTIVE = "netting_full_value"
CONF_DEFAULT_LOAD_W = "default_load_w"
CONF_SOLCAST_FIELD = "solcast_field"
CONF_SOLCAST_FACTOR = "solcast_factor"
CONF_PV_HOUR_CORRECTION = "pv_hour_correction"
CONF_PV_SOURCE = "pv_source"
CONF_HELIOS_ENTITIES = "helios_entities"
CONF_CONTROLLED = "controlled_batteries"

PV_SOURCE_HELIOS = "helios"
PV_SOURCE_SOLCAST = "solcast"
CONF_SOLAR_FIRST_CT = "solar_first_ct"
CONF_TRADE_MARGIN_CT = "trade_margin_ct"
CONF_INVESTMENT_EUR = "investment_eur"
CONF_FEED_IN_COST_CT = "feed_in_cost_ct"
CONF_PRICE_FORECAST = "price_forecast"
CONF_PRICE_FORECAST_URL = "price_forecast_url"
CONF_PRICE_FORECAST_JEROEN = "price_forecast_jeroen"
CONF_HEAT_FORECAST = "heat_forecast"
CONF_HEAT_POWER = "heat_power"
CONF_DHW_POWER = "dhw_power"
CONF_DHW_RESERVE = "dhw_reserve"
CONF_HEAT_LEARNING = "heat_learning"
CONF_LEARN_OUTDOOR = "learn_outdoor"
CONF_LEARN_ROOM = "learn_room"
CONF_LEARN_VRC_ROOM = "learn_vrc_room"
CONF_LEARN_KITCHEN = "learn_kitchen"
CONF_LEARN_YIELD = "learn_yield"
CONF_LEARN_STATUS = "learn_status"
CONF_LEARN_TANK = "learn_tank"
CONF_LEARN_FLOOR_MODE = "learn_floor_mode"
CONF_LEARN_LEAD = "learn_lead"
CONF_LEARN_WEATHER = "learn_weather"
CONF_LEARN_DHW_DEFROST = "learn_dhw_defrost"
CONF_LEARN_UP1 = "learn_up1"
CONF_LEARN_UP2 = "learn_up2"
CONF_LEARN_HUMIDITY = "learn_humidity"
CONF_HEAT_PLAN = "heat_plan"
CONF_HEAT_PLAN_CLIMATE = "heat_plan_climate"
CONF_HEAT_PLAN_WIND = "heat_plan_wind_factor"
CONF_DHW_PLAN = "dhw_plan"
CONF_DHW_PLAN_CURRENT = "dhw_plan_current_block"
# Zonnepanelen dimmen (Enphase, via de Envoy-installateursintegratie) als terugleveren geld kost.
CONF_CURTAIL_PV_POWER = "curtail_pv_power"
CONF_CURTAIL_MAX_W = "curtail_max_w"
CONF_CURTAIL_DPEL_SWITCH = "curtail_dpel_switch"
# Boiler die PV-overschot opneemt (eigen HA-automation): eerst die kans geven, dan pas dimmen.
CONF_CURTAIL_BOILER_SWITCH = "curtail_boiler_switch"
CONF_CURTAIL_BOILER_TEMP = "curtail_boiler_temp"
CONF_CURTAIL_BOILER_TARGET = "curtail_boiler_target"
# Tweede dimmer (APsystems DS3, eigen HA-automation, in %): Enphase pas verhogen als die weer vol open staat.
CONF_CURTAIL_SECOND_LIMIT = "curtail_second_limit"

DEFAULTS = {
    CONF_P1_POWER: "sensor.p1_meter_power",
    CONF_PV_POWER: ["sensor.kwh_meter_power", "sensor.kwh_meter_power_2"],
    CONF_PV_INVERTED: True,
    CONF_PRICE_SENSOR: "sensor.zonneplan_current_quarter_hourly_electricity_tariff",
    CONF_SOLCAST_TODAY: "sensor.solcast_pv_forecast_voorspelling_vandaag",
    CONF_SOLCAST_TOMORROW: "sensor.solcast_pv_forecast_voorspelling_morgen",
    CONF_BATTERIES: "marstek_m1, marstek_m2",
    CONF_WEAR_ENTITY: "input_number.batterij_slijtagekosten",
    CONF_WEAR_CT: 4.7,
    CONF_DEFAULT_EFFICIENCY: 0.806,
    CONF_NETTING_END: "2027-01-01",
    CONF_NETTING_ACTIVE: True,
    CONF_DEFAULT_LOAD_W: 400,
    CONF_SOLCAST_FIELD: "pv_estimate",
    # Solcast zat 20 okt - 4 nov 2026 gemiddeld ~30% te hoog, ook met schaduwcorrectie;
    # x0,7 bracht de dagfout van 2,7 naar 1,5 kWh (Helios 2,0).
    CONF_SOLCAST_FACTOR: 0.7,
    # Zonverwachting: eerst Helios (6-13 okt 2026 dichterbij), maar 20 okt - 9 nov zat
    # Solcast met correctie per uur dichter bij de werkelijke opbrengst (uurfout 0,20 tegen
    # 0,28 kWh). Sinds v0.4.5 Solcast als hoofdbron (Marco, 10 nov 2026), Helios terugval.
    CONF_PV_SOURCE: PV_SOURCE_SOLCAST,
    # Per uur van de dag leren hoe ver de zonverwachting naast de echte opbrengst zit
    # (bomenschaduw 's middags, lager wordende zon); zie pv_correction.py.
    CONF_PV_HOUR_CORRECTION: True,
    CONF_HELIOS_ENTITIES: [
        "sensor.helios_apsystems_aiko_power_now",
        "sensor.helios_enphase_jinko_power_now",
    ],
    # Rangorde (Marco, 3 okt 2026): zon zelf gebruiken > batterij voor eigen huis > handel.
    CONF_SOLAR_FIRST_CT: 10.0,
    CONF_TRADE_MARGIN_CT: 3.0,
    # Aanschaf M1 (€1450) + M2 (€1175), voor de terugverdientijd.
    CONF_INVESTMENT_EUR: 2625.0,
    # Terugleverkosten per kWh na de saldering (nu nog onbekend, dus 0).
    CONF_FEED_IN_COST_CT: 0.0,
    # Prijsvoorspelling voor de dagen na de bekende Zonneplan-prijzen (Marco, 24 okt 2026:
    # "jeroen.nl + leren"). jeroen.nl eerst; lukt dat niet, dan EpexPredictor (de URL).
    CONF_PRICE_FORECAST: True,
    CONF_PRICE_FORECAST_JEROEN: True,
    # Stroom voor verwarming apart voorspellen uit de weersverwachting (Marco, 24 okt 2026).
    # Het vermogen is de template-sensor "WP-vermogen terwijl circuit 0 HEATING is".
    CONF_HEAT_FORECAST: True,
    CONF_HEAT_POWER: "sensor.warmtepomp_vermogen_verwarming",
    CONF_DHW_POWER: "sensor.warmtepomp_vermogen_warm_water",
    CONF_DHW_RESERVE: True,
    # Zelflerend warmtemodel, alleen meekijken (Marco koos "In HEMS", 14 nov 2026).
    CONF_HEAT_LEARNING: True,
    CONF_LEARN_OUTDOOR: "sensor.buitentemperatuur_gemiddeld",
    CONF_LEARN_ROOM: "sensor.meter_pro_co2_203d_temperatuur",
    CONF_LEARN_VRC_ROOM: "sensor.my_home_zone_wonen_circuit_0_current_temperature",
    CONF_LEARN_KITCHEN: "sensor.keuken_temperatuur",
    CONF_LEARN_YIELD: "sensor.heating_ebusd_hmu_currentyieldpower",
    CONF_LEARN_STATUS: "sensor.heating_ebusd_hmu_rundatastatuscode",
    CONF_LEARN_TANK: "sensor.heating_ebusd_basv2_hwcstoragetemp",
    CONF_LEARN_FLOOR_MODE: "input_select.vloerbuffer_modus",
    CONF_LEARN_LEAD: "input_number.vloerbuffer_voorsprong_naverwarming",
    CONF_LEARN_WEATHER: "weather.forecast_thuis",
    CONF_LEARN_DHW_DEFROST: "input_number.warm_water_ontdooicorrectie",
    CONF_LEARN_UP1: "sensor.sonoff_snzb_02d_temperatuur",  # werkkamer
    CONF_LEARN_UP2: "sensor.sonoff_snzb_02d_temperatuur_2",  # slaapkamer
    # Gemeten buitenluchtvochtigheid (SwitchBot); zonder meting die van de weersentiteit.
    CONF_LEARN_HUMIDITY: "sensor.indoor_outdoor_meter_2066_luchtvochtigheid",
    # Warmteplanner: vooruit stoken rond dure uren (Marco koos "Planner in HEMS", 16 nov 2026).
    # Alleen een advies; de vloerbuffer-automatisering beslist of ze het volgt.
    CONF_HEAT_PLAN: True,
    CONF_HEAT_PLAN_CLIMATE: "climate.my_home_zone_wonen_circuit_0_climate",
    CONF_HEAT_PLAN_WIND: "input_number.vloerbuffer_windfactor",
    # Warmwaterplanner met eigen zon (Marco akkoord 24 dec 2026). Eerst alleen rekenen, naast
    # de automatisering die het blok kiest (input_datetime hieronder) om te vergelijken.
    CONF_DHW_PLAN: True,
    CONF_DHW_PLAN_CURRENT: "input_datetime.warm_water_blok_start",
    CONF_PRICE_FORECAST_URL: "https://epexpredictor.batzill.com/prices_short?region=NL&unit=EUR_PER_KWH&hours=168",
    # Batterijen die HEMS zelf aanstuurt (leeg = alleen meekijken). Marco, 17 okt 2026:
    # bijvoorbeeld eerst alleen de M2.
    CONF_CONTROLLED: [],
    # Dimmen (Marco, 2 jan 2027): alleen de Enphase-groep (8x IQ7+, ~2,4 kW AC) is te dimmen.
    # De HomeWizard-meter van die groep is de maat; de Envoy-CT's kloppen niet goed.
    CONF_CURTAIL_PV_POWER: "sensor.enphase_kwh_meter_productievermogen",
    CONF_CURTAIL_MAX_W: 2400.0,
    CONF_CURTAIL_DPEL_SWITCH: "switch.meterkast_envoy_122250012259_dpel",
    CONF_CURTAIL_BOILER_SWITCH: "switch.energy_socket",
    CONF_CURTAIL_BOILER_TEMP: "sensor.my_home_domestic_hot_water_0_tank_temperature",
    CONF_CURTAIL_BOILER_TARGET: "sensor.boiler_max_temperatuur_doel",
    CONF_CURTAIL_SECOND_LIMIT: "number.apsystems_ecu_power_limit",
}

# Entiteiten per Marstek (ESPHome LilyGo), afgeleid van het voorvoegsel, bijv. "marstek_m1".
BATTERY_ENTITY_PATTERNS = {
    "soc": "sensor.{p}_battery_state_of_charge",
    "ac_power": "sensor.{p}_ac_power",  # - = laden, + = ontladen
    "capacity": "sensor.{p}_battery_total_energy",
    "efficiency": "sensor.{p}_lifetime_round_trip_efficiency",
    "max_charge": "number.{p}_max_charge_power",
    "max_discharge": "number.{p}_max_discharge_power",
    "soc_min": "number.{p}_discharging_cutoff_capacity",
    "soc_max": "number.{p}_charging_cutoff_capacity",
    "inverter_state": "sensor.{p}_inverter_state",
    # Staat deze op "disable", dan negeert de batterij elke aansturing via Modbus.
    "rs485_mode": "select.{p}_rs485_control_mode",
}
RS485_DISABLED = "disable"

# Aansturing via Modbus (ESPHome LilyGo): richting + vermogen.
CONTROL_ENTITY_PATTERNS = {
    "mode": "select.{p}_forcible_charge_discharge",  # stop / charge / discharge
    "charge_w": "number.{p}_forcible_charge_power",
    "discharge_w": "number.{p}_forcible_discharge_power",
}
CONTROL_STOP = "stop"
CONTROL_CHARGE = "charge"
CONTROL_DISCHARGE = "discharge"
CONTROL_MIN_W = 50.0  # kleiner vermogen: batterij stilzetten
CONTROL_WRITE_DELTA_W = 50.0  # vermogen pas opnieuw sturen bij zoveel verschil
CONTROL_RESEND_SECONDS = 15.0  # zelfde waarde niet vaker opnieuw sturen dan dit

# ESPHome stuurt alleen wijzigingen door: een stilstaande batterij meldt geen nieuw
# AC-vermogen. Daarom telt een batterij als actueel zolang één van deze sensoren recent
# een waarde gaf (netspanning en -frequentie veranderen vrijwel continu).
BATTERY_HEARTBEAT_PATTERNS = (
    "sensor.{p}_ac_power",
    "sensor.{p}_ac_voltage",
    "sensor.{p}_ac_frequency",
    "sensor.{p}_battery_voltage",
)

# Binary sensors die betekenen dat een batterij niet gebruikt moet worden.
BATTERY_ALARM_SUFFIXES = {
    "bat_communication_failure": "communicatiefout batterij",
    "bms_protect": "BMS-beveiliging actief",
    "bat_overcurrent": "overstroom",
    "bat_overvoltage": "overspanning",
    "bat_undervoltage": "onderspanning",
    "overtemperature_limit": "te warm",
    "low_temperature_limit": "te koud",
    "grid_overvoltage": "netspanning te hoog",
    "grid_undervoltage": "netspanning te laag",
}

FAST_LOOP_SECONDS = 5
STALE_P1_SECONDS = 30
STALE_BATTERY_SECONDS = 120
PLAN_STEP_KWH = 0.1
# Rust na vol (balanceren, Marco 2-1-2027): zo lang blijven de batterijen stil op 100%.
REST_AFTER_FULL_HOURS = 3.0
FULL_TOLERANCE_KWH = 0.1  # samen binnen 0,1 kWh van vol telt als vol
FULL_RESET_KWH = 0.5  # pas weer 'niet vol' na zoveel zakken
PRICE_FORECAST_MAX_AGE_HOURS = 36  # oudere voorspelling niet meer gebruiken
PRICE_FORECAST_TIMEOUT_SECONDS = 20
# Publieke MCP-server van jeroen.nl: gratis voor eigen domotica, max 60 aanroepen per uur
# per IP-adres (https://jeroen.nl/api-voorwaarden). Wij vragen één keer per uur.
JEROEN_MCP_URL = "https://jeroen.nl/mcp"
# Uurtemperatuur (gisteren t/m 7 dagen vooruit) voor de locatie van Home Assistant.
# Gratis voor niet-commercieel gebruik; wij vragen één keer per uur.
OPEN_METEO_URL = (
    "https://api.open-meteo.com/v1/forecast?latitude={lat:.3f}&longitude={lon:.3f}"
    "&hourly=temperature_2m,wind_speed_10m,relative_humidity_2m"
    "&past_days=2&forecast_days=8&timezone=GMT&timeformat=unixtime"
)
DECISION_LOG_SIZE = 50

STORAGE_VERSION = 1
STORAGE_KEY = f"{DOMAIN}.load_profile"
