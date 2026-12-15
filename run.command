#!/usr/bin/env bash

WOZ=true


source /opt/ros/jazzy/setup.bash
source install/setup.bash
source .venv/bin/activate

unamestr=$(uname)
if [ $unamestr = "Darwin" ]; then
	colcon build --event-handler desktop_notification-
else
	colcon build
fi

ros2 launch ros2_robot_bridge robot_bridge.launch.py woz:=$WOZ 


