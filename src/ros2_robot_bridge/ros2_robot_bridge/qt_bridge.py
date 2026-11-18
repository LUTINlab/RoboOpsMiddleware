#!/usr/bin/env python3
# QTrobot bridge adapter.
# Translates RobotCmd messages into QTrobot ROS1 calls forwarded over rosbridge (roslibpy).
import threading
import time
import rclpy
from ros2_robot_bridge.qt_sensor import QTSensor
from ros2_robot_bridge.base_bridge import RobotBridge
from ros2_robot_bridge.action import ExecuteCommand
from ros2_robot_bridge.qt_motion_tables import (QT_TOPICS, QT_JOINT_TOPICS,
                                                QT_JOINT_ORDER, QT_MOTION_MAP,
                                                QT_CUSTOM_GESTURES,
                                                QT_EMOTION_MAP)

try:
    import roslibpy
    _HAS_ROSLIBPY = True
except ImportError:
    _HAS_ROSLIBPY = False


class QTBridge(RobotBridge):
    """QTrobot bridge adapter: roslibpy WebSocket → QTrobot ROS1 topics/services."""

    SUPPORTED_TYPES = ("qtrobot",)

    def __init__(self, id: int, host: str, namespace: str = "",
                 port: int = 9090, version: str = "qt1"):
        node_name = "qt_bridge_" + str(id)
        super().__init__(node_name, namespace=namespace, robot_version=version)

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

        if self.get_parameter("sensors").get_parameter_value().bool_value():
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
        if self._client is None or not self._client.is_connected:
            self.get_logger().warning(
                f"[QtBridge][NOT CONNECTED] dropped {key} → {payload}")
            return
        if key not in self._pubs:
            self._pubs[key] = roslibpy.Topic(
                self._client, QT_TOPICS[self._version][key], "std_msgs/String"
            )
        self._pubs[key].publish(roslibpy.Message(payload))

    def _pub_joint_trajectory(self, group_key, joints, angles):
        """Send a Float64MultiArray to the given joint group topic in fixed positional order."""
        if self._client is None or not self._client.is_connected:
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

    # ------------------------------------------------------------------
    # speak
    # ------------------------------------------------------------------

    def do_speak(self, msg: ExecuteCommand):
        """Publish speech text to /qt_robot/speech/say via rosbridge."""
        if not msg.text:
            return
        lang = msg.language or "fr-FR"
        self.get_logger().info(f"[QtBridge] speak [{lang}]: {msg.text}")
        self._pub_ros1("speech", {"data": msg.text})

    # ------------------------------------------------------------------
    # move
    # ------------------------------------------------------------------

    def _do_joint_control(self, spec, speed):
        """Parse 'Joint:angle,…' spec and dispatch to the correct joint group topic."""
        head_joints, head_angles = [], []
        left_joints, left_angles = [], []
        right_joints, right_angles = [], []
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
        """Resolve the gesture name and call /qt_robot/gesture/play via rosbridge."""
        raw = (msg.motion_name or "").strip()
        if not raw:
            return

        cancel_event = self._get_cancel_event()

        if cancel_event is not None and cancel_event.is_set():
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

        def _on_result(result):
            self.get_logger().info(f"[QtBridge] gesture result: {result}")

        def _on_error(err):
            self.get_logger().warning(f"[QtBridge] gesture error: {err}")

        svc = roslibpy.Service(
            self._client, "/qt_robot/gesture/play", "qt_gesture_controller/gesture_play"
        )
        try:
            svc.call(roslibpy.ServiceRequest(
                {"name": name}), _on_result, _on_error)
        except Exception as exc:
            self.get_logger().error(
                f"[QtBridge] gesture service call failed: {exc}")
            raise

    # ------------------------------------------------------------------
    # display
    # ------------------------------------------------------------------

    def do_display(self, msg: ExecuteCommand):
        """Show emotion, image, or log-and-skip LED requests."""
        if msg.led_name:
            self.get_logger().info(
                f"[QtBridge] display led '{msg.led_name}' color='{msg.color}' "
                "— not supported on QTrobot, skipped."
            )
            return

        if msg.image_path:
            self.get_logger().info(
                f"[QtBridge] display image: {msg.image_path}")
            try:
                svc = roslibpy.Service(
                    self._client, "/qt_robot/emotion/show", "qt_robot_interface/emotion_show"
                )
                svc.call(
                    roslibpy.ServiceRequest({"name": msg.image_path}),
                    lambda r: self.get_logger().info(
                        f"[QtBridge] image display result: {r}"),
                    lambda e: self.get_logger().warning(
                        f"[QtBridge] image display error: {e}"),
                )
            except Exception as exc:
                self.get_logger().error(
                    f"[QtBridge] image display service call failed: {exc}")
            return

        if msg.emotion:
            raw_emotion = msg.emotion.strip()
            if '/' in raw_emotion:
                # Raw QT emotion path (e.g. 'QT/showing_smile' from WOZ interface) — use as-is
                emotion_path = raw_emotion
            else:
                emotion_key = raw_emotion.lower()
                if emotion_key not in QT_EMOTION_MAP:
                    self.get_logger().warning(
                        f"[QtBridge] unknown emotion '{emotion_key}'. "
                        f"Valid: {', '.join(QT_EMOTION_MAP.keys())}"
                    )
                    return
                emotion_path = f"QT/{QT_EMOTION_MAP[emotion_key]}"
            duration_ms = msg.duration_ms
            self.get_logger().info(
                f"[QtBridge] display emotion: {emotion_path}"
                + (f" for {duration_ms}ms" if duration_ms > 0 else "")
            )

            def _on_result(result):
                if result.get("status"):
                    self.get_logger().info(
                        f"[QtBridge] emotion '{emotion_path}' done.")
                else:
                    self.get_logger().warning(
                        f"[QtBridge] emotion '{
                            emotion_path}' returned status=False. "
                        "Check that the emotion file exists on the robot."
                    )

            def _on_error(err):
                self.get_logger().warning(f"[QtBridge] emotion error: {err}")

            try:
                svc = roslibpy.Service(
                    self._client, "/qt_robot/emotion/show", "qt_robot_interface/emotion_show"
                )
                svc.call(roslibpy.ServiceRequest(
                    {"name": emotion_path}), _on_result, _on_error)
                if duration_ms > 0:
                    def _auto_stop():
                        time.sleep(duration_ms / 1000.0)
                        try:
                            stop_svc = roslibpy.Service(
                                self._client, "/qt_robot/emotion/stop", "std_srvs/Trigger"
                            )
                            stop_svc.call(
                                roslibpy.ServiceRequest(),
                                lambda r: self.get_logger().info(
                                    f"[QtBridge] emotion stopped after {
                                        duration_ms}ms"
                                ),
                                lambda e: self.get_logger().warning(
                                    f"[QtBridge] emotion stop error: {e}"
                                ),
                            )
                        except Exception as ex:
                            self.get_logger().warning(
                                f"[QtBridge] emotion stop failed: {ex}")
                    threading.Thread(target=_auto_stop, daemon=True).start()
            except Exception as exc:
                self.get_logger().error(
                    f"[QtBridge] emotion service call failed: {exc}")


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
