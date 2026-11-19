#!/usr/bin/env python3
# QTrobot bridge adapter.
# Translates ExecuteCommand action goals into QTrobot ROS1 calls
# forwarded over rosbridge (roslibpy).

import math
import rclpy
import threading
import time

from ros2_robot_bridge.action import ExecuteCommand
from ros2_robot_bridge.base_bridge import RobotBridge, EXCLUSIVE
from ros2_robot_bridge.qt_motion_tables import (QT_TOPICS, QT_JOINT_TOPICS,
                                                QT_JOINT_ORDER, QT_MOTION_MAP,
                                                QT_CUSTOM_GESTURES,
                                                QT_EMOTION_MAP)
from ros2_robot_bridge.qt_sensor import QTSensor

try:
    import roslibpy
    _HAS_ROSLIBPY = True
except ImportError:
    _HAS_ROSLIBPY = False


# Same walk names as NaoBridge.WALK_CMDS (used by the WOZ joystick + buttons).
# QTrobot has no locomotion: recognized so we can cleanly skip instead of
# failing on a bogus "QT/walk_forward" gesture.
WALK_CMDS = {
    "walk_forward", "walk_backward", "walk_left", "walk_right",
    "turn_left", "turn_right", "stop",
}

# Rough TTS duration estimate (chars/second). The QTrobot interface gives no
# end-of-speech feedback, so blocking speech waits this long, interruptibly.
SPEECH_CHARS_PER_SEC = 15.0


