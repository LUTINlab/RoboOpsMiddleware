"""
nao_sensor.py — Publie les données capteurs NAO / Pepper en topics ROS2.

Se connecte au robot via le qi SDK (la même librairie que nao_bridge.py) et lit :
  - capteurs tactiles  (bouton poitrine, 3 zones de tête, 2 bumpers de pied,
                        + faces arrière des mains)
  - distances sonar    (capteurs ultrason gauche et droit)
  - niveau de batterie
  - détection de son   (un son dépasse-t-il le seuil ?)
  - localisation sonore (angles de la source dominante)

Topics publiés (relatifs au namespace du node, fixé par le launch) :
  sensor/chest                  std_msgs/Bool    — appuyé (1) / relâché (0)
  sensor/head_front             std_msgs/Bool
  sensor/head_middle            std_msgs/Bool
  sensor/head_rear              std_msgs/Bool
  sensor/bumper_left            std_msgs/Bool    — bumper pied gauche
  sensor/bumper_right           std_msgs/Bool    — bumper pied droit
  sensor/hand_left_back         std_msgs/Bool    — face arrière main gauche
  sensor/hand_right_back        std_msgs/Bool    — face arrière main droite
  battery                       std_msgs/Float32 — 0.0 (vide) à 1.0 (pleine)
  sonar/left                    std_msgs/Float32 — distance en mètres, 0 = pas d'écho
  sonar/right                   std_msgs/Float32
  audio/sound_detected          std_msgs/Bool    — True tant qu'un son est détecté
  audio/localization/azimuth    std_msgs/Float32 — angle horizontal (rad), 0 = face
  audio/localization/elevation  std_msgs/Float32 — angle vertical (rad), 0 = horizontal
  audio/localization/confidence std_msgs/Float32 — 0.0 (aucune confiance) à 1.0

Paramètres (tous optionnels) :
  naoqi_host          string  "192.168.1.100"  — IP du robot (idem nao_bridge.py)
  naoqi_port          int     9559
  poll_hz             float   20.0             — fréquence de polling des capteurs
  sound_sensitivity   float   0.5              — sensibilité ALSoundDetection (0.0–1.0)
"""

import threading

from ros2_robot_bridge.base_sensor import SensorBase
from ros2_robot_bridge.nao_tables import (
    EVENTS_NAO, EVENTS_PEPPER, SONAR_EVENTS, SONAR_KEYS, BUTTON_KEYS_NAO,
    BUTTON_KEYS_PEPPER)
from std_msgs.msg import Bool, Float32
from rclpy.qos import QoSProfile, DurabilityPolicy, ReliabilityPolicy

try:
    import qi
    _HAS_QI = True
except ImportError:
    _HAS_QI = False


BATTERY_KEY = "Device/SubDeviceList/Battery/Charge/Sensor/Value"  # 0.0–1.0
BATTERY_EVENT = "BatteryChargeChanged"

SOUND_DETECTED_EVENT = "SoundDetected"
SOUND_LOCATION_EVENT = "ALSoundLocalization/SoundLocated"
SOUND_SILENCE_S = 0.5

_OWNER = "ros2_sensors"

_LATCHED = QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL,
                      reliability=ReliabilityPolicy.RELIABLE)


