"""
robot_bridge.launch.py

Launches the nodes of the ros2_robot_bridge package, one set per robot.
Namespace of each robot: <type>_<last octet of IP>  (e.g. nao_26, qtrobot_101).
Several IPs can be given, separated by commas.

Usage examples :

  # One NAO
  ros2 launch ros2_robot_bridge robot_bridge.launch.py naoqi_host:=192.168.1.100

  # Two NAO + one QTrobot
  ros2 launch ros2_robot_bridge robot_bridge.launch.py \\
      naoqi_host:=192.168.1.50,192.168.1.51 qt_host:=192.168.1.101

  # With WOZ web interface (open https://<this-machine>:5555 in a browser)
  ros2 launch ros2_robot_bridge robot_bridge.launch.py \\
      naoqi_host:=192.168.1.100 qt_host:=192.168.100.1 woz:=true

  # Debug logging on every node
  ros2 launch ros2_robot_bridge robot_bridge.launch.py \\
      naoqi_host:=192.168.1.100 woz:=true log_level:=debug

Send a command to one robot:
  ros2 topic pub --once /nao_100/robot_cmd ros2_robot_bridge/msg/RobotCmd \\
      "{action: 'speak', text: 'Bonjour', language: 'fr-FR'}"
"""

import os

from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, OpaqueFunction
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node


def _split(value: str) -> list[str]:
    return [h.strip() for h in value.split(",") if h.strip()]


def _make_bridge_nodes(host, robot_type):
    """Bridge pour un robot, lancé uniquement si woz non activé, 
    sinon woz gére l'instancitaion des Nodes"""
    ns = f"{robot_type}_{host.split('.')[-1]}"
    L = LaunchConfiguration

    if robot_type == "qtrobot":
        return Node(package="ros2_robot_bridge", executable="qt_bridge.py",
                    name="qt_bridge", namespace=ns, output="screen",
                    ros_arguments=["--log-level", L("log_level")],
                    parameters=[{"qt_host": host, "qt_port": L("qt_port")}])
    # EXPERIMENTAL
    # if robot_type == "reachy":
    #     return Node(package="ros2_robot_bridge", executable="reachy_node.py",
    #                 name="reachy_bridge", namespace=ns, output="screen",
    #                 ros_arguments=["--log-level", L("log_level")],
    #                 parameters=[{"reachy_host": host, "reachy_port": L("reachy_port")}])
    return Node(package="ros2_robot_bridge", executable="nao_bridge.py",
                name="nao_bridge", namespace=ns, output="screen",
                ros_arguments=["--log-level", L("log_level")],
                parameters=[{"naoqi_host": host, "naoqi_port": L("naoqi_port")}])


def _make_nodes(context, *args, **kwargs):
    L = LaunchConfiguration
    nao_hosts = _split(L("naoqi_host").perform(context))
    qt_hosts = _split(L("qt_host").perform(context))
    # reachy_hosts = _split(L("reachy_host").perform(context))
    woz_enabled = L("woz").perform(context).lower() == "true"
    sensors_enabled = L("sensors").perform(context).lower() == "true"

    robots = [(h, "nao") for h in nao_hosts] + [(h, "qtrobot")
                                                for h in qt_hosts]
    nodes = []
    if not woz_enabled:
        for host, robot_type in robots:
            nodes.append(_make_bridge_nodes(host, robot_type))

    if woz_enabled:
        params = {
            "woz_host": L("woz_host"),
            "woz_port": L("woz_port"),
            "language": L("woz_language"),
            "sensors": L("sensors"),
            "sound_sensitivity": L("sound_sensitivity"),
            "whisper": L("whisper")
        }
        if nao_hosts:
            params["naoqi_hosts"] = nao_hosts
        if qt_hosts:
            params["qt_hosts"] = qt_hosts
        # if reachy_hosts:
        #     params["reachy_hosts"] = reachy_hosts

        nodes.append(Node(
            package="ros2_robot_bridge", executable="woz_node.py",
            output="screen",
            ros_arguments=["--log-level", L("log_level")],
            parameters=[params]
        ))

    return nodes


def generate_launch_description() -> LaunchDescription:
    args = [
        DeclareLaunchArgument("log_level",   default_value=os.environ.get(
            "BRIDGE_LOG_LEVEL", "info"),
            description="Log level applied to every launched "
            "node (debug, info, warn, error)"),
        DeclareLaunchArgument("naoqi_host",     default_value="",
                              description="IP address of the NAO robot"),
        DeclareLaunchArgument("naoqi_port",     default_value="9559",
                              description="NAOqi port on the robot (default 9559)"),
        DeclareLaunchArgument("naoqi_scheme",   default_value="tcp",
                              description="Connection scheme: tcp (NAO) or tcps (Pepper TLS gateway)"),
        DeclareLaunchArgument("naoqi_ssl_cert", default_value="",
                              description="CA certificate path for tcps connections (Pepper gateway)"),
        DeclareLaunchArgument("qt_host",        default_value="",
                              description="IP address of QTrobot rosbridge"),
        DeclareLaunchArgument("qt_port",        default_value="9090",
                              description="rosbridge port on QTrobot side"),
        # EXPERIMENTAL
        # DeclareLaunchArgument("reachy_host",    default_value="",
        #                       description="IP address or mDNS name of the Reachy Mini robot"),
        # DeclareLaunchArgument("reachy_port",    default_value="8000",
        #                       description="Daemon port on the Reachy Mini side"),
        DeclareLaunchArgument("queue_commands",   default_value="false",
                              description="Buffer commands for sequential execution"),
        DeclareLaunchArgument("sensor_poll_hz",   default_value="20.0",
                              description="Sensor polling frequency in Hz (buttons, sonar, battery, audio)"),
        DeclareLaunchArgument("sound_sensitivity", default_value="0.5",
                              description="ALSoundDetection sensitivity 0.0 (deaf) to 1.0 (very sensitive)"),
        DeclareLaunchArgument("woz",          default_value="false",
                              description="Start the WOZ web interface (http://<host>:woz_port)"),
        DeclareLaunchArgument("woz_host",     default_value="0.0.0.0",
                              description="WOZ Flask bind address"),
        DeclareLaunchArgument("woz_port",     default_value="5555",
                              description="WOZ Flask port"),
        DeclareLaunchArgument("woz_language", default_value="fr-FR",
                              description="TTS language code for WOZ speech commands"),
        DeclareLaunchArgument("sensors", default_value="false",
                              description="Launch sensor nodes"),
        DeclareLaunchArgument("whisper", default_value="false",
                              description="Load faster-whisper in the WOZ node"),
    ]
    return LaunchDescription(args + [OpaqueFunction(function=_make_nodes)])
