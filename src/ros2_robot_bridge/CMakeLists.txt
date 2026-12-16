cmake_minimum_required(VERSION 3.8)
project(ros2_robot_bridge)

find_package(ament_cmake REQUIRED)
find_package(ament_cmake_python REQUIRED)
find_package(rclpy REQUIRED)
find_package(std_msgs REQUIRED)
find_package(rosidl_default_generators REQUIRED)
find_package(action_msgs REQUIRED)

rosidl_generate_interfaces(${PROJECT_NAME}
  "msg/RobotCmd.msg"
  "msg/RobotConfig.msg"
  "action/ExecuteCommand.action"
  DEPENDENCIES std_msgs action_msgs
)

install(PROGRAMS
  ros2_robot_bridge/nao_bridge.py
  ros2_robot_bridge/nao_sensor.py
  ros2_robot_bridge/qt_bridge.py
  ros2_robot_bridge/qt_sensor.py
  # EXPERIMENTAL
  # ros2_robot_bridge/reachy_bridge.py
  # ros2_robot_bridge/reachy_node.py
  ros2_robot_bridge/woz_node.py
  ros2_robot_bridge/robot_bridge_template.py
  ros2_robot_bridge/robot_sensor_template.py
  DESTINATION lib/${PROJECT_NAME}
)

install(DIRECTORY launch DESTINATION share/${PROJECT_NAME})
install(DIRECTORY config  DESTINATION share/${PROJECT_NAME})
install(DIRECTORY woz_templates DESTINATION share/${PROJECT_NAME})
install(DIRECTORY woz_static    DESTINATION share/${PROJECT_NAME})

# Shared modules imported by bridge/sensor/woz nodes — not standalone executables
install(FILES
  ros2_robot_bridge/__init__.py
  ros2_robot_bridge/base_bridge.py
  ros2_robot_bridge/base_sensor.py
  ros2_robot_bridge/woz_states.py
  ros2_robot_bridge/woz_node.py
  ros2_robot_bridge/nao_tables.py
  ros2_robot_bridge/qt_tables.py
  ros2_robot_bridge/robot_discovery.py
  ros2_robot_bridge/nao_bridge.py
  ros2_robot_bridge/nao_sensor.py
  ros2_robot_bridge/qt_bridge.py
  ros2_robot_bridge/qt_sensor.py
  # EXPERIMENTAL
  # ros2_robot_bridge/reachy_bridge.py
  # ros2_robot_bridge/reachy_tables.py
  ros2_robot_bridge/story_parser.py
  ros2_robot_bridge/voices.py
  DESTINATION ${PYTHON_INSTALL_DIR}/${PROJECT_NAME}
)

if(BUILD_TESTING)
  find_package(ament_lint_auto REQUIRED)
  ament_lint_auto_find_test_dependencies()
endif()

ament_package()
