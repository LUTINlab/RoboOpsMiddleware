#!/usr/bin/env python3
# Abstract base class for all robot bridges.
# Handles the ROS2 plumbing common to every adapter: robot_config subscription,
# command dispatch, and the connect/disconnect lifecycle.
# To add a new robot adapter, see robot_bridge_template.py.
import threading
import time
import rclpy
from rclpy.node import Node
from rclpy.qos import QoSProfile, DurabilityPolicy, ReliabilityPolicy
from ros2_robot_bridge.msg import RobotCmd, RobotConfig
from rclpy.action import ActionServer, GoalResponse, CancelResponse
from rclpy.callback_groups import ReentrantCallbackGroup
from ros2_robot_bridge.action import ExecuteCommand


class RobotBridge(Node):
    """Base class for all robot bridges.

    Each adapter subclass must:
      1. Declare SUPPORTED_TYPES = ("robot_type", ...)
      2. Implement connect(), do_speak(), do_move(), do_display()
      3. Optionally override disconnect(), do_stiffness(),
         _on_activate(), _on_deactivate()

    The base class handles:
      - Subscribing to robot_config and robot_cmd_validated
      - Activating / deactivating on config changes
      - Dispatching commands to the right do_* method
      - Calling disconnect() before node teardown
    """

    # Subclass must override — e.g. ("nao", "pepper") or ("qtrobot",)
    SUPPORTED_TYPES: tuple[str, ...] = ()

    def __init__(self, node_name: str, namespace: str = "", rob_version: str = ""):
        super().__init__(node_name, namespace=namespace)
        self._active = True
        self._robot_type = self.SUPPORTED_TYPES[0] if self.SUPPORTED_TYPES else ""
        self._robot_version = rob_version
        self._state_lock = threading.Lock()

        self._goal_busy = False
        self._cancel_event: threading.Event | None = None
        self._exec_server = ActionServer(
            self, ExecuteCommand, 'execute_command',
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
        volatile_qos = QoSProfile(
            depth=10,
            durability=DurabilityPolicy.VOLATILE,
            reliability=ReliabilityPolicy.RELIABLE,
        )
        self.create_subscription(
            RobotConfig, "robot_config", self._on_config, latched_qos)
        # self.create_subscription(
        #     RobotCmd, "robot_cmd", self._on_cmd, volatile_qos)
        self.get_logger().info(f"[{node_name}] Waiting for /robot_config ...")

    # ------------------------------------------------------------------
    # Lifecycle hooks — override in subclass if needed
    # ------------------------------------------------------------------

    def _on_activate(self, msg: RobotConfig):
        """Called synchronously before connect() on activation.
        Use this to read parameters and initialize robot-specific state."""
        pass

    def _on_deactivate(self):
        """Called synchronously before disconnect() on deactivation.
        Use this to clear proxies, publishers, or cached state."""
        pass

    # ------------------------------------------------------------------
    # Internal config handler — do not override
    # ------------------------------------------------------------------

    def _on_config(self, msg: RobotConfig):
        """Activate or deactivate the bridge based on robot_config transitions."""
        was_active = self._active
        self._active = (
            msg.robot_type in self.SUPPORTED_TYPES and msg.is_ready)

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
            self._on_deactivate()
            threading.Thread(target=self.disconnect, daemon=True).start()

    def destroy_node(self):
        """Cleanly disconnect before the node is torn down."""
        try:
            self.disconnect()
        except Exception:
            pass
        super().destroy_node()

    # ------------------------------------------------------------------
    # Internal command dispatcher — do not override
    # ------------------------------------------------------------------

    def _on_cmd(self, msg: RobotCmd):
        """Route an incoming validated command to the right do_* handler."""
        self.get_logger().info(f"GOT COMMAND !!! {msg}")
        if not self._active:
            return
        action = msg.action.lower().strip()
        if action == "speak":
            self.do_speak(msg)
        elif action == "move":
            self.do_move(msg)
        elif action == "display":
            self.do_display(msg)
        elif action in ("relax", "stiffen"):
            self.do_stiffness(msg, stiff=(action == "stiffen"))
        elif action == "volume":
            self.do_volume(msg)
        self._after_cmd(msg)

    def _on_goal(self, goal_request):
        self.get_logger().info(
            f"[ACTION] Goal reçu : action={goal_request.action!r}"
        )

        if not self._active:
            self.get_logger().warning(
                "[ACTION] Goal rejeté : bridge inactive"
            )
            return GoalResponse.REJECT

        with self._state_lock:
            if self._goal_busy:
                self.get_logger().warning(
                    "[ACTION] Goal rejeté : une commande est déjà en cours"
                )
                return GoalResponse.REJECT

            self._goal_busy = True
            self._cancel_event = threading.Event()

        self.get_logger().info("[ACTION] Goal accepté")
        return GoalResponse.ACCEPT

    def _on_cancel(self, goal_handle):
        """Request cancellation of the current goal."""

        with self._state_lock:
            if self._cancel_event is None:
                return CancelResponse.REJECT

            self._cancel_event.set()

        self.get_logger().info("Cancellation requested.")

        # Demande au robot d'interrompre physiquement son action.
        self.interrupt()

        return CancelResponse.ACCEPT

    def interrupt(self):
        """Arrête physiquement ce que le robot fait. À surcharger (stopAll, stopMove, stopBehavior...)."""
        pass

    def dispatch(self, req):
        action = req.action.lower().strip()
        if action == "speak":
            self.do_speak(req)
        elif action == "move":
            self.do_move(req)
        elif action == "display":
            self.do_display(req)
        elif action in ("relax", "stiffen"):
            self.do_stiffness(req, stiff=(action == "stiffen"))
        elif action == "volume":
            self.do_volume(req)
        else:
            raise ValueError(f"action inconnue: {req.action}")

    def _execute(self, goal_handle):
        result = ExecuteCommand.Result()

        try:
            # Récupère l'Event associé au Goal accepté.
            with self._state_lock:
                cancel_event = self._cancel_event

            if cancel_event is None:
                raise RuntimeError("No cancellation event found for goal.")

            if cancel_event.is_set() or goal_handle.is_cancel_requested:
                goal_handle.canceled()
                result.message = "Command cancelled before execution."
                return result

            if not self._active:
                raise RuntimeError("Bridge is inactive.")

            self.get_logger().info(
                f"Executing action: {goal_handle.request.action}"
            )

            # Feedback : début de l'exécution.
            feedback = ExecuteCommand.Feedback()
            feedback.status = "executing"
            goal_handle.publish_feedback(feedback)

            # Exécution synchrone de la commande.
            self.dispatch(goal_handle.request)
            self._after_cmd(goal_handle.request)

            # Vérifie si une annulation a été demandée pendant l'exécution.
            if cancel_event.is_set() or goal_handle.is_cancel_requested:
                goal_handle.canceled()
                result.success = False
                result.message = "Command cancelled."
            else:
                goal_handle.succeed()
                result.success = True
                result.message = "Command executed successfully."

        except Exception as exc:
            result.success = False
            result.message = str(exc)

            # Si l'exception est liée à une interruption, on termine
            # le Goal comme annulé plutôt que comme échoué.
            if goal_handle.is_cancel_requested:
                goal_handle.canceled()
            else:
                self.get_logger().error(
                    f"Command execution failed: {exc}"
                )
                goal_handle.abort()

        finally:
            # Libère systématiquement le robot.
            with self._state_lock:
                self._goal_busy = False
                self._cancel_event = None

        return result

    # ------------------------------------------------------------------
    # Public interface — subclasses implement these
    # ------------------------------------------------------------------

    def connect(self):
        """Open the connection to the robot.
        Called in a background thread after activation.
        Must be non-blocking (or handle blocking internally with threads)."""
        raise NotImplementedError

    def disconnect(self):
        """Close the connection to the robot gracefully.
        Called in a background thread on deactivation and at node teardown."""
        pass

    def _after_cmd(self, msg: RobotCmd):
        """Called after every command dispatch. Subclasses can override."""
        pass

    def do_speak(self, msg: ExecuteCommand.Goal):
        """Execute a speak command (msg.text, msg.language)."""
        raise NotImplementedError

    def do_move(self, msg: ExecuteCommand.Goal):
        """Execute a move / gesture / walk / posture command (msg.motion_name, msg.speed)."""
        raise NotImplementedError

    def do_display(self, msg: ExecuteCommand.Goal):
        """Execute a display command (msg.emotion, msg.led_name, msg.color,
        msg.image_path, msg.duration_ms)."""
        raise NotImplementedError

    def do_stiffness(self, msg: ExecuteCommand.Goal, stiff: bool):
        """Execute a relax/stiffen command (msg.motion_name = body part).
        Default implementation logs that the action is not supported."""
        label = "stiffen" if stiff else "relax"
        self.get_logger().info(
            f"[{self.get_name()}] '{label}' not supported on this robot — skipped."
        )

    def do_volume(self, msg: ExecuteCommand.Goal):
        """Set audio output volume. msg.speed is the level (0.0–1.0).
        Default implementation logs that the action is not supported."""
        self.get_logger().info(
            f"[{self.get_name()}] 'volume' not supported on this robot — skipped."
        )

    def log_warning(self, msg: str):
        self.get_logger().warning(msg)

    def log_error(self, msg: str):
        self.get_logger().error(msg)

    def log_info(self, msg: str):
        self.get_logger().info(msg)
