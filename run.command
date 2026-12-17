#!/usr/bin/env bash

WOZ=true
PORT=5555
URL=https://$(hostname -I |awk '{print $1}'):$PORT


source /opt/ros/jazzy/setup.bash

unamestr=$(uname)
if [ $unamestr = "Darwin" ]; then
	colcon build --event-handler desktop_notification- --packages-select ros2_robot_bridge
else
	colcon build --packages-select ros2_robot_bridge
fi

source install/setup.bash
source .venv/bin/activate




if [[ -z $WOZ_DATA_DIR ]]; then
	if [[ -n $TERMUX_VERSION ]]; then
		mkdir -p /sdcard/Documents/woz
		WOZ_DATA_DIR="/sdcard/Documents/woz"
	else
		WOZ_DATA_DIR="${XDG_CONFIG_HOME:-$HOME/.config/}woz"
	fi
fi

ros2 launch ros2_robot_bridge robot_bridge.launch.py woz:=$WOZ &disown

if [[ -n $TERMUX_VERSION ]]; then
	termux-open-url $URL
fi