class NaoSensor(SensorBase):
    """
        Lit les capteurs NAO / Pepper et les publie en topics ROS2.

        Deux sources de données :
        - push : les subscribers ALMemory (touch, sonar, batterie, audio)
          appellent les _on_* dès qu'un événement arrive — pas de polling ;
        - lecture initiale : _publish_initial_state() complète les topics au
          démarrage (valeurs actuelles) pour qu'un lecteur tardif
          (QoS latched) ait des données même sans événement.

        Cycle de vie par les hooks de SensorBase : _on_start(session) /
        _on_stop() — start() et stop() du socle s'occupent du reste.
    """

    def __init__(self, node, is_pepper=False, sound_sensitivity=0.5):
        super().__init__(node)
        self._sensitivity = sound_sensitivity
        self._btn_events = EVENTS_PEPPER if is_pepper else EVENTS_NAO
        self._btn_keys = BUTTON_KEYS_PEPPER if is_pepper else BUTTON_KEYS_NAO

        # Publishers
        # QoS latched (TRANSIENT_LOCAL, depth 1) pour tout ce qui a un état :
        # un lecteur (sensor_conditions, UI) qui arrive plus tard récupère
        # la dernière valeur. Exception : angles de localisation sonore,
        # événements volatils sans état persistant (depth 1 volatile).
        self._btn_pubs = {n: node.create_publisher(Bool, f"sensor/{n}",
                                                   _LATCHED)
                          for n in self._btn_events}
        self._sonar_pubs = {s: node.create_publisher(Float32, f"sonar/{s}",
                                                     _LATCHED)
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

        # État interne
        self._memory = None   # ALMemory — sensor key-value store
        self._session = None
        self._modules = []
        self._subs = []
        self._silence_timer = None
        self._sound_lock = threading.Lock()
        self._sound_active = False
        self._pub_lock = threading.Lock()
        self._running = False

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
        self._running = True
        self._log.info("[NaoSensor] event subscriptions active")

    def _on_stop(self):
        with self._pub_lock:
            self._running = False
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

    def safe_publish(self, pub, msg):
        """Publie seulement si le capteur tourne encore"""
        with self._pub_lock:
            if self._running:
                pub.publish(msg)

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
                    self.safe_publish(self._btn_pubs[n], Bool(data=bool(raw)))
            sides = list(SONAR_KEYS)
            vals = self._memory.getListData([SONAR_KEYS[s] for s in sides])
            for s, meters in zip(sides, vals):
                if meters is not None:
                    self.safe_publish(self._sonar_pubs[s],
                                      Float32(data=float(meters)))
            charge = self._memory.getData(BATTERY_KEY)
            if charge is not None:
                self.safe_publish(self._battery_pub,
                                  Float32(data=float(charge) / 100.0))
            self.safe_publish(self._sound_detect_pub, Bool(data=False))
        except Exception as exc:
            self._log.warning(f"[NaoSensor] intial state failed with: {exc}")

    def _on_button(self, name, value):
        """Callback event bouton tactile"""
        self.safe_publish(self._btn_pubs[name], Bool(data=bool(value)))

    def _on_sonar(self, side, value):
        """Callback event sonar"""
        try:
            self.safe_publish(
                self._sonar_pubs[side], Float32(data=float(value)))
        except (TypeError, ValueError):
            pass

    def _on_battery(self, value):
        """Callback event batterie"""
        self.safe_publish(self._battery_pub, Float32(
            data=float(value) / 100.0))

    def _on_sound_detected(self, value):
        """Callback event son"""
        with self._sound_lock:
            if not self._sound_active:
                self._sound_active = True
                self.safe_publish(self._sound_detect_pub, Bool(data=True))
            if self._silence_timer is not None:
                self._silence_timer.cancel()
            self._silence_timer = threading.Timer(
                SOUND_SILENCE_S, self._on_silence)
            self._silence_timer.daemon = True
            self._silence_timer.start()

    def _on_silence(self):
        """Timer de silence écoulé (0.5s sans son)"""
        with self._sound_lock:
            self._sound_active = False
            self._silence_timer = None
        self.safe_publish(self._sound_detect_pub, Bool(data=False))

    def _on_sound_located(self, loc):
        """Callback event de localisaton de son, publie azimuth, élevation et
           confidence"""
        try:
            if loc and len(loc) >= 2 and loc[1] and len(loc[1]) >= 3:
                self.safe_publish(self._sound_az_pub,
                                  Float32(data=float(loc[1][0])))
                self.safe_publish(self._sound_el_pub,
                                  Float32(data=float(loc[1][1])))
                self.safe_publish(self._sound_conf_pub,
                                  Float32(data=float(loc[1][2])))
        except Exception as exc:
            self._log.warning(
                f"[NaoSensor] localization parse failed with: {exc}")
