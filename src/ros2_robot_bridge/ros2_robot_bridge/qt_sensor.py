#!/usr/bin/env python3
"""
qt_sensor.py - Publie les données des sensors de QT (topic ROS1) sur des topics
ROS2 dans le namespace du robot, via roslibpy

Topics disponible sur ce robot (ROS1) :
  /qt_robot/joints/state        sensor_msgs/JointState — position des
                                articulations des bras et de la tête
  /qt_robot/motors/states       (torque/temperature/error flags des moteurs)

Ne sont pas disponibles :
    head touch, battery, sonar

Topics de publication (relatif au namespace du robot, e.g. /qtrobot_1/...):
  joint_states        sensor_msgs/JointState — position des articulations
                                               (radians, ROS standard)
  motor_states        std_msgs/String        — état des moteurs au format JSON

Paramètres :
  qt_host     string  "192.168.100.1"  — IP du robot (comme qt_bridge.py)
  qt_port     int     9090             — port du web socket rosbridge
  sensor_hz   float   10.0             — max rate pour la publication des
                                         données des sensors(0 = all)
"""
import time
import json

from ros2_robot_bridge.base_sensor import SensorBase
from sensor_msgs.msg import JointState
from std_msgs.msg import String

try:
    import roslibpy
    _HAS_ROSLIBPY = True
except ImportError:
    _HAS_ROSLIBPY = False

_QT_TOPIC_JOINTS = "/qt_robot/joints/state"
_QT_TOPIC_MOTORS = "/qt_robot/motors/states"


class QTSensor(SensorBase):
    """
        Re-publie les topics ROS1 des sensors du QTrobot ROS1 sur des topics
        ROS2 via roslibpy.

        Hérite de SensorBase, déclare seulement les topics de subscriptions et
        de publication, et fait la traduction ROS1/ROS2.
    """

    def __init__(self, node, sensor_hz=10.0, sensors=False):
        super().__init__(node)

        self._min_dt = 1.0 / sensor_hz if sensor_hz > 0 else 0.0
        self._last_joint_t = 0.0

        self._pub_joints = self._node.create_publisher(
            JointState, "joint_states", 1)
        self._pub_motors = self._node.create_publisher(
            String,     "motor_states", 1)

        self._subs: list = []

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def _on_start(self, client):
        self._subscribe(client, "/qt_robot/joints/state",
                        "sensor_msgs/JointState", self._on_joints)
        self._subscribe(client, "/qt_robot/motors/states",
                        "qt_robot_interface/robot_state", self._on_motors)

    def _subscribe(self, client, topic, msg_type, cb):
        try:
            sub = roslibpy.Topic(client, topic, msg_type)
            sub.subscribe(cb)
            self._subs.append(sub)
        except Exception as exc:
            self._log.warning(
                f"[QTSensor] {topic} subscribe failed with: {exc}")

    def _on_stop(self):
        for sub in self._subs:
            try:
                sub.unsubscribe()
            except Exception:
                pass
        self._subs.clear()

    # --- Callback

    def _on_joints(self, msg):
        now = time.monotonic()
        if self._min_dt > 0 and now - self._last_joint_t < self._min_dt:
            return
        self._last_joint_t = now
        js = JointState()
        js.header.stamp = self._node.get_clock().now().to_msg()
        js.name = msg.get("name", [])
        js.position = msg.get("position", [])
        js.velocity = msg.get("velocity", [])
        js.effort = msg.get("effort", [])
        self._pub_joints.publish(js)

    def _on_motors(self, msg):
        self._pub_motors.publish(String(data=json.dumps(msg)))
