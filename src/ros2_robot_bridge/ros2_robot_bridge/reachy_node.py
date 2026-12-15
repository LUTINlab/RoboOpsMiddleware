#!/usr/bin/env python3
"""
    Reachy Mini node entry point.
    Lance un ReachyBridge en standalone, équivalent de nao_bridge.py pour un
    robot Reachy Mini (daemon FastAPI/WebSocket, port 8000 par défaut).

    Usage :
      ros2 run ros2_robot_bridge reachy_node.py --ros-args \
          -p reachy_host:=192.168.1.200 -p reachy_port:=8000

    Envoyer une commande :
      ros2 topic pub --once /reachy_200/robot_cmd ros2_robot_bridge/msg/RobotCmd \
          "{action: 'speak', text: 'Bonjour', language: 'fr-FR'}"
"""

import threading

import rclpy

from ros2_robot_bridge.reachy_bridge import ReachyBridge
from rclpy.executors import MultiThreadedExecutor


def main(args=None):
    rclpy.init(args=args)
    node = ReachyBridge(0, "192.168.1.200")
    host = node.get_parameter("reachy_host").value
    node.get_logger().info(f"[ReachyNode] starting — reachy_host={host}")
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