class QTBridge(RobotBridge):
    """QTrobot bridge adapter: roslibpy WebSocket → QTrobot ROS1 topics/services."""

    SUPPORTED_TYPES = ("qtrobot",)

    def __init__(self, id: int, host: str, namespace: str = "",
                 port: int = 9090, version: str = "qt1"):
        node_name = "qt_bridge_" + str(id)
        super().__init__(node_name, namespace=namespace)

        self.declare_parameter("qt_host", host)
        self.declare_parameter("qt_port", port)
        self.declare_parameter("sensors", False)
        self.declare_parameter("sound_sensitivity", 0.5)

        self._host = host
        self._port = port
        self._version = version          # "qt1" | "qt2", clé de QT_TOPICS

        self._client = None
        self._pubs: dict = {}
        self._sensor = None
        self._joint_positions: dict = {}
        self._joint_names_logged = False
        self._connect_lock = threading.Lock()
        self._tts_lang = None            # dernière langue configurée sur le robot

        if self.get_parameter("sensors").get_parameter_value().bool_value:
            self._sensor = QTSensor(self)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    @property
    def connected(self):
        c = self._client
        return c is not None and c.is_connected

    def _on_deactivate(self):
        """Clear publisher cache on deactivation."""
        if self._sensor is not None:
            self._sensor.stop()
        self._pubs.clear()
        self._joint_names_logged = False
        self._tts_lang = None

    def connect(self):
        """Point d'entrée public : ne connecte qu'une fois."""
        with self._connect_lock:
            if self.connected:
                return
            self._connect_impl()

    def _connect_impl(self):
        """Open the roslibpy WebSocket connection to QTrobot's rosbridge server."""
        host = self.get_parameter("qt_host").get_parameter_value().string_value
        if host:
            self._host = host
        self._port = self.get_parameter(
            "qt_port").get_parameter_value().integer_value
        self._on_deactivate()

        if not _HAS_ROSLIBPY:
            self.get_logger().warning(
                "[QtBridge] roslibpy not installed — dry-run mode.")
            return
        try:
            self.get_logger().info(
                f"[QtBridge] Connecting to rosbridge @ {self._host}:{self._port} ...")
            client = roslibpy.Ros(host=self._host, port=self._port)
            client.on_ready(self._on_connected)
            self._client = client            # avant run() : _on_connected l'utilise
            client.run()
        except Exception as exc:
            self.get_logger().error(f"[QtBridge] Could not connect: {exc}")
            try:
                self._client.terminate()
            except Exception:
                pass
            self._client = None

    def disconnect(self):
        """Terminate the roslibpy WebSocket cleanly."""
        if self._sensor is not None:
            self._sensor.stop()

        if self._client:
            try:
                self._client.terminate()
            except Exception:
                pass
            self._client = None
        self._on_deactivate()

    def _on_connected(self):
        """Called by roslibpy when the WebSocket is ready; log topics, subscribe to joints."""
        self.get_logger().info(
            f"[QtBridge] rosbridge CONNECTED @ {self._host}:{self._port}"
        )

        def _log_topics(result):
            try:
                topic_list = result["topics"]
                type_list = result.get("types", [])
            except (KeyError, TypeError):
                topic_list = list(result)
                type_list = []
            cmd_topics = list(QT_JOINT_TOPICS.values())
            self.get_logger().info(
                "[QtBridge] Available topics:\n" +
                "\n".join(f"  {t}" for t in sorted(topic_list))
            )
            for t, tp in zip(topic_list, type_list):
                if t in cmd_topics:
                    self.get_logger().info(
                        f"[QtBridge] command topic type → {t} : {tp}")

        def _log_services(result):
            try:
                svc_list = result["services"]
            except (KeyError, TypeError):
                svc_list = list(result)
            qt_svcs = [s for s in sorted(svc_list) if "qt" in s.lower()]
            self.get_logger().info(
                "[QtBridge] QT services:\n" +
                "\n".join(f"  {s}" for s in qt_svcs)
            )

        self._client.get_topics(_log_topics)
        self._client.get_services(_log_services)

        # Subscribe to joint states only to learn the joint names at startup.
        # We do NOT use the feedback positions as fallback values because the robot
        # publishes them in radians while our commands are in degrees — mixing units
        # causes unspecified joints to snap to ~0° on every partial command.
        # Instead, _pub_joint_trajectory() records what it commanded so fallbacks
        # always stay in degrees.
        def _on_joint_state(msg):
            if not self._joint_names_logged:
                self._joint_names_logged = True
                self.get_logger().info(
                    f"[QtBridge] Joint names on robot: {msg.get('name', [])}"
                )
        try:
            sub = roslibpy.Topic(
                self._client, "/qt_robot/joints/state", "sensor_msgs/JointState"
            )
            sub.subscribe(_on_joint_state)
        except Exception as exc:
            self.get_logger().warning(
                f"[QtBridge] joint state subscribe failed: {exc}")

        # Log available gestures at startup
        def _log_gestures(result):
            self.get_logger().info(
                f"[QtBridge] Gesture list response: {result}")
        try:
            svc = roslibpy.Service(
                self._client, "/qt_robot/gesture/list", "std_srvs/Trigger"
            )
            svc.call(roslibpy.ServiceRequest(), _log_gestures, _log_gestures)
        except Exception as exc:
            self.get_logger().warning(
                f"[QtBridge] gesture/list call failed: {exc}")

        # Send robot to home position
        try:
            home_svc = roslibpy.Service(
                self._client, "/qt_robot/motors/home", "std_srvs/Trigger"
            )
            home_svc.call(
                roslibpy.ServiceRequest(),
                lambda r: self.get_logger().info(
                    f"[QtBridge] motors/home: {r}"),
                lambda e: self.get_logger().warning(
                    f"[QtBridge] motors/home error: {e}"),
            )
        except Exception as exc:
            self.get_logger().warning(
                f"[QtBridge] motors/home call failed: {exc}")

        # Pre-advertise joint command topics so the first publish is instant
        for group_key, topic_name in QT_JOINT_TOPICS.items():
            key = f"traj_{group_key}"
            if key not in self._pubs:
                t = roslibpy.Topic(
                    self._client, topic_name, "std_msgs/Float64MultiArray"
                )
                t.advertise()
                self._pubs[key] = t
                self.get_logger().info(
                    f"[QtBridge] pre-advertised {topic_name}")

        if self._sensor is not None:
            self._sensor.start(self._client)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _pub_ros1(self, key, payload):
        """Publish a String message to the versioned QTrobot topic for `key`."""
        if not self.connected:
            self.get_logger().warning(
                f"[QtBridge][DRY-RUN] {key} → {payload} (not connected)")
            return
        if key not in self._pubs:
            self._pubs[key] = roslibpy.Topic(
                self._client, QT_TOPICS[self._version][key], "std_msgs/String"
            )
        self._pubs[key].publish(roslibpy.Message(payload))

    def _safe_pub(self, key, payload):
        """Best-effort publish : ne lève jamais, loggue l'échec."""
        try:
            self._pub_ros1(key, payload)
        except Exception as exc:
            self.get_logger().warning(
                f"[QtBridge] publish {key} failed: {exc}")

    def _call_service(self, name, srv_type, payload):
        """Synchronous roslibpy service call → response dict, or None."""
        if not self.connected:
            self.get_logger().warning(
                f"[QtBridge][DRY-RUN] {name} {payload} (not connected)")
            return None
        return roslibpy.Service(
            self._client, name, srv_type
        ).call(roslibpy.ServiceRequest(payload))

    def _safe_call(self, name, srv_type, payload, label=None):
        """Best-effort service call : ne lève jamais, loggue l'échec."""
        try:
            return self._call_service(name, srv_type, payload)
        except Exception as exc:
            self.get_logger().warning(
                f"[QtBridge] {label or name} call failed: {exc}")
            return None

    def _pub_joint_trajectory(self, group_key, joints, angles):
        """Send a Float64MultiArray to the given joint group topic in fixed positional order."""
        if not self.connected:
            return
        topic_name = QT_JOINT_TOPICS[group_key]
        order = QT_JOINT_ORDER[group_key]
        requested = dict(zip(joints, angles))
        # Unspecified joints fall back to the last value WE commanded (degrees), not the
        # robot's JointState feedback (which is in radians). Without this, a partial command
        # like "LeftShoulderRoll:120" would send the other two joints to ~0° (radian values
        # misread as degrees), causing the arm to wiggle unpredictably on every call.
        data = [requested.get(j, self._joint_positions.get(j, 0.0))
                for j in order]
        # Immediately record what we commanded so future fallbacks use degree values.
        for j, v in zip(order, data):
            self._joint_positions[j] = v
        key = f"traj_{group_key}"
        if key not in self._pubs:
            t = roslibpy.Topic(self._client, topic_name,
                               "std_msgs/Float64MultiArray")
            t.advertise()
            self._pubs[key] = t
        self._pubs[key].publish(roslibpy.Message({
            "layout": {"dim": [], "data_offset": 0},
            "data": data,
        }))

    # NAO joint names → QTrobot joint names
    _NAO_TO_QT_JOINT = {
        "LShoulderPitch": "LeftShoulderPitch",
        "LShoulderRoll":  "LeftShoulderRoll",
        "LElbowRoll":     "LeftElbowRoll",
        "LElbowYaw":      "LeftElbowYaw",
        "RShoulderPitch": "RightShoulderPitch",
        "RShoulderRoll":  "RightShoulderRoll",
        "RElbowRoll":     "RightElbowRoll",
        "RElbowYaw":      "RightElbowYaw",
    }

    def _cancel(self):
        """Event d'annulation du goal en cours (posé par base_bridge, propre au thread)."""
        return self._get_cancel_event() or threading.Event()

    # ------------------------------------------------------------------
    # speak
    # ------------------------------------------------------------------

    def do_speak(self, msg: ExecuteCommand.Goal):
        """Speaks via /qt_robot/speech/say and blocks until the estimated end."""
        cancel = self._cancel()
        if not msg.text or cancel.is_set():
            return
        lang = msg.language or "fr-FR"
        self.get_logger().info(f"[QtBridge] speak [{lang}]: {msg.text}")

        # Configure TTS language lazily (service /qt_robot/speech/config).
        if lang and lang != self._tts_lang:
            if self._safe_call(
                "/qt_robot/speech/config", "qt_robot_interface/speech_config",
                {"language": lang}, label="speech/config",
            ) is not None:
                self._tts_lang = lang

        if not self.connected:
            self.get_logger().warning(
                "[QtBridge][DRY-RUN] speak (not connected)")
            return
        try:
            self._pub_ros1("speech", {"data": msg.text})
        except Exception as exc:
            if cancel.is_set():
                return
            raise

        # Estimate duration since QT provides no TTS completion feedback
        duration = max(1.0, len(msg.text) / SPEECH_CHARS_PER_SEC)
        self.get_logger().info(
            f"[QtBridge] speak: estimated {duration:.2f}s for {len(msg.text)} chars")
        if cancel.wait(duration):
            # Preempted / cancelled → stop TTS
            self._safe_pub("speech", {"data": ""})

    # ------------------------------------------------------------------
    # move
    # ------------------------------------------------------------------

    def _do_joint_control(self, spec, speed):
        """Parse 'Joint:angle,…' spec (degrees) and dispatch to the joint group topics."""
        head_joints, head_angles = [], []
        left_joints, left_angles = [], []
        right_joints, right_angles = [], []
        cancel = self._get_cancel_event()
        for token in spec.split(","):
            token = token.strip()
            if ":" not in token:
                continue
            joint, angle_str = token.split(":", 1)
            joint = self._NAO_TO_QT_JOINT.get(joint.strip(), joint.strip())
            try:
                angle = float(angle_str.strip())
            except ValueError:
                self.get_logger().warning(
                    f"[QtBridge] joint parse error: '{token}'")
                continue
            angle = math.degrees(angle)
            if joint.startswith("Head"):
                head_joints.append(joint)
                head_angles.append(angle)
            elif joint.startswith("Left"):
                left_joints.append(joint)
                left_angles.append(angle)
            elif joint.startswith("Right"):
                right_joints.append(joint)
                right_angles.append(angle)
            else:
                self.get_logger().warning(
                    f"[QtBridge] unknown joint group for '{joint}'")
        for topic_key, joints, angles in [
            ("head",  head_joints,  head_angles),
            ("left",  left_joints,  left_angles),
            ("right", right_joints, right_angles),
        ]:
            if joints:
                self.get_logger().info(
                    f"[QtBridge] joint → {topic_key}: {
                        dict(zip(joints, angles))}"
                )
                self._pub_joint_trajectory(topic_key, joints, angles)

    def _do_custom_gesture(self, steps: list, cancel_event=None):
        """Execute a QT_CUSTOM_GESTURES sequence: send joint positions step by step."""
        for joints, hold in steps:
            if cancel_event is not None and cancel_event.is_set():
                return

            head_j, head_a = [], []
            left_j, left_a = [], []
            right_j, right_a = [], []
            for joint, angle in joints.items():
                if joint.startswith("Head"):
                    head_j.append(joint)
                    head_a.append(angle)
                elif joint.startswith("Left"):
                    left_j.append(joint)
                    left_a.append(angle)
                elif joint.startswith("Right"):
                    right_j.append(joint)
                    right_a.append(angle)
            for key, jl, al in [("head", head_j, head_a),
                                ("left", left_j, left_a),
                                ("right", right_j, right_a)]:
                if jl:
                    self._pub_joint_trajectory(key, jl, al)
            if cancel_event is not None:
                if cancel_event.wait(hold):
                    return
            else:
                time.sleep(hold)

    def do_move(self, msg: ExecuteCommand.Goal):
        """Dispatch: walk skip → joints → custom gesture → gesture service. Blocking."""
        raw = (msg.motion_name or "").strip()
        if not raw:
            self.get_logger().warning("[QtBridge] move: motion_name is empty.")
            return

        cancel_event = self._get_cancel_event()

        if cancel_event is not None and cancel_event.is_set():
            return

        # QTrobot has no locomotion — skip cleanly (same names as the NAO bridge).
        if raw.lower() in WALK_CMDS:
            self.get_logger().info(
                f"[QtBridge] move: '{
                    raw}' — QTrobot has no locomotion, skipped.")
            return

        # Direct joint control: "Joint:angle,Joint:angle,..."
        if ":" in raw:
            self._do_joint_control(raw, msg.speed)
            return

        # Custom joint-keyframe gestures (checked before QT_MOTION_MAP)
        if raw.lower() in QT_CUSTOM_GESTURES:
            steps = QT_CUSTOM_GESTURES[raw.lower()]
            self.get_logger().info(f"[QtBridge] move (custom gesture): {raw}")
            self._do_custom_gesture(steps, cancel_event)
            return

        # Translate universal/NAO names to QTrobot names via QT_MOTION_MAP
        if raw.lower() in QT_MOTION_MAP:
            qt_name = QT_MOTION_MAP[raw.lower()]
            if qt_name is None:
                self.get_logger().info(
                    f"[QtBridge] move: '{
                        raw}' has no QTrobot equivalent — skipped."
                )
                return
            # The mapped name may itself be a custom gesture (e.g. "hoora" → joint sequence)
            if qt_name in QT_CUSTOM_GESTURES:
                steps = QT_CUSTOM_GESTURES[qt_name]
                self.get_logger().info(
                    f"[QtBridge] move (custom gesture via map): {qt_name}")
                self._do_custom_gesture(steps, cancel_event)
                return
            # "@" prefix = absolute path (custom package); strip "@", no "QT/" prepend
            name = qt_name[1:] if qt_name.startswith("@") else f"QT/{qt_name}"
        elif "/" not in raw:
            # Unknown name without a slash → assume top-level QTrobot gesture
            name = f"QT/{raw}"
        else:
            name = raw

        self.get_logger().info(f"[QtBridge] move (gesture service): {name}")

        if cancel_event is not None and cancel_event.is_set():
            return

        try:
            result = self._call_service(
                "/qt_robot/gesture/play", "qt_gesture_controller/gesture_play",
                {"name": name},
            )
        except Exception as exc:
            if cancel_event is not None and cancel_event.is_set():
                return
            self.get_logger().error(
                f"[QtBridge] gesture service call failed: {exc}")
            raise

        # The gesture play service returns as soon as it finishes; if no feedback
        # is ever received, bounded wait so an EXCLUSIVE goal can't be held forever
        if result is None and msg.execution_mode == EXCLUSIVE:
            cancel_event.wait(5.0)

    # ------------------------------------------------------------------
    # display
    # ------------------------------------------------------------------

    def do_display(self, msg: ExecuteCommand.Goal):
        """Show emotion, image, or skip LED requests (not supported on QT)."""
        cancel = self._cancel()

        if msg.led_name:
            self.get_logger().info(
                f"[QtBridge] display led '{msg.led_name}' color='{msg.color}' "
                "— not supported on QTrobot, skipped."
            )
            return

        if msg.image_path:
            self.get_logger().info(
                f"[QtBridge] display image: {msg.image_path}")
            result = self._safe_call(
                "/qt_robot/emotion/show", "qt_robot_interface/emotion_show",
                {"name": msg.image_path}, label="image display",
            )
            if result is not None and not result.get("status"):
                self.get_logger().warning(
                    "[QtBridge] image display returned status=False. "
                    "Check that the image exists on the robot.")
            return

        if msg.emotion:
            raw_emotion = msg.emotion.strip()
            if '/' in raw_emotion:
                # Raw QT emotion path (e.g. 'QT/showing_smile' from WOZ interface) — use as-is
                emotion_path = raw_emotion
            else:
                emotion_key = raw_emotion.lower()
                if emotion_key not in QT_EMOTION_MAP:
                    valid = ', '.join(QT_EMOTION_MAP.keys())
                    raise ValueError(
                        f"unknown emotion '{emotion_key}'. Valid: {valid}")
                emotion_path = f"QT/{QT_EMOTION_MAP[emotion_key]}"
            duration_ms = msg.duration_ms
            self.get_logger().info(
                f"[QtBridge] display emotion: {emotion_path}"
                + (f" for {duration_ms}ms" if duration_ms > 0 else "")
            )

            if not self.connected:
                self.get_logger().warning(
                    "[QtBridge][DRY-RUN] display emotion (not connected)")
                return
            try:
                result = self._call_service(
                    "/qt_robot/emotion/show", "qt_robot_interface/emotion_show",
                    {"name": emotion_path},
                )
            except Exception as exc:
                if cancel.is_set():
                    return
                raise
            if result is not None and not result.get("status"):
                self.get_logger().warning(
                    f"[QtBridge] emotion '{
                        emotion_path}' returned status=False. "
                    "Check that the emotion file exists on the robot.")

            # Interruptible hold, then stop on the display channel
            if duration_ms > 0:
                cancel.wait(duration_ms / 1000.0)
                self._stop_emotion()

    def _stop_emotion(self):
        self._safe_call(
            "/qt_robot/emotion/stop", "std_srvs/Trigger", {},
            label="emotion stop",
        )
        self.get_logger().info("[QtBridge] emotion stopped.")

    # ------------------------------------------------------------------
    # volume
    # ------------------------------------------------------------------

    def do_volume(self, msg: ExecuteCommand.Goal):
        """Set speaker volume via /qt_robot/setting/setVolume (msg.value = 0.0–1.0)."""
        cancel = self._cancel()
        level = max(0, min(100, int(msg.value * 100)))
        self.get_logger().info(f"[QtBridge] VOLUME → {level}%")
        if not self.connected:
            self.get_logger().warning(
                "[QtBridge][DRY-RUN] volume command (not connected)")
            return
        try:
            self._call_service(
                "/qt_robot/setting/setVolume",
                "qt_robot_interface/setting_setVolume",
                {"volume": level},
            )
        except Exception as exc:
            if cancel.is_set():
                return
            self.get_logger().error(
                f"[QtBridge] setVolume failed: {exc} — verify the service "
                "type/arg with: rosservice info /qt_robot/setting/setVolume")

    # ------------------------------------------------------------------
    # interruption (par canal)
    # ------------------------------------------------------------------

    def interrupt(self, channel: str):
        """Arrête réellement le robot sur ce canal (best-effort, ne lève jamais)."""
        self.get_logger().info(f"[QtBridge] interrupt '{channel}'")
        if channel == "speech":
            # Empty text: stops the current TTS
            self._safe_pub("speech", {"data": ""})
        elif channel == "motion":
            # Pas d'API QT standard pour couper un geste déjà lancé ; les
            # gestes custom s'arrêtent via leur cancel_event, les appels
            # service courts se terminent seuls.
            pass
        elif channel == "display":
            self._stop_emotion()


def main(args=None):
    rclpy.init(args=args)
    node = QTBridge(0, "192.168.1.101")
    threading.Thread(target=node.connect, daemon=True).start()
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        node.destroy_node()
        rclpy.try_shutdown()


if __name__ == "__main__":
    main()
