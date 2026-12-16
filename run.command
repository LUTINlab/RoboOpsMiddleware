#!/usr/bin/env bash

WOZ=true


source /opt/ros/jazzy/setup.bash
source install/setup.bash
source .venv/bin/activate

if [[ -v $WOZ_DATA_DIR ]]; then
	WOZ_DATA_DIR="${XDG_CONFIG_HOME:-$HOME/.config/}woz"
fi


unamestr=$(uname)
if [ $unamestr = "Darwin" ]; then
	colcon build --event-handler desktop_notification- --packages-select ros2_robot_bridge
else
	colcon build --packages-select ros2_robot_bridge
fi

ros2 launch ros2_robot_bridge robot_bridge.launch.py woz:=$WOZ 


