"""
nao_sensor.py — Publishes NAO / Pepper sensor data as ROS2 topics.

Connects to the robot via the qi SDK (same library as nao_bridge.py) and reads:
  - Touch sensors     (chest button, 3 head zones, 2 foot bumpers)
  - Sonar distances   (left and right ultrasonic sensors)
  - Battery level
  - Sound detection   (is there a sound above the threshold?)
  - Sound localization (horizontal/vertical angle of the dominant sound source)

Topics published (all relative to the node namespace set by the launch file):
  sensor/chest              std_msgs/Bool    — 1 when pressed, 0 when released
  sensor/head_front         std_msgs/Bool
  sensor/head_middle        std_msgs/Bool
  sensor/head_rear          std_msgs/Bool
  sensor/bumper_left        std_msgs/Bool    — left foot bumper
  sensor/bumper_right       std_msgs/Bool    — right foot bumper
  battery                   std_msgs/Float32 — 0.0 (empty) to 1.0 (full)
  sonar/left                std_msgs/Float32 — distance in metres, 0 = no echo
  sonar/right               std_msgs/Float32
  audio/sound_detected      std_msgs/Bool    — True while a sound is being detected
  audio/localization/azimuth    std_msgs/Float32 — horizontal angle (rad), 0 = front
  audio/localization/elevation  std_msgs/Float32 — vertical angle (rad), 0 = horizontal
  audio/localization/confidence std_msgs/Float32 — 0.0 (no confidence) to 1.0

Parameters (all optional):
  naoqi_host          string  "192.168.1.100"  — robot IP (same as nao_bridge.py)
  naoqi_port          int     9559
  poll_hz             float   20.0             — sensor poll frequency
  sound_sensitivity   float   0.5              — ALSoundDetection sensitivity (0.0–1.0)
"""
import rclpy
import threading

from ros2_robot_bridge.base_sensor import SensorBase
from std_msgs.msg import Bool, Float32
from rclpy.qos import QoSProfile, DurabilityPolicy, ReliabilityPolicy

try:
    import qi
    _HAS_QI = True
except ImportError:
    _HAS_QI = False

EVENTS_NAO = {
    "chest":        "ChestButtonPressed",
    "head_front":   "FrontTactilTouched",
    "head_middle":  "MiddleTactilTouched",
    "head_rear":    "RearTactilTouched",
    "bumper_left":  "LeftBumperPressed",
    "bumper_right": "RightBumperPressed",
    "hand_left_back":  "HandLeftBackTouched",
    "hand_right_back":  "HandRightBackTouched",
}
EVENTS_PEPPER = {
    **EVENTS_NAO,
    "bumper_back":  "BackBumperPressed",      # à vérifier sur Pepper
}

# ALMemory key paths
#
# ALMemory is NAOqi's global key-value store. The robot's DCM updates every
# sensor here at 10 ms intervals. We batch-fetch with getListData() to
# minimize network round-trips over Wi-Fi.

BUTTON_KEYS_NAO = {
    "chest":        "Device/SubDeviceList/ChestBoard/Button/Sensor/Value",
    "head_front":   "Device/SubDeviceList/Head/Touch/Front/Sensor/Value",
    "head_middle":  "Device/SubDeviceList/Head/Touch/Middle/Sensor/Value",
    "head_rear":    "Device/SubDeviceList/Head/Touch/Rear/Sensor/Value",
    "bumper_left":  "Device/SubDeviceList/LFoot/Bumper/Left/Sensor/Value",
    "bumper_right": "Device/SubDeviceList/RFoot/Bumper/Right/Sensor/Value",
    "hand_left_back": "Device/SubDeviceList/LHand/Touch/Back/Sensor/Value",
    "hand_right_back": "Device/SubDeviceList/RHand/Touch/Back/Sensor/Value",
}

