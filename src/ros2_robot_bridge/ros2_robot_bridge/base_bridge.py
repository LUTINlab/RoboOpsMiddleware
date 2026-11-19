#!/usr/bin/env python3
# Abstract base class for all robot bridges.

import threading

from rclpy.node import Node
from rclpy.qos import QoSProfile, DurabilityPolicy, ReliabilityPolicy
from rclpy.action import ActionServer, GoalResponse, CancelResponse
from rclpy.callback_groups import ReentrantCallbackGroup

from ros2_robot_bridge.msg import RobotCmd, RobotConfig
from ros2_robot_bridge.action import ExecuteCommand


# Values stored in ExecuteCommand.action.
PARALLEL = ExecuteCommand.Goal.MODE_PARALLEL
PREEMPT = ExecuteCommand.Goal.MODE_PREEMPT
EXCLUSIVE = ExecuteCommand.Goal.MODE_EXCLUSIVE

CHANNEL_ACTIONS = {
    "speech": {"speak", "volume"},
    "motion": {"move", "relax", "stiffen"},
    "display": {"display"},
}

ACTION_CHANNELS = {
    action: channel
    for channel, actions in CHANNEL_ACTIONS.items()
    for action in actions
}


class RobotBridge(Node):
    """Base class for robot adapters.

    Each adapter must implement connect(), do_speak(), do_move() and
    do_display(). It may override do_stiffness(), do_volume(), disconnect(),
    _on_activate(), _on_deactivate() and interrupt(channel).

    Each channel has independent Goal tracking and execution-mode arbitration.
    """

    SUPPORTED_TYPES: tuple[str, ...] = ()

    def __init__(self, node_name: str, namespace: str = "", rob_version: str = ""):
        super().__init__(node_name, namespace=namespace)

        self._active = True
        self._robot_type = self.SUPPORTED_TYPES[0] if self.SUPPORTED_TYPES else ""
        self._robot_version = rob_version

        self._state_lock = threading.RLock()
        self._goal_context = threading.local()

        # Per-channel state. A Goal is registered when its execute callback
        # starts; its UUID is used to associate cancellation with that Goal.
        self._channels = {
            channel: {
                "lock": threading.RLock(),
                "goals": {},
                "exclusive_goal": None,
                "exclusive_pending": False,
            }
            for channel in CHANNEL_ACTIONS
        }

        self._action_server = ActionServer(
            self,
            ExecuteCommand,
            "execute_command",
            execute_callback=self._execute,
            goal_callback=self._on_goal,
            cancel_callback=self._on_cancel,
            callback_group=ReentrantCallbackGroup(),
        )

        latched_qos = QoSProfile(
            depth=1,
            durability=DurabilityPolicy.TRANSIENT_LOCAL,
            reliability=ReliabilityPolicy.RELIABLE,
        )

        self.create_subscription(
            RobotConfig, "robot_config", self._on_config, latched_qos
        )

        self.get_logger().info(
            f"[{node_name}] Waiting for /robot_config ..."
        )

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def _on_activate(self, msg: RobotConfig):
        pass

    def _on_deactivate(self):
        pass

    def _on_config(self, msg: RobotConfig):
        was_active = self._active
        self._active = (
            msg.robot_type in self.SUPPORTED_TYPES and msg.is_ready
        )

        if self._active and not was_active:
            self._robot_type = msg.robot_type
            self._robot_version = msg.robot_version
            self.get_logger().info(
                f"[{self.get_name()}] Activated for "
                f"{msg.robot_type.upper()} {msg.robot_version}"
            )
            self._on_activate(msg)
            threading.Thread(target=self.connect, daemon=True).start()

        elif not self._active and was_active:
            self.get_logger().info(f"[{self.get_name()}] Deactivated.")

            # Cancel every running Goal before disconnecting.
            for channel in CHANNEL_ACTIONS:
                state = self._channels[channel]
                with state["lock"]:
                    for record in state["goals"].values():
                        record["cancel_event"].set()
                self.interrupt(channel)

            self._on_deactivate()
            threading.Thread(target=self.disconnect, daemon=True).start()

    def destroy_node(self):
        for channel in CHANNEL_ACTIONS:
            state = self._channels[channel]
            with state["lock"]:
                for record in state["goals"].values():
                    record["cancel_event"].set()
            try:
                self.interrupt(channel)
            except Exception:
                pass

        try:
            self.disconnect()
        except Exception:
            pass

        try:
            self._action_server.destroy()
        except Exception:
            pass

        super().destroy_node()

    # ------------------------------------------------------------------
    # Channel and execution-mode helpers
    # ------------------------------------------------------------------

    @staticmethod
    def channel_for_action(action: str) -> str | None:
        return ACTION_CHANNELS.get(action.lower().strip())

    def _on_goal(self, goal_request):
        action = goal_request.action.lower().strip()
        channel = self.channel_for_action(action)

        if channel is None:
            self.get_logger().warning(
                f"[ACTION] Rejected unknown action: {action!r}"
            )
            return GoalResponse.REJECT

        if not self._active:
            self.get_logger().warning(
                f"[ACTION] Rejected {action}: bridge inactive"
            )
            return GoalResponse.REJECT

        mode = int(goal_request.execution_mode)
        if mode not in (PARALLEL, PREEMPT, EXCLUSIVE):
            self.get_logger().warning(
                f"[ACTION] Rejected {action}: invalid execution mode {mode}"
            )
            return GoalResponse.REJECT

        state = self._channels[channel]
        should_interrupt = False

        with state["lock"]:
            self.get_logger().info(
                f"[ACTION:{channel}] Goal request: {action}, mode={mode}, "
                f"motion: {goal_request.motion_name}, "
                f"duration_ms: {goal_request.duration_ms}, "
                f"active_goals={len(state['goals'])}, "
                f"exclusive_goal={state['exclusive_goal']}, "
                f"exclusive_pending={state['exclusive_pending']}"
            )
            exclusive_active = state["exclusive_goal"] is not None
            exclusive_pending = state["exclusive_pending"]

            if mode == PARALLEL:
                if exclusive_active or exclusive_pending:
                    self.get_logger().info(
                        f"[ACTION:{channel}] PARALLEL rejected: "
                        "channel is exclusively reserved"
                    )
                    return GoalResponse.REJECT

            elif mode == PREEMPT:
                # An exclusive Goal that has been accepted but has not yet
                # entered its execute callback cannot safely be preempted.
                if exclusive_pending:
                    self.get_logger().info(
                        f"[ACTION:{channel}] PREEMPT rejected: "
                        "an exclusive Goal is starting"
                    )
                    return GoalResponse.REJECT

                for record in state["goals"].values():
                    record["preempted"] = True
                    record["cancel_event"].set()

                # PREEMPT replaces any currently active exclusive Goal.
                state["exclusive_goal"] = None
                should_interrupt = bool(state["goals"])

            elif mode == EXCLUSIVE:
                if exclusive_active or exclusive_pending:
                    self.get_logger().info(
                        f"[ACTION:{channel}] EXCLUSIVE rejected: "
                        "another exclusive Goal is active or starting"
                    )
                    return GoalResponse.REJECT

                for record in state["goals"].values():
                    record["preempted"] = True
                    record["cancel_event"].set()

                state["exclusive_pending"] = True
                state["exclusive_goal"] = None
                should_interrupt = bool(state["goals"])

        if should_interrupt:
            try:
                self.interrupt(channel)
            except Exception as exc:
                self.get_logger().warning(
                    f"[ACTION:{channel}] Interrupt failed: {exc}"
                )

        if action == 'move':
            description = f"motion : {
                goal_request.motion_name}, speed : {goal_request.speed}"
        elif action == 'speak':
            description = f"text : {goal_request.text}, lang : {
                goal_request.language}"
        elif action == 'volume':
            description = f"volume : {goal_request.value}"
        elif action == 'display':
            description = f"led: {goal_request.led_name}, color: {
                goal_request.color}"

        self.get_logger().info(
            f"[ACTION:{channel}] Accepted {action} "
            f"(mode={mode})"
            f"({description})"
        )
        return GoalResponse.ACCEPT

    def _on_cancel(self, goal_handle):
        request = goal_handle.request
        action = request.action.lower().strip()
        channel = self.channel_for_action(action)

        if channel is None:
            return CancelResponse.REJECT

        goal_id = bytes(goal_handle.goal_id.uuid)
        state = self._channels[channel]

        with state["lock"]:
            record = state["goals"].get(goal_id)
            if record is None:
                return CancelResponse.REJECT

            record["cancel_event"].set()

        self.get_logger().info(
            f"[ACTION:{channel}] Cancellation requested for {action}"
        )

        try:
            self.interrupt(channel)
        except Exception as exc:
            self.get_logger().warning(
                f"[ACTION:{channel}] Interrupt failed: {exc}"
            )

        return CancelResponse.ACCEPT

    def _execute(self, goal_handle):
        request = goal_handle.request
        action = request.action.lower().strip()
        channel = self.channel_for_action(action)
        result = ExecuteCommand.Result()

        if channel is None:
            result.success = False
            result.message = f"Unknown action: {action}"
            goal_handle.abort()
            return result

        mode = int(request.execution_mode)
        goal_id = bytes(goal_handle.goal_id.uuid)
        state = self._channels[channel]
        cancel_event = threading.Event()

        record = {
            "cancel_event": cancel_event,
            "mode": mode,
            "action": action,
            "preempted": False,
            "done": threading.Event()
        }

        with state["lock"]:
            # The Goal may have been preempted between acceptance and
            # the beginning of this execute callback.
            if mode == EXCLUSIVE:
                state["exclusive_pending"] = False

            casualties = [r for r in state["goals"].values() if r["preempted"]]

            state["goals"][goal_id] = record

            if mode == EXCLUSIVE:
                state["exclusive_goal"] = goal_id

        previous_event = getattr(
            self._goal_context, "cancel_event", None
        )
        self._goal_context.cancel_event = cancel_event

        try:
            if cancel_event.is_set() or goal_handle.is_cancel_requested:
                result.success = False
                result.message = "Command cancelled before execution."
                if goal_handle.is_cancel_requested:
                    goal_handle.canceled()
                else:
                    goal_handle.abort()
                return result

            if not self._active:
                raise RuntimeError("Bridge is inactive.")

            for victim in casualties:
                if not victim["done"].wait(timeout=3.0):
                    self.get_logger().warning(
                        f"[ACTION:{
                            channel}] a preempted goal did not stop within 3 seconds"
                    )

            self.get_logger().info(
                f"[ACTION:{channel}] Executing {action} (mode={mode})"
            )

            feedback = ExecuteCommand.Feedback()
            feedback.status = "executing"
            goal_handle.publish_feedback(feedback)

            self.dispatch(request)
            self._after_cmd(request)

            if goal_handle.is_cancel_requested:
                result.success = False
                result.message = "Command cancelled."
                goal_handle.canceled()

            elif cancel_event.is_set():
                result.success = False
                result.message = "Command preempted by another Goal."
                goal_handle.abort()

            else:
                result.success = True
                result.message = "Command executed successfully."
                goal_handle.succeed()

        except Exception as exc:
            result.success = False
            result.message = str(exc)

            if goal_handle.is_cancel_requested:
                goal_handle.canceled()
            else:
                self.get_logger().error(
                    f"[ACTION:{channel}] {action} failed: {exc}"
                )
                goal_handle.abort()

        finally:
            self._goal_context.cancel_event = previous_event

            with state["lock"]:
                state["goals"].pop(goal_id, None)

                if state["exclusive_goal"] == goal_id:
                    state["exclusive_goal"] = None

                record["done"].set()

                self.get_logger().info(
                    f"[ACTION:{channel}] Goal {goal_id.hex()[:8]} released. "
                    f"active_goals={len(state['goals'])}, "
                    f"exclusive_goal={state['exclusive_goal']}, "
                    f"exclusive_pending={state['exclusive_pending']}"
                )

        return result

    def _get_cancel_event(self):
        """Return the cancellation Event belonging to the current Goal."""
        return getattr(self._goal_context, "cancel_event", None)

    # ------------------------------------------------------------------
    # Legacy dispatcher
    # ------------------------------------------------------------------

    def _on_cmd(self, msg: RobotCmd):
        if not self._active:
            return
        self.dispatch(msg)
        self._after_cmd(msg)

    def dispatch(self, req):
        action = req.action.lower().strip()

        if action == "speak":
            self.do_speak(req)
        elif action == "volume":
            self.do_volume(req)
        elif action == "move":
            self.do_move(req)
        elif action == "display":
            self.do_display(req)
        elif action in ("relax", "stiffen"):
            self.do_stiffness(req, stiff=(action == "stiffen"))
        else:
            raise ValueError(f"Unknown action: {req.action}")

    # ------------------------------------------------------------------
    # Public adapter interface
    # ------------------------------------------------------------------

    def connect(self):
        raise NotImplementedError

    def disconnect(self):
        pass

    def interrupt(self, channel: str):
        """Physically interrupt the specified resource channel."""
        pass

    def _after_cmd(self, msg):
        pass

    def do_speak(self, msg: ExecuteCommand.Goal):
        raise NotImplementedError

    def do_move(self, msg: ExecuteCommand.Goal):
        raise NotImplementedError

    def do_display(self, msg: ExecuteCommand.Goal):
        raise NotImplementedError

    def do_stiffness(self, msg: ExecuteCommand.Goal, stiff: bool):
        label = "stiffen" if stiff else "relax"
        self.get_logger().info(
            f"[{self.get_name()}] '{label}' not supported — skipped."
        )

    def do_volume(self, msg: ExecuteCommand.Goal):
        self.get_logger().info(
            f"[{self.get_name()}] 'volume' not supported — skipped."
        )

    def log_warning(self, msg: str):
        self.get_logger().warning(msg)

    def log_error(self, msg: str):
        self.get_logger().error(msg)

    def log_info(self, msg: str):
        self.get_logger().info(msg)
