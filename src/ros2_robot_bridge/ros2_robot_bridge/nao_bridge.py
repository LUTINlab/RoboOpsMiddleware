#!/usr/bin/env python3
"""
    NAO / Pepper bridge adapter.
    Translates ExecuteCommand action goals into NAOqi service calls via the qi
    SDK.
    Falls back to ROS topics (/ns/speech, /ns/joint_angles, /ns/cmd_vel) when
    qi is unavailable.
"""

import threading
import time
import rclpy
from std_msgs.msg import String
from geometry_msgs.msg import Twist
from naoqi_bridge_msgs.msg import JointAnglesWithSpeed
from ros2_robot_bridge.nao_sensor import NaoSensor
from ros2_robot_bridge.action import ExecuteCommand
from ros2_robot_bridge.base_bridge import RobotBridge, EXCLUSIVE
from rclpy.executors import MultiThreadedExecutor
from ros2_robot_bridge.nao_tables import (
    GESTURES, QT_TO_NAO_MOTION, BEHAVIORS, QT_TO_NAO_BEHAVIOR, LANG_MAP,
    EMOTION_LEDS, LED_GROUPS_NAO, LED_GROUPS_PEPPER, LED_COLOR_NAMES,
    POSTURE_NAMES, WALK_CMDS)

try:
    import qi
    _HAS_QI = True
except ImportError:
    _HAS_QI = False


def _parse_color(color_str):
    """'#RRGGBB', 'RRGGBB', or named color → (r, g, b) int tuple, or None."""
    s = color_str.strip().lower()
    if s in LED_COLOR_NAMES:
        return LED_COLOR_NAMES[s]
    s = s.lstrip("#")
    if len(s) == 6:
        try:
            return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
        except ValueError:
            pass
    return None