# Pepper has base bumpers (3 × wheel-guard contacts) rather than foot bumpers.
# Keys verified on NAOqi 2.5 / Pepper 1.8.
BUTTON_KEYS_PEPPER = {
    "chest":          "Device/SubDeviceList/ChestBoard/Button/Sensor/Value",
    "head_front":     "Device/SubDeviceList/Head/Touch/Front/Sensor/Value",
    "head_middle":    "Device/SubDeviceList/Head/Touch/Middle/Sensor/Value",
    "head_rear":      "Device/SubDeviceList/Head/Touch/Rear/Sensor/Value",
    "bumper_left":    "Device/SubDeviceList/Platform/FrontLeft/Bumper/Sensor/Value",
    "bumper_right":   "Device/SubDeviceList/Platform/FrontRight/Bumper/Sensor/Value",
    "bumper_back":    "Device/SubDeviceList/Platform/Back/Bumper/Sensor/Value",
}

SONAR_KEYS = {
    "left":  "Device/SubDeviceList/US/Left/Sensor/Value",   # metres
    "right": "Device/SubDeviceList/US/Right/Sensor/Value",  # metres
}

SONAR_EVENTS = {
    "left":  ("SonarLeftDetected",  "SonarLeftNothingDetected"),
    "right": ("SonarRightDetected", "SonarRightNothingDetected"),
}

BATTERY_KEY = "Device/SubDeviceList/Battery/Charge/Sensor/Value"  # 0.0–1.0
BATTERY_EVENT = "BatteryChargeChanged"

SOUND_DETECTED_EVENT = "SoundDetected"
SOUND_LOCATION_EVENT = "ALSoundLocalization/SoundLocated"
SOUND_SILENCE_S = 0.5

_OWNER = "ros2_sensors"

_LATCHED = QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL,
                      reliability=ReliabilityPolicy.RELIABLE)


