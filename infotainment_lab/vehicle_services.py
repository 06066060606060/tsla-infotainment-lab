"""Local vehicle display model and deterministic preference reconciliation.

Only the desktop session's DataValue interfaces consume these values. The model
does not contain an ECU, radio, account, charging-station, or vehicle transport.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import math
import re

DOOR_FLAGS = ('DriverFront', 'PassengerFront', 'DriverRear', 'PassengerRear', 'TrunkFront', 'TrunkRear')
PARK_ZONES = (
    ('front_left', 'frontLeft', 'Front left'),
    ('front_left_middle', 'frontLeftMiddle', 'Front left center'),
    ('front_middle', 'frontMiddle', 'Front center'),
    ('front_right_middle', 'frontRightMiddle', 'Front right center'),
    ('front_right', 'frontRight', 'Front right'),
    ('rear_left', 'rearLeft', 'Rear left'),
    ('rear_left_middle', 'rearLeftMiddle', 'Rear left center'),
    ('rear_middle', 'rearMiddle', 'Rear center'),
    ('rear_right_middle', 'rearRightMiddle', 'Rear right center'),
    ('rear_right', 'rearRight', 'Rear right'),
)


def decode_door_mask(raw):
    """The native flag value reads back as names, including empty for zero."""
    if raw == '':
        return 0
    parts = str(raw).split('|')
    if any(name not in DOOR_FLAGS for name in parts):
        return None
    return sum(1 << DOOR_FLAGS.index(name) for name in set(parts))


@dataclass
class VehicleServices:
    climate_on: bool = True
    cabin_temp_c: float = 22
    outside_temp_c: float = 20
    driver_temp_c: float = 21
    passenger_temp_c: float = 21
    fan_speed: int = 1
    ac_on: bool = False
    rear_defrost: bool = False
    driver_door_open: bool = False
    passenger_door_open: bool = False
    rear_left_door_open: bool = False
    rear_right_door_open: bool = False
    front_trunk_open: bool = False
    rear_trunk_open: bool = False
    locked: bool = False
    alarm_armed: bool = False
    headlights: bool = False
    exterior_light_mode: str = 'Off'
    ambient_dark: bool = False
    high_beams: bool = False
    battery_percent: float = 50
    charge_limit_pct: float = 80
    charging: bool = False
    charge_power_kw: float = 7.2
    volume_pct: float = 40
    muted: bool = False
    latitude_deg: float | None = None
    longitude_deg: float | None = None
    heading_deg: float | None = None
    nav_destination: str = ""
    nav_distance_km: float = 0
    nav_eta_min: float = 0
    tire_fl_bar: float = 2.9
    tire_fr_bar: float = 2.9
    tire_rl_bar: float = 2.9
    tire_rr_bar: float = 2.9
    park_assist_simulation: bool = False
    park_assist_fault: bool = False
    park_front_left_cm: float = 250
    park_front_left_middle_cm: float = 250
    park_front_middle_cm: float = 250
    park_front_right_middle_cm: float = 250
    park_front_right_cm: float = 250
    park_rear_left_cm: float = 250
    park_rear_left_middle_cm: float = 250
    park_rear_middle_cm: float = 250
    park_rear_right_middle_cm: float = 250
    park_rear_right_cm: float = 250
    power_level: float = 0.0
    odometer_km: float = 10000
    developer_mode: bool = False
    service_mode: bool = False
    factory_mode: bool = False
    transport_mode: bool = False
    showroom_mode: bool = False
    dyno_mode: bool = False
    fsd_ui_simulation: bool = False


    @classmethod
    def from_saved(cls, value: dict) -> "VehicleServices":
        """Read older session state without accepting obsolete API commands."""
        if isinstance(value, dict) and 'route_following' in value:
            # Older sessions stored this flag here; this service model has no
            # route controller. Preserve every supported setting during migration.
            if type(value['route_following']) is not bool:
                raise ValueError("Saved route_following must be true or false.")
            value = {key: item for key, item in value.items() if key != 'route_following'}
        return cls.parse(value)

    @classmethod
    def parse(cls, value: dict) -> "VehicleServices":
        if not isinstance(value, dict):
            raise ValueError("Vehicle services must be an object.")
        unknown = set(value) - set(FIELD_SPECS)
        if unknown:
            raise ValueError("Unknown vehicle service field: " + ", ".join(sorted(map(str, unknown))) + ".")
        value = dict(value)
        if 'exterior_light_mode' not in value:
            value['exterior_light_mode'] = 'On' if value.get('headlights') is True else 'Off'
        result = cls(**value)
        for name, spec in FIELD_SPECS.items():
            raw = getattr(result, name)
            if raw is None and spec.get("nullable"):
                continue
            if spec["type"] == "bool":
                if type(raw) is not bool:
                    raise ValueError(f"{name} must be true or false.")
            elif spec["type"] == "str":
                if not isinstance(raw, str) or len(raw) > 160 or any(ord(c) < 32 for c in raw):
                    raise ValueError(f"{name} must be a single line of at most 160 characters.")
                if spec.get('choices') and raw not in spec['choices']:
                    raise ValueError(f'{name} has an unsupported selection.')
            else:
                if isinstance(raw, bool):
                    raise ValueError(f"{name} must be a number.")
                try:
                    number = float(raw)
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"{name} must be a number.") from exc
                if not math.isfinite(number) or not spec["min"] <= number <= spec["max"]:
                    raise ValueError(f"{name} must be between {spec['min']} and {spec['max']}.")
                if spec["type"] == "int" and number != int(number):
                    raise ValueError(f"{name} must be a whole number.")
                setattr(result, name, int(number) if spec["type"] == "int" else number)
        if (result.latitude_deg is None) != (result.longitude_deg is None):
            raise ValueError("Latitude and longitude must be supplied together.")
        result.headlights = result.exterior_light_mode == 'On' or (result.exterior_light_mode == 'Auto' and result.ambient_dark)
        return result

    def as_dict(self) -> dict:
        return asdict(self)

    def patched(self, patch: dict) -> "VehicleServices":
        if not isinstance(patch, dict):
            raise ValueError("Vehicle service changes must be an object.")
        patch = dict(patch)
        if 'headlights' in patch and 'exterior_light_mode' not in patch:
            if type(patch['headlights']) is not bool:
                raise ValueError('headlights must be true or false.')
            patch['exterior_light_mode'] = 'On' if patch['headlights'] else 'Off'
        return self.parse(self.as_dict() | patch)


def _field(group, label, kind="float", low=0, high=100, **extra):
    return {"group": group, "label": label, "type": kind,
            "min": low, "max": high, **extra}


FIELD_SPECS = {
    "fsd_ui_simulation": _field("driver_assistance", "Enable Self-Driving UI simulation", "bool"),
    "climate_on": _field("climate", "Climate power", "bool"),
    "cabin_temp_c": _field("climate", "Cabin temperature (°C)", low=-40, high=70),
    "outside_temp_c": _field("climate", "Outside temperature (°C)", low=-50, high=70),
    "driver_temp_c": _field("climate", "Driver temperature (°C)", low=15, high=30),
    "passenger_temp_c": _field("climate", "Passenger temperature (°C)", low=15, high=30),
    "fan_speed": _field("climate", "Fan speed", "int", 0, 10),
    "ac_on": _field("climate", "A/C", "bool"),
    "rear_defrost": _field("climate", "Rear defrost request", "bool"),
    "driver_door_open": _field("closures", "Driver door open", "bool"),
    "passenger_door_open": _field("closures", "Passenger door open", "bool"),
    "rear_left_door_open": _field("closures", "Rear left door open", "bool"),
    "rear_right_door_open": _field("closures", "Rear right door open", "bool"),
    "front_trunk_open": _field("closures", "Front trunk open", "bool"),
    "rear_trunk_open": _field("closures", "Rear trunk open", "bool"),
    "locked": _field("closures", "Doors locked", "bool"),
    "alarm_armed": _field("closures", "Vehicle alarm armed", "bool"),
    "headlights": _field("lights", "Headlights (manual override)", "bool"),
    "exterior_light_mode": _field("lights", "Exterior lights", "str",
                                  choices=('Off', 'Parking', 'On', 'Auto')),
    "ambient_dark": _field("lights", "Dark outside (Auto lights)", "bool"),
    "high_beams": _field("lights", "High beams", "bool"),
    "battery_percent": _field("energy", "Battery (%)"),
    "charge_limit_pct": _field("energy", "Charge limit (%)", low=50, high=100),
    "charging": _field("energy", "Charging", "bool"),
    "charge_power_kw": _field("energy", "Charging power (kW)", low=0, high=350),
    "power_level": _field("energy", "Power meter (kW, negative = regen)", low=-100, high=400),
    "odometer_km": _field("energy", "Odometer (km)", low=0, high=2000000),
    "volume_pct": _field("audio", "Volume (%)"),
    "muted": _field("audio", "Mute", "bool"),
    "latitude_deg": _field("navigation", "Latitude", low=-90, high=90, nullable=True),
    "longitude_deg": _field("navigation", "Longitude", low=-180, high=180, nullable=True),
    "heading_deg": _field("navigation", "Heading (°)", low=0, high=360, nullable=True),
    "nav_destination": _field("navigation", "Destination label", "str"),
    "nav_distance_km": _field("navigation", "Distance remaining (km)", low=0, high=50000),
    "nav_eta_min": _field("navigation", "Time remaining (min)", low=0, high=100000),
    "park_assist_simulation": _field("parking", "Enable simulated Park Assist", "bool"),
    "park_assist_fault": _field("parking", "Simulate Park Assist failure", "bool"),
    **{f"park_{key}_cm": _field("parking", f"{label} distance (cm)", low=0, high=250)
       for key, native, label in PARK_ZONES},
    "developer_mode": _field("modes", "Developer mode", "bool"),
    "service_mode": _field("modes", "Service mode", "bool"),
    "factory_mode": _field("modes", "Factory mode", "bool"),
    "transport_mode": _field("modes", "Transport mode", "bool"),
    "showroom_mode": _field("modes", "Showroom mode", "bool"),
    "dyno_mode": _field("modes", "Dyno test mode", "bool"),
    **{f"tire_{wheel}_bar": _field("tires", f"{label} pressure (bar)", low=0, high=5)
       for wheel, label in (("fl", "Front left"), ("fr", "Front right"),
                            ("rl", "Rear left"), ("rr", "Rear right"))},
}

CAPABILITIES = {
    "climate": {"mode": "local-display", "detail": "Climate requests and temperature/fan telemetry; no thermal physics."},
    "closures": {"mode": "local-display", "detail": "Individual door/trunk positions, native body requests, lock and simulated alarm status; no physical actuators."},
    "lights": {"mode": "local-display", "detail": "Headlight/high-beam indicators and lighting telemetry."},
    "energy": {"mode": "local-display", "detail": "Battery and charging telemetry; no battery or charging-station model."},
    "audio": {"mode": "host-backed", "detail": "Volume and mute for firmware audio streams on the host."},
    "navigation": {"mode": "local-display", "detail": "Simulated GPS, heading, destination and remaining trip metadata; selected TeslaMaps packages provide offline routing. Street imagery uses the network provider; live traffic remains unverified."},
    "modes": {"mode": "local-display", "detail": "Developer, service, factory, transport, showroom and dyno mode flags on the firmware displays; no vehicle-side unlock or drive-unit change."},
    "tires": {"mode": "local-display", "detail": "Simulated wheel pressures are sent in bar to native Conti/Tesla TPMS display fields. The firmware formats its selected pressure units; physical sensors and calibration are not connected."},
    "parking": {"mode": "local-display", "detail": "Opt-in simulated ultrasonic Park Assist status and ten adjustable distances in centimeters; no camera perception, physical sensors, CAN frames or automatic steering."},
    "vehicle_hardware": {"mode": "unavailable", "detail": "Physical ECU/CAN, powertrain, charging equipment and vehicle sensors are not connected."},
    "account_services": {"mode": "unavailable", "detail": "Tesla account, phone key, cellular provisioning, payments and cloud-only services are not emulated."},
    "driver_assistance": {"mode": "local-display", "detail": "Opt-in native Self-Driving button and engagement UI simulation on the configured vehicle image. Start opens the native Self-Driving panel; the lab switch disables simulation. Local Drive, speed, steering and GPS simulation follows the selected navigation destination; no physical driving controller. Dashcam ADAS metadata remains separately available."},
}


def display_values(model: VehicleServices, volume_max: float = 10.333) -> dict[str, dict]:
    """Return only observed desktop fields; workers check support and readback."""
    v = model
    open_door = any((v.driver_door_open, v.passenger_door_open, v.rear_left_door_open, v.rear_right_door_open))
    closure_fields = ('driver_door_open', 'passenger_door_open', 'rear_left_door_open',
                      'rear_right_door_open', 'front_trunk_open', 'rear_trunk_open')
    door_mask = sum(1 << index for index, field in enumerate(closure_fields) if getattr(v, field))
    parking = v.exterior_light_mode == 'Parking' or v.headlights
    result = {
        "climate_on": {"GUI_hvacOnRequest": v.climate_on, "GUI_hvacOnRequestForIC": v.climate_on,
                       "VAPI_hvacRailOn": v.climate_on, "HVAC_powerState": "On" if v.climate_on else "Off"},
        "cabin_temp_c": {"HVAC_insideTemp": v.cabin_temp_c, "HVAC_insideTempValid": True},
        "outside_temp_c": {"HVAC_outsideTemp": v.outside_temp_c, "HVAC_outsideTempForIC": v.outside_temp_c},
        "driver_temp_c": {"GUI_hvacLeftTempRequest": v.driver_temp_c, "GUI_hvacLeftTempRequestForIC": v.driver_temp_c,
                          "HVAC_driverTempStatus": v.driver_temp_c},
        "passenger_temp_c": {"GUI_hvacRightTempRequest": v.passenger_temp_c, "GUI_hvacRightTempRequestForIC": v.passenger_temp_c,
                             "HVAC_passengerTempStatus": v.passenger_temp_c},
        "fan_speed": {"GUI_hvacFanSpeedRequest": v.fan_speed, "GUI_hvacFanSpeedRequestForIC": v.fan_speed,
                      "HVAC_fanStatus": v.fan_speed if v.climate_on else 0},
        "ac_on": {"GUI_hvacACOnRequest": v.ac_on, "HVAC_aconStatus": v.ac_on and v.climate_on},
        "rear_defrost": {"GUI_hvacRearDefrostRequest": v.rear_defrost},
        "driver_door_open": {"VAPI_driverDoorAlert": v.driver_door_open, "VAPI_doorAlert": open_door},
        "passenger_door_open": {"VAPI_doorAlert": open_door},
        "rear_left_door_open": {"VAPI_doorAlert": open_door},
        "rear_right_door_open": {"VAPI_doorAlert": open_door},
        "front_trunk_open": {"VAPI_frontTrunkAlert": v.front_trunk_open},
        "rear_trunk_open": {"VAPI_rearTrunkAlert": v.rear_trunk_open},
        "locked": {name: v.locked for name in ("VAPI_isLocked", "VAPI_frontDriverDoorLocked", "VAPI_frontPassengerDoorLocked",
                                               "VAPI_rearDriverDoorLocked", "VAPI_rearPassengerDoorLocked", "VAPI_trunkLocked")},
        "alarm_armed": {"VAPI_alarmStatus": "Armed" if v.alarm_armed else "Disarmed",
                        "GUI_alarmOnRequest": v.alarm_armed},
        "headlights": {"VAPI_headLights": v.headlights, "VAPI_telltaleHeadlights": v.headlights,
                       "LIGHT_headlightLeft": "On" if v.headlights else "Off", "LIGHT_headlightRight": "On" if v.headlights else "Off"},
        "high_beams": {"VAPI_highBeamLights": v.high_beams, "LIGHT_highBeamLeft": "On" if v.high_beams else "Off",
                       "LIGHT_highBeamRight": "On" if v.high_beams else "Off"},
        "exterior_light_mode": {"GUI_lightSwitchRequest": 'ParkingLights' if v.exterior_light_mode == 'Parking' else v.exterior_light_mode, "VAPI_parkingLights": parking,
                                "LIGHT_parkingLeft": "On" if parking else "Off", "LIGHT_parkingRight": "On" if parking else "Off"},
        "ambient_dark": {},
        "battery_percent": {"VAPI_batteryLevel": v.battery_percent, "VAPI_usableBatteryLevel": v.battery_percent},
        "charge_limit_pct": {"GUI_chargeLimitRequest": v.charge_limit_pct},
        "charging": {"VAPI_isCharging": v.charging, "GUI_chargeSessionActive": v.charging},
        "charge_power_kw": {"VAPI_chargerPower": v.charge_power_kw if v.charging else 0.0},
        "power_level": {"VAPI_powerLevel": v.power_level},
        # The Service Mode panel reads VAPI_odometer in miles and shows mi and km.
        "odometer_km": {"VAPI_odometer": v.odometer_km / 1.609344},
        "volume_pct": {"GUI_audioVolume": v.volume_pct / 100 * volume_max},
        "muted": {"GUI_muteAudioRequest": v.muted},
        "nav_destination": {"GUI_navDestinationLocationName": v.nav_destination},
        "nav_distance_km": {"GUI_navMilesToNextDestination": v.nav_distance_km / 1.609344},
        "nav_eta_min": {"GUI_navSecondsToNextDestination": v.nav_eta_min * 60},
        "developer_mode": {"GUI_developerMode": v.developer_mode},
        "service_mode": {"GUI_serviceMode": v.service_mode},
        "factory_mode": {"GUI_factoryMode": v.factory_mode},
        # Names found in the 2026.8.3 MCU2 image's /usr/tesla/UI strings.
        "transport_mode": {"GUI_transportMode": v.transport_mode, "MCU_transportModeOn": v.transport_mode},
        "showroom_mode": {"GUI_showroomMode": v.showroom_mode, "MCU_showroomModeOn": v.showroom_mode},
        "dyno_mode": {"VAPI_dynoMode": v.dyno_mode},
        # Both native sensor families use bar. The pressure label itself converts
        # to the selected display unit, so converting here would scale it twice.
        **{f'tire_{wheel}_bar': {f'TPMS_pressure{wheel.upper()}{family}': getattr(v, f'tire_{wheel}_bar')
                               for family in ('Conti', 'Tesla')}
           for wheel in ('fl', 'fr', 'rl', 'rr')},
    }
    # The charge screen keys off the gateway charge state and the port state as
    # well as the session flags. Parked-car exports show GTW_chargeState as
    # Disconnected (idle) or Complete; Charging is the matching active state.
    result["charging"]["GTW_chargeState"] = "Charging" if v.charging else "Disconnected"
    result["charging"]["VAPI_chargePortCoverClosed"] = not v.charging
    if v.charging:
        result["charging"]["VAPI_chargePortLatch"] = "Engaged"
    for field in closure_fields:
        result[field]['VAPI_doorState'] = door_mask
    if v.latitude_deg is not None and v.longitude_deg is not None:
        # The map centers on LOC_estimated*, not LOC_geo*, so both must carry the fix.
        result["latitude_deg"] = {"LOC_geoLat": v.latitude_deg, "LOC_estimatedLat": v.latitude_deg,
                                  "NAV_vehicleLatitude": v.latitude_deg, "LOC_geoValidFix": True,
                                  "LOC_geoLocation": [round(v.latitude_deg, 6), round(v.longitude_deg, 6)]}
        result["longitude_deg"] = {"LOC_geoLon": v.longitude_deg, "LOC_estimatedLon": v.longitude_deg,
                                   "NAV_vehicleLongitude": v.longitude_deg}
    else:
        result["latitude_deg"] = {"LOC_geoValidFix": False}
        result["longitude_deg"] = {}
    if v.heading_deg is not None:
        result["heading_deg"] = {"LOC_geoHdg": v.heading_deg % 360}
    result.update(park_assist_values(v))
    return result


def park_assist_values(model: VehicleServices) -> dict:
    """Publish only simulated ultrasonic telemetry, never vehicle commands.

    The processed native PARK distances and their USS inputs use centimeters.
    Negative distances clear stale obstacles when simulation stops or fails.
    """
    healthy = model.park_assist_simulation and not model.park_assist_fault
    status = ('Disabled' if not model.park_assist_simulation else
              'TemporaryFailure' if model.park_assist_fault else 'Enabled')
    result = {'park_assist_simulation': {'PARK_USS_status': status,
                                       'PARK_service': 'None',
                                       'PARK_sdiActive': healthy,
                                       'PARK_sdiNoise': 'Nominal'},
              'park_assist_fault': {'PARK_status': status}}
    for key, native, _ in PARK_ZONES:
        value = getattr(model, f'park_{key}_cm') if healthy else -1.0
        result[f'park_{key}_cm'] = {f'PARK_{native}': value, f'PARK_USS_{native}': value}
    return result


def navigation_fix(model: VehicleServices, timestamp: float) -> dict:
    """Feed the native localizer's scalar position and fresh estimate clock.

    The displayed coordinate alone does not update the routing origin. These
    estimated GPS values drive that origin without a physical GPS service.
    """
    if model.latitude_deg is None or model.longitude_deg is None:
        return {'LOC_estimatedGPSValid': False}
    return {'LOC_estimatedLat': model.latitude_deg,
            'LOC_estimatedLon': model.longitude_deg,
            'LOC_estimatedHdg': (model.heading_deg or 0) % 360,
            'LOC_geoAccuracy': 2.0,
            'LOC_estimatedGPSValid': True,
            'LOC_estimatedGeoTimestamp': float(timestamp)}


# Native UI changes to these request fields update the local model. They are
# observed, never used as authority to send requests to physical services.
REQUEST_FIELDS = {
    "climate_on": "GUI_hvacOnRequest", "driver_temp_c": "GUI_hvacLeftTempRequest",
    "passenger_temp_c": "GUI_hvacRightTempRequest", "fan_speed": "GUI_hvacFanSpeedRequest",
    "ac_on": "GUI_hvacACOnRequest", "rear_defrost": "GUI_hvacRearDefrostRequest",
    "charge_limit_pct": "GUI_chargeLimitRequest", "muted": "GUI_muteAudioRequest",
    "volume_pct": "GUI_audioVolume",
    "exterior_light_mode": "GUI_lightSwitchRequest",
    "alarm_armed": "GUI_alarmOnRequest",
    "power_level": "VAPI_powerLevel",
    "developer_mode": "GUI_developerMode", "service_mode": "GUI_serviceMode",
    "factory_mode": "GUI_factoryMode", "transport_mode": "GUI_transportMode",
}


def decode_service_request(field, value, volume_max=10.333):
    if field == 'volume_pct':
        return float(value) / volume_max * 100
    if field == 'exterior_light_mode' and value == 'ParkingLights':
        return 'Parking'
    return value


BODY_REQUESTS = {
    'GUI_frontTrunkRequest': 'front_trunk_open', 'GUI_rearTrunkRequest': 'rear_trunk_open',
    'GUI_frontDoorDriverRequest': 'driver_door_open', 'GUI_frontDoorPassengerRequest': 'passenger_door_open',
    'GUI_falconDoorDriverRequest': 'rear_left_door_open', 'GUI_falconDoorPassengerRequest': 'rear_right_door_open',
    'GUI_lockRequest': 'locked',
}


class BodyRequestRouter:
    """Consume momentary center-display commands into the local model once."""
    def __init__(self):
        self.observed = {}
        self.pending_ack = set()
        self.report = {}

    def poll(self, interface, model, typed=lambda value: value, desktop_changed=False, readings=None):
        for name, field in BODY_REQUESTS.items():
            try:
                ok, raw = (readings[name] if readings is not None else
                           interface.DataGetValueRequest(name, timeout=.3))
                if not ok:
                    continue
                value = str(raw)
                previous = self.observed.get(name)
                self.observed[name] = value
                if value in ('None', '<invalid>', ''):
                    self.pending_ack.discard(name)
                    if self.report.get(name) in ('transport-error', 'ack-pending'):
                        self.report[name] = 'idle'
                    continue
                if previous is None:
                    # A request left over before connecting is not a new click.
                    self.pending_ack.add(name)
                    self.report[name] = 'stale-request-cleared'
                elif value != previous:
                    if field == 'locked':
                        desired = {'Lock': True, 'Unlock': False}.get(value)
                    elif name in ('GUI_frontTrunkRequest', 'GUI_rearTrunkRequest'):
                        desired = not getattr(model, field) if value == 'Pressed' else False if value == 'Close' else None
                    else:
                        desired = {'Open': True, 'Close': False}.get(value)
                    if desired is None:
                        self.report[name] = 'unsupported-request'
                        continue
                    if not desktop_changed:
                        model = model.patched({field: desired})
                    self.report[name] = 'superseded' if desktop_changed else 'accepted-local-model'
                    self.pending_ack.add(name)
                if name in self.pending_ack:
                    if interface.DataSetValueRequest(name, typed('None'), timeout=.3):
                        self.pending_ack.discard(name)
                        self.observed[name] = 'None'
                        if self.report.get(name) in ('transport-error', 'ack-pending'):
                            self.report[name] = 'acknowledged'
                    else:
                        self.report[name] = 'ack-pending'
            except Exception:
                # A failed acknowledgement is retried without replaying a toggle.
                self.report[name] = 'transport-error'
        return model

PREFERENCES = (
    "GUI_distanceUnits", "GUI_temperatureUnits", "GUI_chargeUnits", "GUI_tirePressureUnits",
    "GUI_audioVolume", "GUI_muteAudioRequest", "GUI_navAudioVolume", "GUI_responseAudioVolume",
    "GUI_timeZoneId", "GUI_timeZoneOffset", "GUI_clockFormat", "GUI_timeFormat",
    "GUI_HoHoHoMode", "GUI_HoHoHoModeSpreadCheerExternally", "GUI_007Mode",
    "GUI_dayMode", "GUI_dayModeOverride", "GUI_scrollWheelMode",
    "GUI_steeringWheelControlsMode", "GUI_steeringWheelHeatAutoRequest",
    "GUI_steeringWheelHeatLevelRequest", "GUI_steeringWheelHeaterRequest",
    "GUI_steeringWheelLightingRequest",
    "GUI_rainbowAutosteer", "GUI_apVizUIModeOverride",
)

# Playback belongs to the center display. Never send stale instrument metadata
# back into the active player. Keep navigation and view-local state separate.
CENTER_CHANNELS = (
    'GUI_serviceMode', 'GUI_developerMode', 'GUI_factoryMode',
    'GUI_nowPlayingTitle', 'GUI_nowPlayingArtist', 'GUI_nowPlayingAlbum',
    'GUI_nowPlayingStation', 'GUI_nowPlayingDuration', 'GUI_nowPlayingElapsed',
    'GUI_nowPlayingSeekable', 'GUI_mediaCurrentStatus', 'GUI_mediaNowPlayingSource',
)

# The center plans the route and turns; the cluster only shows them. Copy the center's
# values across, and never let the cluster's copy replace them.
NAVIGATION_CHANNELS = (
    'NAV_activeRouteId', 'NAV_activeRouteStatus', 'NAV_activeRouteLastUpdated',
    'NAV_nextTurnId', 'NAV_nextTurnDirection', 'NAV_nextTurnStreetName', 'NAV_nextTurnAdvice',
    'NAV_vehicleOnMap', 'GUI_turnByTurnJson',
)


def decode_value(raw):
    text = str(raw)
    if text in ("", "<invalid>"):
        return None
    if text in ("true", "false"):
        return text == "true"
    try:
        number = float(text)
        return number if math.isfinite(number) else None
    except ValueError:
        return text


def equivalent(left, right) -> bool:
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        # This interface renders floating values with three fractional digits.
        # Allow only half that final digit (plus floating arithmetic noise).
        return abs(left - right) <= .0005000001
    return left == right


MEDIA_NETWORK_SERVICES = ('com.tesla.SpotifyServer', 'com.tesla.ChromiumAdapterService')


def media_network_values(snapshot):
    """Forward measured desktop connectivity without granting account access."""
    connected = bool(snapshot.get('ip'))
    online = bool(snapshot.get('online')) and connected
    return {'CONN_connectedToInternet': online,
            'CONN_wifiConnected': connected,
            'LINK_linkState': 'wifi' if connected else '',
            # This firmware's native Spotify player expects "online" here;
            # "connected" leaves its SDK connectivity set to None.
            'LINK_wifiState': 'online' if online else 'ready' if connected else 'idle'}


class PreferenceSync:
    """Reconcile changes from either display; center wins simultaneous conflicts."""
    def __init__(self):
        self.baseline = {}

    def choose(self, name, center, cluster, restarted=()):
        # Playback belongs to the center player. A stale instrument value must
        # never replace it, including when the center process has restarted.
        if name in CENTER_CHANNELS or name in NAVIGATION_CHANNELS:
            return (None if center is None or equivalent(center, cluster) else "center"), center, False
        if equivalent(center, cluster):
            self.baseline[name] = center
            return None, center, False
        if center is None:
            return "cluster", cluster, False
        if cluster is None:
            return "center", center, False
        if "cluster" in restarted and "center" not in restarted:
            return "center", center, False
        if "center" in restarted and "cluster" not in restarted:
            return "cluster", cluster, False
        if name not in self.baseline:
            return "center", center, False
        old = self.baseline[name]
        center_changed, cluster_changed = not equivalent(center, old), not equivalent(cluster, old)
        if cluster_changed and not center_changed:
            return "cluster", cluster, False
        return "center", center, center_changed and cluster_changed

    def accepted(self, name, value):
        self.baseline[name] = value


def speed_display_values(speed_kph: float, distance_units: str) -> dict:
    metric = distance_units == "Kilometers"
    # The MCU2 display-speed DV is an integer. Supply the intended rounded
    # speed explicitly; its vehicle-speed DV keeps the precise m/s value.
    displayed = speed_kph if metric else speed_kph / 1.609344
    return {"VAPI_speedUnits": 1 if metric else 0,
            "VAPI_vehicleSpeed": speed_kph / 3.6,
            "VAPI_displaySpeed": int(math.floor(displayed + .5))}


# The data values the firmware Service Mode reads for the gateway-unlock state.
# The service-ui page does not read a "GTW_UNLOCKED" data value; it computes that
# state itself from GTW_diagLevel and GTW_diagRemainingSeconds:
#   unlocked = level in {LEVEL_FACTORY, LEVEL_DIAG_LINK_ACTIVE}
#              or (level == LEVEL_SERVICE and remaining >= 10)
# so a service unlock is LEVEL_SERVICE with at least ten seconds left. The locked
# default is LEVEL_NORMAL_OPERATION (LEVEL_SERVICE_DRIVE would instead ask the
# user to shift to park). GTW_diagUnlockProcedureActive drives the transient
# "unlock in progress" state, which the lab does not use (its unlock is instant).
GATEWAY_LOCK_SIGNALS = ("GTW_diagLevel", "GTW_diagRemainingSeconds", "GTW_diagUnlockProcedureActive")
# The page needs at least this many seconds left to treat LEVEL_SERVICE as unlocked.
_GATEWAY_UNLOCK_MIN_S = 10


def gateway_lock_values(unlocked: bool, unlock_expires_at: float, now: float) -> dict:
    """Project the lab gateway's unlock state onto the firmware's gateway signals.

    unlock_expires_at is an absolute time; the remaining seconds are derived here
    so the value stays current between the CAN service's infrequent writes.
    """
    remaining = max(0, round(float(unlock_expires_at) - now)) if bool(unlocked) else 0
    live = remaining >= _GATEWAY_UNLOCK_MIN_S
    return {"GTW_diagLevel": "LEVEL_SERVICE" if live else "LEVEL_NORMAL_OPERATION",
            "GTW_diagRemainingSeconds": int(remaining),
            "GTW_diagUnlockProcedureActive": False}


def replay_location(status: dict, request: dict, now: float) -> VehicleServices | None:
    """Select GPS belonging to an already committed, currently owned video frame."""
    try:
        if (status.get("phase") not in ("playing", "paused", "ended")
                or status.get("frame_ready") is not True
                or not 0 <= now - float(status.get("updated_at", 0)) <= 1
                or (request.get("action") == "manual" and request.get("id") != status.get("request_id"))):
            return None
        metadata = status.get("recorded_metadata") or {}
        return VehicleServices.parse({key: metadata.get(key)
                                      for key in ("latitude_deg", "longitude_deg", "heading_deg")})
    except (ValueError, TypeError, AttributeError):
        return None


class DisplayWriter:
    """Apply changed values and report what the display actually read back.

    The small adapter is independent of dbus-python so ordinary fake display
    tests exercise rejected fields and reconnects without launching firmware.
    """
    def __init__(self, interface, typed=lambda value: value, batch=None):
        self.interface = interface
        self.typed = typed
        self.cache = {}
        self.supported = {}
        self.feedback = {}
        self.skip = ()  # names owned by a user override; other writers leave them alone
        self.batch = batch

    def read(self, name):
        return self.read_many([name])[name]

    def read_many(self, names):
        names = tuple(dict.fromkeys(names))
        requested = {name: (name,) for name in names if self.supported.get(name) is not False}
        if self.batch:
            replies = self.batch(self.interface, 'DataGetValueRequest', requested)
        else:
            replies = {name: self.interface.DataGetValueRequest(*args, timeout=.3)
                       for name, args in requested.items()}
        return {name: self._decode(name, *replies[name]) if name in replies else (False, None)
                for name in names}

    def _decode(self, name, ok, raw):
        if self.supported.get(name) is False:
            return False, None
        self.supported[name] = bool(ok)
        if not ok:
            return False, None
        if name == 'LOC_geoLocation':
            # The native coordinate DV accepts a QVariantList [latitude, longitude]
            # and reads back a human-readable pair with six fractional digits.
            match = re.fullmatch(r'\(([\d.+-]+) ([NS]), ([\d.+-]+) ([EW])\)', str(raw))
            if match:
                lat, ns, lon, ew = match.groups()
                return True, [abs(float(lat)) * (-1 if ns == 'S' else 1),
                              abs(float(lon)) * (-1 if ew == 'W' else 1)]
        if name in ('VAPI_chassisType', 'VAPI_trim'):
            # These are enum labels, including numeric text ('3', '74'). Parsing
            # them as telemetry numbers loses their type and defeats readback.
            return True, str(raw)
        if name == 'VAPI_doorState':
            return True, decode_door_mask(str(raw))
        if name == 'VAPI_vehicleDirection' and str(raw) in ('Forwards', 'Backwards'):
            # This enum accepts numeric writes but returns its symbolic name.
            return True, {'Forwards': 0, 'Backwards': 1}[str(raw)]
        if name == 'VAPI_speedUnits' and str(raw) in ('MPH', 'KPH'):
            return True, {'MPH': 0, 'KPH': 1}[str(raw)]
        return bool(ok), "" if ok and str(raw) == "" else decode_value(raw)

    def apply(self, groups, verify_cached=False):
        if self.skip:
            groups = {field: values if field == 'config' else
                      {name: value for name, value in values.items() if name not in self.skip}
                      for field, values in groups.items()}
        if self.batch:
            return self._apply_batch(groups, verify_cached)
        report, details = {}, {}
        for field, values in groups.items():
            statuses = {}
            for name, requested in values.items():
                if self.supported.get(name) is False:
                    statuses[name] = "unsupported"
                    continue
                if name in self.cache and equivalent(self.cache[name], requested) and not verify_cached:
                    statuses[name] = "accepted"
                    continue
                ok, actual = self.read(name)
                self.supported[name] = ok
                if not ok:
                    statuses[name] = "unsupported"
                    continue
                if not equivalent(actual, requested):
                    if not self.interface.DataSetValueRequest(name, self.typed(requested), timeout=.3):
                        statuses[name] = "rejected"
                        continue
                    ok, actual = self.read(name)
                status = "accepted" if ok and equivalent(actual, requested) else "mismatch"
                statuses[name] = status
                if status == "accepted":
                    self.cache[name] = requested
                else:
                    self.cache.pop(name, None)
            details[field] = statuses
            kinds = set(statuses.values())
            report[field] = ("local-model" if not kinds else "accepted" if kinds == {"accepted"}
                             else "partial" if "accepted" in kinds else sorted(kinds)[0])
        self.feedback = report
        return report, details

    def _apply_batch(self, groups, verify_cached):
        requested, statuses = {}, {}
        for values in groups.values():
            for name, value in values.items():
                if name in requested and not equivalent(requested[name], value):
                    raise ValueError('Conflicting local display values: ' + name)
                requested[name] = value
        reads = []
        for name, value in requested.items():
            if self.supported.get(name) is False:
                statuses[name] = 'unsupported'
            elif name in self.cache and equivalent(self.cache[name], value) and not verify_cached:
                statuses[name] = 'accepted'
            else:
                reads.append(name)
        actual = self.read_many(reads)
        writes = {}
        for name, (ok, value) in actual.items():
            if not ok:
                statuses[name] = 'unsupported'
            elif equivalent(value, requested[name]):
                statuses[name] = 'accepted'
                self.cache[name] = requested[name]
            else:
                # Invalidate before sending: a failed or timed-out write must
                # not leave an old cache entry claiming a value still exists.
                self.cache.pop(name, None)
                writes[name] = (name, self.typed(requested[name]))
        replies = self.batch(self.interface, 'DataSetValueRequest', writes)
        confirmed = self.read_many(name for name, reply in replies.items() if reply[0])
        for name, reply in replies.items():
            if not reply[0]:
                statuses[name] = 'rejected'
                continue
            ok, value = confirmed[name]
            statuses[name] = 'accepted' if ok and equivalent(value, requested[name]) else 'mismatch'
            if statuses[name] == 'accepted':
                self.cache[name] = requested[name]
        details = {field: {name: statuses[name] for name in values} for field, values in groups.items()}
        report = {}
        for field, values in details.items():
            kinds = set(values.values())
            report[field] = ('local-model' if not kinds else 'accepted' if kinds == {'accepted'}
                             else 'partial' if 'accepted' in kinds else sorted(kinds)[0])
        self.feedback = report
        return report, details