class NaoBridge(RobotBridge):
    """
        Bridge adaptateur NAO / Pepper: qi SDK → appels de services NAOqi.
        Traduit les goals ExecuteCommand en NAOqi (ALTextToSpeech, ALMotion,
        ALRobotPosture, ALLeds, ALBehaviorManager, ALAudioDevice)

        Erreurs gérées : 
            - qi SDK absent, ou session échouée -> mode dry-run, les commandes
              sont loggées, speak/walk/joint sont relayés vers des topics ROS2
              de secours
            - Pepper : groupes LED et capteurs adaptés (pas de pieds et
              pas d'oreilles)
            - Reconnexion automatique : keepalive 60s
            - ALAutonomousLife est désactivé pour toute la session, pour éviter 
              tout conflit potentiels avec
    """

    SUPPORTED_TYPES = ("nao", "pepper")

    def __init__(self, id: int, host: str, namespace: str = "",
                 sensors=False, sound_sensitivity=0.5):
        node_name = "nao_bridge_" + str(id)
        super().__init__(node_name, namespace=namespace)

        # NAOqi connection parameters (set from ROS2 launch args)
        # naoqi_host : reconnexion immédiate si changement à chaud
        self.declare_parameter("naoqi_host", host)
        self.declare_parameter("naoqi_port", 9559)
        # tcp or tcps (TLS gateway)
        self.declare_parameter("naoqi_scheme", "tcp")
        self.declare_parameter("naoqi_ssl_cert", "")        # CA cert for tcps
        self.declare_parameter("sensors", sensors)
        self.declare_parameter("sound_sensitivity", sound_sensitivity)

        # Copie locale des paramètres de connexion
        self._host = self.get_parameter("naoqi_host").value
        self._port = self.get_parameter("naoqi_port").value
        self._scheme = self.get_parameter("naoqi_scheme").value
        self._ssl_cert = self.get_parameter("naoqi_ssl_cert").value

        # Session qi et proxy de services NAOqi.
        # Pour chaque proxy None => commandes concernées en dry-run
        # ou fallback sur les topics naoqi_driver2
        self._qi_session = None
        self._sensors = None
        self._audio_proxy = None
        self._posture_proxy = None
        self._leds_proxy = None
        self._motion_proxy = None
        self._tts_proxy = None
        self._anim_proxy = None
        self._behavior_proxy = None

        # behaviors NAOqi en cours (plusieurs possibles en mode PARALLEL)
        self._active_behaviors: set = set()
        self._behavior_lock = threading.Lock()

        # _reconnect_lock : un seul thread de reconnexion à la fois
        # _connect_lock : connect() est unique
        self._reconnect_lock = threading.Lock()
        self._connect_lock = threading.Lock()
        self._keepalive_timer = None    # ping NAOqi 60s, créé à la connexion

        # Topics de fallback utilisés quand NAOqi n'est pas dispo
        self._speech_pub = self.create_publisher(String, "speech", 10)
        self._joint_pub = self.create_publisher(
            JointAnglesWithSpeed, "joint_angles", 10)
        self._cmd_vel_pub = self.create_publisher(Twist, "cmd_vel", 10)
        self.create_subscription(
            String, 'nao_reconnect', self._on_reconnect_cmd, 10)
        self.add_on_set_parameters_callback(self._on_param_change)

        # Capteurs publiés sur un topic ROS2 standard
        if self.get_parameter("sensors").get_parameter_value().bool_value:
            self._sensors = NaoSensor(
                self,
                is_pepper=(self._robot_type == "pepper"),
                sound_sensitivity=self.get_parameter(
                    "sound_sensitivity").get_parameter_value().double_value
            )

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def _on_reconnect_cmd(self, msg: String):
        """Update naoqi_host at runtime via the nao_reconnect topic.

        woz_node publishes here to avoid subprocess DDS discovery issues.
        Message format: 'naoqi_host:<ip>'
        """
        import rclpy.parameter as rp
        key, _, value = msg.data.partition(':')
        if key == 'naoqi_host' and value:
            self.set_parameters([
                rp.Parameter('naoqi_host', rp.Parameter.Type.STRING, value)
            ])

    def _on_param_change(self, params):
        """Reconnect immediately when naoqi_host is changed at runtime."""
        from rcl_interfaces.msg import SetParametersResult
        for p in params:
            if p.name == 'naoqi_host' and self._active:
                new_host = p.value  # rclpy Parameter.value is already a Python str
                if new_host and new_host != self._host:
                    self._host = new_host
                    self.get_logger().info(
                        f'[NaoBridge] naoqi_host → {new_host}, reconnecting'
                    )
                    threading.Thread(target=self._reconnect,
                                     daemon=True).start()
        return SetParametersResult(successful=True)

    def _on_deactivate(self):
        """Clear all proxies so they are not used after deactivation."""
        if self._sensors is not None:
            self._sensors.stop()
        session = self._qi_session
        self._qi_session = None
        if session is not None:
            try:
                if session.isConnected():
                    session.close()
            except Exception as exc:
                self.log_warning(
                    f"[NaoBridge] error closing qi session : {exc}")
        self._posture_proxy = None
        self._leds_proxy = None
        self._motion_proxy = None
        self._tts_proxy = None
        self._behavior_proxy = None
        self._audio_proxy = None

    def connect(self):
        """
            Ouvre la session NAOqi (bloquant), no-op si déjà connecté.
            Également appelé par les reconnexions, et les changements d'hôte à
            chaud.
        """
        with self._connect_lock:
            if self._qi_session is not None:
                return
            self._connect_impl()

    def _connect_impl(self):
        host = self.get_parameter(
            "naoqi_host").get_parameter_value().string_value
        if host:
            self._host = host
        self._port = self.get_parameter(
            "naoqi_port").get_parameter_value().integer_value
        self._scheme = self.get_parameter(
            "naoqi_scheme").get_parameter_value().string_value or "tcp"
        self._ssl_cert = self.get_parameter(
            "naoqi_ssl_cert").get_parameter_value().string_value
        self.get_logger().debug(
            f"[NaoBridge] Connecting to {
                self._scheme}://{self._host}:{self._port}"
        )
        self.get_logger().debug(
            f"[NaoBridge] _HAS_QI={_HAS_QI}"
        )
        self.get_logger().info(
            f"[NaoBridge] connect() called — host={
                self._host}, port={self._port}"
        )

        if not _HAS_QI:
            self.get_logger().warning(
                "[NaoBridge] qi SDK not available — posture/LED commands\
                        disabled."
            )
            return
        try:
            url = f"{self._scheme}://{self._host}:{self._port}"
            if self._scheme == "tcps" and self._ssl_cert:
                app_args = ["nao_bridge", "--qi-url", url,
                            "--qi-ssl-ca-cert", self._ssl_cert]
                app = qi.Application(app_args)
                app.start()
                session = app.session
            else:
                session = qi.Session()
                session.listen("tcp://0.0.0.0:0")
                session.connect(url)
            self._qi_session = session
            self._posture_proxy = session.service("ALRobotPosture")
            self._leds_proxy = session.service("ALLeds")
            self._motion_proxy = session.service("ALMotion")
            self._tts_proxy = session.service("ALTextToSpeech")
            self._behavior_proxy = session.service("ALBehaviorManager")
            self._audio_proxy = session.service("ALAudioDevice")
            try:
                self._anim_proxy = session.service("ALAnimatedSpeech")
            except Exception as exc:
                self._anim_proxy = None
                self.log_warning(
                    f"[NaoBridge] ALAnimatedSpeech non disponible: {exc}")

            # Nettoye tous la queue de TTS des sessions précédentes
            try:
                self._tts_proxy.stopAll()
            except Exception:
                pass
            # Désactive AutonomousLife pour toute la session pour éviter des
            # potentiels conflits avec les mouvements demandés par l'utilisateur
            # N'est (sciemment) pas réactivé à la fin pour des raisons de
            # sécurité du matériel
            try:
                life = session.service("ALAutonomousLife")
                state = life.getState()
                if state != "disabled":
                    life.setState("disabled")
                    self.get_logger().info(
                        f"[NaoBridge] ALAutonomousLife disabled (was '{
                            state}')."
                    )
            except Exception:
                pass

            try:
                speaking = session.service("ALSpeakingMovement")
                speaking.setEnabled(True)
                speaking.setMode("contextual")
                self.get_logger().info(
                    f"[NaoBridge] ALSpeakingMovement enabled "
                    f"({speaking.getMode()}).")
            except Exception as exc:
                self.get_logger().warning(
                    f"[NaoBridge] ALSpeakingMovement unavailable: {exc}")

            # Wake up des moteurs pour que le robot soit prêt dès la connexion
            # établie
            try:
                self._motion_proxy.wakeUp()
            except Exception:
                pass
            self.get_logger().info(
                "[NaoBridge] qi session connected — posture, LED, TTS & \
                        behaviors available."
            )
            if self._sensors is not None:
                self._sensors.start(session)
            if self._keepalive_timer is None:
                self._keepalive_timer = self.create_timer(
                    60.0, self._keepalive)
        except Exception as exc:
            self.get_logger().warning(
                f"[NaoBridge] qi connect failed: {
                    exc} — posture/LED in dry-run mode."
            )
            self._qi_session = None

    def disconnect(self):
        """
            Nettoye les proxy à la déconnexion ou au shutdown
        """
        self._on_deactivate()

    @property
    def connected(self):
        return self._qi_session is not None

    def _after_cmd(self, msg):
        """
            S'assure que AutonomousLife est désactivé après chaque commande.
            Pepper la réactive systématiquement.
        """

        if self._qi_session is None:
            return
        try:
            life = self._qi_session.service("ALAutonomousLife")
            if life.getState() != "disabled":
                life.setState("disabled")
                self.get_logger().info(
                    "[NaoBridge] ALAutonomousLife re-disabled after command.")
        except Exception:
            pass

    def _keepalive(self):
        """
            Ping le qi toutes les 60s afin de garder la connexion TCP vivante,
            reconnecte en cas de déconnexion
        """

        if not self._active or self._qi_session is None:
            return
        try:
            self._tts_proxy.getLanguage()
        except Exception:
            self.get_logger().warning(
                "[NaoBridge] Keepalive failed — reconnecting...")
            threading.Thread(target=self._reconnect, daemon=True).start()
            return
        try:
            life = self._qi_session.service("ALAutonomousLife")
            if life.getState() != "disabled":
                life.setState("disabled")
                self.get_logger().info(
                    "[NaoBridge] ALAutonomousLife re-disabled (was re-enabled \
                            externally).")
        except Exception:
            pass

    def _reconnect(self):
        """
            Nettoye proxy et tente de reconnecter la session (jusqu'à 5 fois)
            Utilise un lock pour prévenir contre des threads de reconnexion
            concurrents.
        """

        if not self._reconnect_lock.acquire(blocking=False):
            return  # reconnect already in progress
        try:
            self._on_deactivate()
            for attempt in range(1, 6):
                try:
                    time.sleep(min(5 * attempt, 30))
                    self.connect()
                    if self._qi_session is not None:
                        self.get_logger().info(
                            "[NaoBridge] Reconnected successfully.")
                        return
                except Exception:
                    pass
                self.get_logger().warning(
                    f"[NaoBridge] Reconnect attempt {attempt}/5 failed.")
            self.get_logger().error(
                "[NaoBridge] Could not reconnect after 5 attempts.")
        finally:
            self._reconnect_lock.release()

    def _is_connection_error(self, exc):
        """
            Vrai si l'erreure ressemble à une connexion TCP interrompue.
        """

        msg = str(exc).lower()
        return any(k in msg for k in (
            "socket", "not connected", "disconnected", "broken pipe",
            "connection reset"
        ))

    # ------------------------------------------------------------------
    # volume
    # ------------------------------------------------------------------

    def do_volume(self, msg: ExecuteCommand.Goal):
        """
            Définie le volume audio via le proxy ALAudioDevice
            (msg.value = 0.0–1.0)
        """

        level = max(0, min(100, int(msg.value * 100)))
        self.get_logger().info(f"[NaoBridge] VOLUME → {level}%")
        if self._audio_proxy is None:
            self.get_logger().warning(
                "[NaoBridge][DRY-RUN] volume command (qi not connected)")
            return
        try:
            self._audio_proxy.setOutputVolume(level)
        except Exception as exc:
            self._on_proxy_error("volume", exc)
            raise

    # ------------------------------------------------------------------
    # speak
    # ------------------------------------------------------------------

    def do_speak(self, msg: ExecuteCommand.Goal):
        """
            Parole controlée via le proxy ALTextToSpeech.
            Bloque jusqu'à la fin de la phrase.
        """

        cancel = self._cancel()
        if not msg.text or cancel.is_set():
            return
        naoqi_lang = LANG_MAP.get(msg.language or "fr-FR", "French")
        text = self.text_with_voices(msg)
        self.get_logger().info(f"[NaoBridge] speak [{naoqi_lang}]: {msg.text}")
        if self._tts_proxy is None:
            out = String()
            out.data = f"\\lang={naoqi_lang}\\ {text}"
            self._speech_pub.publish(out)
            return
        try:
            self._tts_proxy.setLanguage(naoqi_lang)
            # bloquant ; stopAll() le débloque
            if self._anim_proxy is not None:
                self._anim_proxy.say(
                    text, {"bodyLanguageMode": "contextual"}
                )
            else:
                self._tts_proxy.say(text)
        except Exception as exc:
            # exception attendue après interrupt()
            if cancel.is_set():
                return
            self._on_proxy_error("TTS", exc)
            raise

    # ------------------------------------------------------------------
    # move
    # ------------------------------------------------------------------

    def do_move(self, msg: ExecuteCommand.Goal):
        """
            Dispatch : behavior → gesture → walk → posture → joints. Synchrone.
        """
        cancel = self._cancel()
        name = (msg.motion_name or "").strip()
        if not name:
            self.get_logger().warning(
                "[NaoBridge] move: motion_name is empty.")
            return

        # speed <= 0 (ex. 'spd' absent des behaviors WOZ) → vitesse par défaut
        speed = msg.speed if msg.speed > 0 else 0.5
        speed = min(1.0, max(0.1, speed))

        # Raw behavior path escape hatch: "behavior:path/to/behavior"
        if name.lower().startswith("behavior:"):
            self._run_behavior(name[len("behavior:"):], cancel)
            return

        if name.lower() in QT_TO_NAO_BEHAVIOR:
            name = QT_TO_NAO_BEHAVIOR[name.lower()]

        if name.lower() in BEHAVIORS:
            behavior_path = BEHAVIORS[name.lower()]
            self.get_logger().info(f"[NaoBridge] behavior → {behavior_path}")
            self._run_behavior(behavior_path, cancel)
            return

        if name.lower() in QT_TO_NAO_MOTION:
            mapped = QT_TO_NAO_MOTION[name.lower()]
            if mapped is None:
                self.get_logger().debug(
                    f"[NaoBridge] move: '{name}' has no NAO equivalent — \
                            skipped.")
                return
            self.get_logger().debug(f"[NaoBridge] move: '{name}' → '{mapped}'")
            name = mapped

        if name.lower() in GESTURES:
            self.get_logger().info(f"[NaoBridge] gesture → {name}")
            self._execute_gesture(name.lower(), speed, msg, cancel)
            return

        if name.lower() in WALK_CMDS:
            self._do_walk(name.lower(), speed, msg.duration_ms,
                          cancel, msg.execution_mode)
            return

        if name.lower() in POSTURE_NAMES:
            naoqi_name = POSTURE_NAMES[name.lower()]
            if self._posture_proxy is None:
                self.get_logger().warning(
                    f"[NaoBridge][DRY-RUN] posture → {naoqi_name} @ \
                            {speed:.2f} (qi not connected)")
                return
            self.get_logger().info(
                f"[NaoBridge] posture → {naoqi_name} @ {speed:.2f}")
            try:
                ok = self._posture_proxy.goToPosture(naoqi_name, speed)
            except Exception as exc:
                if cancel.is_set():
                    return
                self._on_proxy_error("posture", exc)
                raise
            if ok is False and not cancel.is_set():
                self.get_logger().warning(
                    f"[NaoBridge] posture '{naoqi_name}' not reached.")
            return

        # Raw joint control: "Joint:angle,Joint:angle,…" in radians
        if ":" in name:
            self._do_joint_motion(name, speed, cancel)
            return

        if name.lower().startswith("qt/"):
            self.get_logger().debug(
                f"[NaoBridge] QT-only animation skipped on NAO: '{name}'")
        else:
            raise ValueError(f"Unknown motion_name: '{name}'")

    def _do_walk(self, name, speed, duration_ms, cancel, mode):
        """Marche pendant `duration_ms` (5 s par défaut), interrompable."""
        vx, vy, vth = WALK_CMDS[name]
        vx *= speed
        vy *= speed
        vth *= speed

        if name == "stop":
            if self._motion_proxy is not None:
                self._motion_proxy.stopMove()
            else:
                self._cmd_vel_pub.publish(Twist())
            return

        if duration_ms > 0:
            duration = duration_ms / 1000.0
        elif mode == EXCLUSIVE:
            duration = 5.0
        else:
            duration = None
        dur_label = f"{
            duration:.2f}s" if duration is not None else "cancel/interrupt"
        self.get_logger().debug(
            f"[NaoBridge] walk '{name}' → vx={
                vx:.3f} vy={vy:.3f} vth={vth:.3f} "
            f"for {dur_label}")

        if self._motion_proxy is not None:
            try:
                self._motion_proxy.wakeUp()
                self._motion_proxy.setStiffnesses("Body", 1.0)
                if self._posture_proxy is not None:
                    self._posture_proxy.goToPosture("Stand", 0.5)
                if cancel.is_set():
                    return
                self._motion_proxy.moveInit()
                if cancel.is_set():
                    return
                self._motion_proxy.moveToward(vx, vy, vth)
                if duration is None:
                    cancel.wait()
                else:
                    cancel.wait(duration)
            except Exception as exc:
                if not cancel.is_set():
                    self._on_proxy_error("walk", exc)
                    raise
            finally:
                try:
                    self._motion_proxy.stopMove()
                except Exception:
                    pass
        else:
            twist = Twist()
            twist.linear.x = vx
            twist.linear.y = vy
            twist.angular.z = vth
            self._cmd_vel_pub.publish(twist)
            try:
                cancel.wait(duration)
            finally:
                self._cmd_vel_pub.publish(Twist())

    def _do_joint_motion(self, name, speed, cancel):
        """Mouvement de joints bruts, synchrone."""
        pairs = [p.strip().split(":") for p in name.split(",")]
        if any(len(p) != 2 for p in pairs):
            raise ValueError(f"Invalid joint format: '{name}'")
        joint_names = [p[0].strip() for p in pairs]
        joint_angles = [float(p[1].strip()) for p in pairs]
        if not all(joint_names):
            raise ValueError("Empty joint name.")

        if self._motion_proxy is not None:
            try:
                # Bloquant jusqu'à la fin de l'interpolation
                self._motion_proxy.angleInterpolationWithSpeed(
                    joint_names, joint_angles, speed)
            except Exception as exc:
                if cancel.is_set():
                    return
                self._on_proxy_error("joint motion", exc)
                raise
        else:
            jmsg = JointAnglesWithSpeed()
            jmsg.joint_names = joint_names
            jmsg.joint_angles = joint_angles
            jmsg.speed = speed
            jmsg.relative = 0
            self._joint_pub.publish(jmsg)
        self.get_logger().debug(
            f"[NaoBridge] joints: {name} @ speed={speed:.2f}")

    def _run_behavior(self, behavior_path, cancel):
        """Run an installed NAOqi behavior ; bloque jusqu'à sa fin ou son interruption."""
        if self._behavior_proxy is None:
            self.get_logger().warning(
                f"[NaoBridge][DRY-RUN] behavior '{behavior_path}'")
            return
        if cancel.is_set():
            return
        if not self._behavior_proxy.isBehaviorInstalled(behavior_path):
            raise RuntimeError(f"Behavior '{behavior_path}' is not installed.")

        with self._behavior_lock:
            self._active_behaviors.add(behavior_path)
        try:
            self.get_logger().debug(
                f"[NaoBridge] Running behavior: {behavior_path}")
            self._behavior_proxy.runBehavior(behavior_path)   # bloquant
        except Exception as exc:
            if not cancel.is_set():       # après interrupt(), l'exception est attendue
                self._on_proxy_error("behavior", exc)
                raise
        finally:
            with self._behavior_lock:
                self._active_behaviors.discard(behavior_path)
            try:
                self._behavior_proxy.stopBehavior(behavior_path)
            except Exception:
                pass

    def _run_steps(self, steps, speed, cancel):
        """Exécute des steps (joints, angles, speed, pause). False si interrompu."""
        for joint_names, joint_angles, step_speed, pause in steps:
            if cancel.is_set():
                return False
            effective_speed = min(speed, 1.0)
            if self._motion_proxy is not None:
                try:
                    self._motion_proxy.angleInterpolationWithSpeed(
                        list(joint_names),
                        [float(a) for a in joint_angles],
                        effective_speed,
                    )
                except Exception as exc:
                    if cancel.is_set():   # killAll() après interrupt()
                        return False
                    self._on_proxy_error("motion", exc)
                    raise
            else:
                jmsg = JointAnglesWithSpeed()
                jmsg.joint_names = joint_names
                jmsg.joint_angles = [float(a) for a in joint_angles]
                jmsg.speed = effective_speed
                jmsg.relative = 0
                self._joint_pub.publish(jmsg)
            if pause > 0 and cancel.wait(pause / speed):
                return False
        return True

    @staticmethod
    def _gesture_joints(gesture):
        """Collect all joint names used by a gesture (for selective stiffening)."""
        joints = set()
        steps = gesture if isinstance(gesture, list) else (
            gesture.get("init", []) + gesture.get("loop", []) +
            gesture.get("cleanup", [])
        )
        for joint_names, *_ in steps:
            joints.update(joint_names)
        return list(joints)

    def _execute_gesture(self, name, speed, msg, cancel):
        """Gesture synchrone.

        Gesture en boucle : tourne jusqu'à cancel, ou jusqu'à `duration_ms` si fourni.
        Un goal EXCLUSIVE sans durée est borné à 5 s (sinon le programme resterait
        bloqué sur ce bloc), les autres modes bouclent jusqu'à annulation / préemption.
        """
        if self._motion_proxy is not None:
            self._motion_proxy.wakeUp()
            used_joints = self._gesture_joints(GESTURES[name])
            self._motion_proxy.setStiffnesses(
                used_joints, [1.0] * len(used_joints))

        gesture = GESTURES[name]
        if isinstance(gesture, list):
            self._run_steps(gesture, speed, cancel)
            return

        if msg.duration_ms > 0:
            max_s = msg.duration_ms / 1000.0
        elif msg.execution_mode == EXCLUSIVE:
            max_s = 5.0
        else:
            max_s = None
        deadline = None if max_s is None else time.monotonic() + max_s

        if not self._run_steps(gesture["init"], speed, cancel):
            return
        while not cancel.is_set() and (deadline is None or time.monotonic() < deadline):
            if not self._run_steps(gesture["loop"], speed, cancel):
                break
        # Le cleanup est exécuté même après annulation
        self._run_steps(gesture["cleanup"], speed, threading.Event())

    # ------------------------------------------------------------------
    # display
    # ------------------------------------------------------------------

    def do_display(self, msg: ExecuteCommand.Goal):
        """LEDs par led_name+color, ou par émotion. Dure le temps du fade."""
        cancel = self._cancel()
        duration = max(0.5, msg.duration_ms /
                       1000.0) if msg.duration_ms > 0 else 3.0
        dur_label = f"{duration:.2f}s"

        if msg.led_name:
            group_key = msg.led_name.lower().strip()
            color_str = (msg.color or "white").strip()
            led_map = LED_GROUPS_PEPPER if self._robot_type == "pepper" else LED_GROUPS_NAO
            naoqi_group = led_map.get(group_key)
            if naoqi_group is None:
                raise ValueError(
                    f"unknown led_name '{group_key}'. Valid: {', '.join(led_map.keys())}")
            rgb = _parse_color(color_str)
            if rgb is None:
                raise ValueError(
                    f"unknown color '{color_str}'. Use '#RRGGBB' or a named color.")
            r, g, b = rgb
            groups = (naoqi_group,)
            label = f"led '{group_key}' ({naoqi_group}) → #{
                r:02X}{g:02X}{b:02X}"
        else:
            emotion = (msg.emotion or "neutral").lower().strip()
            rgb_f = EMOTION_LEDS.get(emotion, EMOTION_LEDS["neutral"])
            r = int(rgb_f[0] * 255) & 0xFF
            g = int(rgb_f[1] * 255) & 0xFF
            b = int(rgb_f[2] * 255) & 0xFF
            groups = (
                ("FaceLeds", "ShoulderLeds") if self._robot_type == "pepper"
                else ("FaceLeds", "ChestLeds")
            )
            label = f"'{emotion}' → {'+'.join(groups)} RGB=({r},{g},{b})"

        color_int = (r << 16) | (g << 8) | b
        if self._leds_proxy is None:
            self.get_logger().warning(
                f"[NaoBridge][DRY-RUN] display {label} for {dur_label} (qi not connected)")
            return
        self.get_logger().debug(
            f"[NaoBridge] display {label} for {dur_label}")

        # Tous les groupes en parallèle (qi futures), puis attente interrompable
        futures = []
        for group in groups:
            try:
                futures.append(self._leds_proxy.fadeRGB(
                    group, color_int, duration, _async=True))
            except Exception as exc:
                self.get_logger().warning(
                    f"[NaoBridge] LED group '{group}' not available: {exc}")
        while futures and not cancel.wait(0.05):
            futures = [f for f in futures if not f.isFinished()]
        for f in futures:                    # annulé avant la fin du fade
            try:
                f.cancel()
            except Exception:
                pass

    # ------------------------------------------------------------------
    # relax / stiffen
    # ------------------------------------------------------------------

    # NAOqi body-part names accepted by ALMotion.setStiffnesses
    _STIFFNESS_PARTS = {
        "body":              "Body",
        "head":              "Head",
        "larm":              "LArm",
        "rarm":              "RArm",
        "left_arm":          "LArm",
        "right_arm":         "RArm",
        "arms":              "Arms",
        "lhand":             "LHand",
        "rhand":             "RHand",
        "left_hand":         "LHand",
        "right_hand":        "RHand",
        "lleg":              "LLeg",
        "rleg":              "RLeg",
        "left_leg":          "LLeg",
        "right_leg":         "RLeg",
        "legs":              "Legs",
        # Arm without hand (shoulder + elbow + wrist only)
        "larm_no_hand":      ["LShoulderPitch", "LShoulderRoll", "LElbowYaw",
                              "LElbowRoll", "LWristYaw"],
        "rarm_no_hand":      ["RShoulderPitch", "RShoulderRoll", "RElbowYaw",
                              "RElbowRoll", "RWristYaw"],
        "left_arm_no_hand":  ["LShoulderPitch", "LShoulderRoll", "LElbowYaw",
                              "LElbowRoll", "LWristYaw"],
        "right_arm_no_hand": ["RShoulderPitch", "RShoulderRoll", "RElbowYaw",
                              "RElbowRoll", "RWristYaw"],
        "arms_no_hand":      ["LShoulderPitch", "LShoulderRoll", "LElbowYaw",
                              "LElbowRoll", "LWristYaw",
                              "RShoulderPitch", "RShoulderRoll", "RElbowYaw",
                              "RElbowRoll", "RWristYaw"],
    }

    def do_stiffness(self, msg: ExecuteCommand.Goal, stiff: bool):
        """
            Définie la stiffness à 0 (relax) ou 1 (stiffen) pour l'articulation
            spécifiée.
        """

        part_key = (msg.motion_name or "body").strip().lower()
        naoqi_part = self._STIFFNESS_PARTS.get(part_key, part_key)
        value = 1.0 if stiff else 0.0
        label = "stiffen" if stiff else "relax"
        self.get_logger().debug(
            f"[NaoBridge] {label} → {naoqi_part} (stiffness={value})")
        if self._motion_proxy is None:
            self.get_logger().warning(
                f"[NaoBridge][DRY-RUN] {label} '{naoqi_part}' \
                        (qi not connected)")
            return
        try:
            # Full-body relax: rest() so Pepper's safety system cooperates
            # (setStiffnesses("Body", 0.0) is silently blocked while standing).
            if value == 0.0 and naoqi_part == "Body":
                self._motion_proxy.rest()
            else:
                self._motion_proxy.setStiffnesses(naoqi_part, value)
            self.get_logger().debug(
                f"[NaoBridge] {label} '{naoqi_part}' done.")
        except Exception as exc:
            self._on_proxy_error("stiffness", exc)
            raise

    # ------------------------------------------------------------------
    # interruption (par canal) + helpers
    # ------------------------------------------------------------------

    def interrupt(self, channel: str):
        """
            Arrête réellement le robot sur ce canal (best-effort, ne lève
            jamais d'exception).
        """

        self.get_logger().debug(f"[NaoBridge] interrupt '{channel}'")
        if channel == "speech":
            self._safe("TTS stopAll", lambda: self._tts_proxy.stopAll())
        elif channel == "motion":
            self._safe("posture stopMove",
                       lambda: self._posture_proxy.stopMove())
            self._safe("stopMove", lambda: self._motion_proxy.stopMove())
            self._safe("killAll", lambda: self._motion_proxy.killAll())
            with self._behavior_lock:
                paths = list(self._active_behaviors)
            for path in paths:
                self._safe(f"stopBehavior {path}",
                           lambda p=path: self._behavior_proxy.stopBehavior(p))
        # "display" : l'attente du fade est interrompue par l'Event cancel de do_display

    def _after_channel_stop(self, channel: str):
        """
            Remise à l'état neutre après un arrêt explicite d'un canal
            (boutons Stop, arrêt d'urgence). Pas à chaque interrupt : une
            préemption de marche ne doit pas relever le robot.
              motion  : posture Stand (killAll peut laisser une posture bancale)
              display : LEDs en 'neutral'
              speech  : rien à faire
        """
        if channel == "motion":
            goal = ExecuteCommand.Goal()
            goal.motion_name = "Stand"
            goal.speed = 0.5
            goal.duration_ms = 500
            self._safe("goto stand", lambda: self.do_move(goal))
        elif channel == "display":
            goal = ExecuteCommand.Goal()
            goal.emotion = "neutral"
            goal.duration_ms = 500
            self._safe("display neutral", lambda: self.do_display(goal))

    def _cancel(self):
        """
            Event d'annulation du goal en cours (posé par base_bridge, propre
            au thread).
        """

        return self._get_cancel_event() or threading.Event()

    def _safe(self, label, fn):
        try:
            fn()
        except Exception as exc:
            self.get_logger().debug(f"[NaoBridge] {label} failed: {exc}")

    def _on_proxy_error(self, what, exc):
        self.get_logger().error(f"[NaoBridge] {what} error: {exc}")
        if self._is_connection_error(exc):
            threading.Thread(target=self._reconnect, daemon=True).start()


def main(args=None):
    rclpy.init(args=args)
    node = NaoBridge(0, "192.168.1.100")
    threading.Thread(target=node.connect, daemon=True).start()
    # MultiThreaded obligatoire : les execute_callback sont bloquants
    executor = MultiThreadedExecutor(num_threads=8)
    executor.add_node(node)
    try:
        executor.spin()
    except KeyboardInterrupt:
        pass
    finally:
        node.destroy_node()
        executor.shutdown()
        rclpy.try_shutdown()


if __name__ == "__main__":
    main()