class NaoSensor(SensorBase):
    """Polls NAO / Pepper sensors and publishes them as ROS2 topics."""

    def __init__(self, node, is_pepper=False, sound_sensitivity=0.5):
        super().__init__(node)
        self._sensitivity = sound_sensitivity
        self._btn_events = EVENTS_PEPPER if is_pepper else EVENTS_NAO
        self._btn_keys = BUTTON_KEYS_PEPPER if is_pepper else BUTTON_KEYS_NAO

        # ── Publishers ──────────────────────────────────────────────────────
        self._btn_pubs = {n: node.create_publisher(Bool, f"sensor/{n}", _LATCHED)
                          for n in self._btn_events}
        self._sonar_pubs = {s: node.create_publisher(Float32, f"sonar/{s}", _LATCHED)
                            for s in SONAR_KEYS}
        self._battery_pub = node.create_publisher(Float32, "battery", _LATCHED)
        self._sound_detect_pub = node.create_publisher(
            Bool, "audio/sound_detected", _LATCHED)
        self._sound_az_pub = node.create_publisher(
            Float32, "audio/localization/azimuth", 1)
        self._sound_el_pub = node.create_publisher(
            Float32, "audio/localization/elevation", 1)
        self._sound_conf_pub = node.create_publisher(
            Float32, "audio/localization/confidence", 1)

        # ── Internal state ───────────────────────────────────────────────────
        self._memory = None   # ALMemory — sensor key-value store
        self._session = None
        self._modules = []
        self._subs = []
        self._silence_timer = None
        self._sound_lock = threading.Lock()
        self._sound_active = False

    def _on_start(self, session):
        self._session = session
        self._memory = session.service("ALMemory")

        for name in ("ALSonar", "ALSoundDetection", "ALSoundLocalization"):
            try:
                proxy = session.service(name)
                if name == "ALSoundDetection":
                    proxy.setParameter("Sensitivity", float(self._sensitivity))
                proxy.subscribe(_OWNER)
                self._modules.append(proxy)
            except Exception as exc:
                self._log.warning(f"[NaoSensor] {name} unavailable: {exc}")

        for name, event in self._btn_events.items():
            self._subscribe(event, lambda v, n=name: self._on_button(n, v))
        for side, (detected, nothing) in SONAR_EVENTS.items():
            self._subscribe(detected, lambda v, s=side: self._on_sonar(s, v))
            self._subscribe(nothing, lambda v, s=side: self._on_sonar(s, 0.0))
        self._subscribe(BATTERY_EVENT, self._on_battery)
        self._subscribe(SOUND_DETECTED_EVENT, self._on_sound_detected)
        self._subscribe(SOUND_LOCATION_EVENT, self._on_sound_located)

        self._publish_initial_state()
        self._log.info("[NaoSensor] event subscriptions active")

    def _on_stop(self):
        with self._sound_lock:
            if self._silence_timer is not None:
                self._silence_timer.cancel()
                self._silence_timer = None
            self._sound_active = False
        for sub, sid in self._subs:
            try:
                sub.signal.disconnect(sid)

            except Exception:
                pass
        for proxy in self._modules:
            try:
                proxy.unsubscribe(_OWNER)
            except Exception as exc:
                self._log.warning(
                    f"[NaoSensor] failed to unsubscribe with: {exc}")
        self._modules.clear()
        self._memory = None
        self._session = None

    def _subscribe(self, event, callback):
        try:
            sub = self._memory.subscriber(event)
            sid = sub.signal.connect(callback)
            self._subs.append((sub, sid))
        except Exception as exc:
            self._log.warning(f"[NaoSensor] subscribe '{
                              event}' failed with: {exc}")

    def _publish_initial_state(self):
        try:
            names = list(self._btn_keys)
            vals = self._memory.getListData([self._btn_keys[n] for n in names])
            for n, raw in zip(names, vals):
                if raw is not None:
                    self._btn_pubs[n].publish(Bool(data=bool(raw)))
            sides = list(SONAR_KEYS)
            vals = self._memory.getListData([SONAR_KEYS[s] for s in sides])
            for s, meters in zip(sides, vals):
                if meters is not None:
                    self._sonar_pubs[s].publish(Float32(data=float(meters)))
            charge = self._memory.getData(BATTERY_KEY)
            if charge is not None:
                self._battery_pub.publish(Float32(data=float(charge) / 100.0))
            self._sound_detect_pub.publish(Bool(data=False))
        except Exception as exc:
            self._log.warning(f"[NaoSensor] intial state failed with: {exc}")

    def _on_button(self, name, value):
        self._btn_pubs[name].publish(Bool(data=bool(value)))

    def _on_sonar(self, side, value):
        try:
            self._sonar_pubs[side].publish(Float32(data=float(value)))
        except (TypeError, ValueError):
            pass

    def _on_battery(self, value):
        self._battery_pub.publish(Float32(data=float(value) / 100.0))

    def _on_sound_detected(self, value):
        with self._sound_lock:
            if not self._sound_active:
                self._sound_active = True
                self._sound_detect_pub.publish(Bool(data=True))
            if self._silence_timer is not None:
                self._silence_timer.cancel()
            self._silence_timer = threading.Timer(
                SOUND_SILENCE_S, self._on_silence)
            self._silence_timer.daemon = True
            self._silence_timer.start()

    def _on_silence(self):
        with self._sound_lock:
            self._sound_active = False
            self._silence_timer = None
        self._sound_detect_pub.publish(Bool(data=False))

    def _on_sound_located(self, loc):
        try:
            if loc and len(loc) >= 2 and loc[1] and len(loc[1]) >= 3:
                self._sound_az_pub.publish(Float32(data=float(loc[1][0])))
                self._sound_el_pub.publish(Float32(data=float(loc[1][0])))
                self._sound_conf_pub.publish(Float32(data=float(loc[1][2])))
        except Exception as exc:
            self._log.warning(
                f"[NaoSensor] localization parse failed with: {exc}")
