#!/usr/bin/env python3
"""
woz_node.py — Wizard-of-Oz web interface with multi-robot support.

Each connected robot gets its own WOZ session at /r/<rid>/.
The /robots page lets the operator add and disconnect robots.
Commands are executed through RobotBridge sub-classes
"""
import math
import os
import re
import socket
import tempfile
import threading
import time

import rclpy
from rclpy.node import Node
from rclpy.executors import MultiThreadedExecutor
from rclpy.callback_groups import ReentrantCallbackGroup
from action_msgs.msg import GoalStatus
from std_msgs.msg import String as _RosString
from functools import partial
from ros2_robot_bridge.base_bridge import (
    RobotBridge, ACTION_CHANNELS,
    PARALLEL, PREEMPT, EXCLUSIVE,
)
from ros2_robot_bridge.nao_bridge import NaoBridge
from ros2_robot_bridge.qt_bridge import QTBridge
from ros2_robot_bridge.action import ExecuteCommand
from rclpy.action import ActionClient

try:
    from rclpy.parameter import Parameter, ParameterDescriptor, ParameterType
    _HAS_MSG = True
except ImportError:
    _HAS_MSG = False

try:
    from flask import Flask, jsonify, render_template, request, redirect, session as flask_session
    _HAS_FLASK = True
except ImportError:
    _HAS_FLASK = False

import ros2_robot_bridge.woz_states as _s  # noqa: E402
from ros2_robot_bridge.msg import RobotCmd
from ros2_robot_bridge.robot_discovery import RobotDiscovery  # noqa: E402
from ros2_robot_bridge.nao_behavior_tables import (  # noqa: E402
    BEHAVIORS as _NAO_BEHAVIORS,
    QT_TO_NAO_BEHAVIOR as _QT_TO_NAO_BEHAVIOR,
    QT_TO_NAO_MOTION as _QT_TO_NAO_MOTION,
    GESTURES as _NAO_GESTURES,
    BEHAVIOR_FALLBACKS as _BEHAVIOR_FALLBACKS,
)
try:
    from ros2_robot_bridge.qt_bridge import (  # noqa: E402
        QT_MOTION_MAP as _QT_MOTION_MAP,
        QT_TOPICS as _QT_TOPICS,
        QT_EMOTION_MAP as _QT_EMOTION_MAP,
        QT_CUSTOM_GESTURES as _QT_CUSTOM_GESTURES,
        QT_JOINT_TOPICS as _QT_JOINT_TOPICS,
        QT_JOINT_ORDER as _QT_JOINT_ORDER,
    )
    _HAS_QT_MAPS = True
except ImportError:
    _HAS_QT_MAPS = False

# ── Whisper (lazy) ────────────────────────────────────────────────────────────

_whisper_model = None
_whisper_lock = threading.Lock()


def _get_whisper():
    global _whisper_model
    if _whisper_model is not None:
        return _whisper_model
    with _whisper_lock:
        if _whisper_model is not None:
            return _whisper_model
        try:
            from faster_whisper import WhisperModel
            _whisper_model = WhisperModel(
                'small', device='cpu', compute_type='int8')
        except ImportError:
            pass
    return _whisper_model


try:
    from ament_index_python.packages import get_package_share_directory as _gpsd
    _share = _gpsd('ros2_robot_bridge')
    _TEMPLATE_DIR = os.path.join(_share, 'woz_templates')
    _STATIC_DIR = os.path.join(_share, 'woz_static')
except Exception:
    _TEMPLATE_DIR = None
    _STATIC_DIR = None

# Mode d'exécution des commandes manuelles (boutons WOZ, joystick, états).
#   PARALLEL : tout se lance en même temps (comportement de l'ancien topic) ;
#              rejeté tant qu'un programme (EXCLUSIVE) tient le canal concerné
#   PREEMPT  : la dernière commande remplace celle en cours sur le même canal,
#              y compris le bloc en cours d'un programme
# (la politique s'applique par canal : speech, motion, display)
# Les programmes à blocs utilisent toujours EXCLUSIVE + attente du résultat.
DEFAULT_MODE = PARALLEL

# ── Per-robot session constants ──────────────────────────────────────────────────

_SESSION_POSTURES = {
    'stand': 'Stand', 'standinit': 'StandInit', 'standzero': 'StandZero',
    'sit': 'Sit', 'sitrelax': 'SitRelax', 'crouch': 'Crouch',
    'lyingback': 'LyingBack', 'lyingbelly': 'LyingBelly',
}

_SESSION_WALK = {
    'walk_forward':  (1.0,   0.0,  0.0),
    'walk_backward': (-1.0,  0.0,  0.0),
    'walk_left':     (0.0,   0.5,  0.0),
    'walk_right':    (0.0,  -0.5,  0.0),
    'turn_left':     (0.0,   0.0,  1.0),
    'turn_right':    (0.0,   0.0, -1.0),
    'stop':          (0.0,   0.0,  0.0),
}

_SESSION_EMOTIONS = {
    'happy':     (1.0, 1.0, 0.0),
    'sad':       (0.0, 0.0, 1.0),
    'angry':     (1.0, 0.0, 0.0),
    'neutral':   (1.0, 1.0, 1.0),
    'surprised': (0.0, 1.0, 1.0),
    'scared':    (0.5, 0.0, 0.5),
    'excited':   (1.0, 0.5, 0.0),
}

_SESSION_LANG = {
    'fr': 'French', 'fr-FR': 'French',
    'en': 'English', 'en-US': 'English', 'en-GB': 'English',
    'de': 'German',  'de-DE': 'German',
    'es': 'Spanish', 'es-ES': 'Spanish',
    'it': 'Italian', 'it-IT': 'Italian',
    'ja': 'Japanese', 'ja-JP': 'Japanese',
    'zh': 'Chinese', 'zh-CN': 'Chinese',
}

_SESSION_LED_GROUPS = {
    'eyes': 'FaceLeds', 'left_eye': 'LeftFaceLeds', 'right_eye': 'RightFaceLeds',
    'ears': 'EarLeds', 'left_ear': 'LeftEarLeds', 'right_ear': 'RightEarLeds',
    'chest': 'ChestLeds', 'feet': 'FeetLeds', 'head': 'BrainLeds',
    'shoulder': 'ShoulderLeds', 'left_shoulder': 'LeftShoulderLeds',
    'right_shoulder': 'RightShoulderLeds', 'all': 'AllLeds',
}

_SESSION_NAMED_COLORS = {
    'red': 0xFF0000, 'green': 0x00FF00, 'blue': 0x0000FF,
    'white': 0xFFFFFF, 'yellow': 0xFFFF00, 'cyan': 0x00FFFF,
    'magenta': 0xFF00FF, 'orange': 0xFF8000, 'purple': 0x800080,
    'pink': 0xFF69B4, 'off': 0x000000,
}

_STRIP_RE = re.compile(r'#[A-Z0-9]+#|\\sel=[^\\]+\\')

# Joystick walk/head maps (used in route handler)
_WALK_MAP = {
    'walk_fwd':    'walk_forward',
    'walk_back':   'walk_backward',
    'strife_left': 'walk_left',
    'strife_right': 'walk_right',
    'rotate_left': 'turn_left',
    'rotate_right': 'turn_right',
    'stop':        'stop',
}

_HEAD_MAP = {
    'up':        (0.0, -20.0),
    'down':      (0.0,  10.0),
    'left':      (+20.0,  0.0),
    'right':     (-20.0,  0.0),
    'upleft':    (+20.0, -20.0),
    'upright':   (-20.0, -20.0),
    'downleft':  (+10.0, +10.0),
    'downright': (-10.0, +10.0),
    'center':    (0.0,   0.0),
}


class RobotSession:
    def __init__(self, rid: int, bridge: RobotBridge, language: str, action_client: ActionClient):
        self.rid = rid
        self.bridge = bridge
        self.robot_type = "qtrobot" if isinstance(bridge, QTBridge) else "nao"
        self.language = language
        self.action_client = action_client

        # Woz related info
        self.child_name = ''
        self.adult_name = ''
        self.state = 'begin'
        self.auto_timer = None
        self._sm_lock = threading.Lock()
        self._prog_stop = threading.Event()
        self._prog_stop.set()  # not running initially
        self._prog_thread = None
        # goals bloquants (wait=True) en cours : ressource -> ClientGoalHandle, pour pouvoir les annuler
        self._cur_lock = threading.Lock()
        self._current = {}
        self.connected = False
        self.connecting = True
        self.error = ''
        self._closed = False

    def connect(self):
        self.connecting = True
        self.connected = False
        self.error = ''

        try:
            self.bridge.connect()
            if self._closed:
                self.bridge.disconnect()
                return
            self.connected = self.bridge.connected

            if not self.connected:
                self.error = 'Impossible de se connecter au robot'

        except Exception as exc:
            self.error = str(exc)
            self.bridge.log_warning(
                f'[WOZ] Robot {self.rid} connexion échouée: {exc}'
            )

        finally:
            self.connecting = False

    def connect_async(self):
        self.connecting = True
        threading.Thread(target=self.connect, daemon=True).start()

    def disconnect(self):
        self._closed = True
        self.connected = False
        if self.auto_timer:
            self.auto_timer.cancel()
        self.stop_program()
        self.bridge.disconnect()

    # ── Envoi de commandes ────────────────────────────────────────────────

    @staticmethod
    def _build_goal(action: str, kwargs: dict):
        goal = ExecuteCommand.Goal()
        goal.action = action

        if action == 'speak':
            goal.text = kwargs.get('text', '')
            goal.language = kwargs.get('language', 'fr-FR')

        elif action == 'move':
            goal.motion_name = kwargs.get('motion_name', '')
            goal.speed = float(kwargs.get('speed', 0.5))
            goal.duration_ms = int(kwargs.get('duration_ms', 0))

        elif action == 'display':
            goal.emotion = kwargs.get('emotion', '')
            goal.led_name = kwargs.get('led_name', '')
            goal.color = kwargs.get('color', 'white')
            goal.duration_ms = int(kwargs.get('duration_ms', 0))

        elif action in ('relax', 'stiffen'):
            goal.motion_name = kwargs.get('motion_name', 'body')

        elif action == 'volume':
            goal.value = float(kwargs.get('value', 50)) / 100.0

        else:
            return None
        return goal

    def exec_cmd(self, action: str, *, mode: int = DEFAULT_MODE,
                 wait: bool = False, stop: 'threading.Event | None' = None,
                 timeout: float = 120.0, **kwargs):
        """Envoie une commande au canal du robot qui la gère.

        mode : PARALLEL / PREEMPT / EXCLUSIVE (politique côté bridge).
        wait : True  → bloque jusqu'au résultat et lève si rejeté / échoué / annulé.
               False → fire-and-forget ; rejets et échecs sont seulement loggés.
        stop : Event optionnel ; s'il est posé pendant l'attente, le goal est annulé.
        """
        goal = self._build_goal(action, kwargs)
        if goal is None:
            self.bridge.log_warning(f'[WOZ] Unknown command: {action}')
            return None
        goal.execution_mode = mode

        # ressource visée (speech / motion / display)
        channel = ACTION_CHANNELS[action]
        client = self.action_client
        if not client.server_is_ready():
            msg = f"[WOZ] Robot {self.rid}: serveur d'action indisponible"
            if wait:
                raise RuntimeError(msg)
            self.bridge.log_warning(msg)
            return None

        send_future = client.send_goal_async(goal)

        # ── fire-and-forget ──────────────────────────────────────────────
        if not wait:
            send_future.add_done_callback(
                partial(self._on_goal_response, action, channel))
            return None

        # ── bloquant ─────────────────────────────────────────────────────
        handle = self._wait_future(send_future, timeout=5.0)
        if not handle.accepted:
            raise RuntimeError(
                f"Commande '{action}' rejetée (canal '{channel}' occupé ou bridge inactif)")

        with self._cur_lock:
            self._current[channel] = handle
        try:
            if stop is not None and stop.is_set():
                handle.cancel_goal_async()
            wrapped = self._wait_future(
                handle.get_result_async(), timeout=timeout)
        except TimeoutError:
            handle.cancel_goal_async()      # ne laisse pas le robot occupé
            raise
        finally:
            with self._cur_lock:
                if self._current.get(channel) is handle:
                    del self._current[channel]

        result = wrapped.result
        if not result.success:
            raise RuntimeError(result.message)
        return result

    def _on_goal_response(self, action, channel, future):
        """Callback executor : goal fire-and-forget accepté ou rejeté."""
        try:
            handle = future.result()
        except Exception as exc:
            self.bridge.log_warning(f"[WOZ] Robot {self.rid} '{
                                    action}': envoi échoué: {exc}")
            return
        if not handle.accepted:
            self.bridge.log_warning(
                f"[WOZ] Robot {self.rid} '{action}' rejetée (canal '{channel}' occupé ou inactif)")
            return
        handle.get_result_async().add_done_callback(
            partial(self._on_goal_result, action))

    def _on_goal_result(self, action, future):
        try:
            wrapped = future.result()
        except Exception as exc:
            self.bridge.log_warning(f"[WOZ] Robot {self.rid} '{
                                    action}': résultat perdu: {exc}")
            return
        res = wrapped.result
        if res.success:
            return
        if wrapped.status == GoalStatus.STATUS_CANCELED or 'préempt' in res.message:
            self.bridge.log_info(f"[WOZ] Robot {self.rid} '{
                                 action}' interrompue: {res.message}")
        else:
            self.bridge.log_warning(f"[WOZ] Robot {self.rid} '{
                                    action}' échouée: {res.message}")

    def _wait_future(self, future, timeout=None):
        event = threading.Event()
        future.add_done_callback(lambda _: event.set())

        if not event.wait(timeout):
            raise TimeoutError("ROS 2 action timed out.")

        return future.result()

    def _cancel_blocking_goals(self):
        with self._cur_lock:
            handles = list(self._current.values())
        for h in handles:
            try:
                h.cancel_goal_async()
            except Exception:
                pass

    def destroy_client(self):
        try:
            self.action_client.destroy()
        except Exception:
            pass

    # State machine

    def on_button(self, button_name: str):
        if self.auto_timer:
            self.auto_timer.cancel()
        self.enter_state(button_name)

    def enter_state(self, state_name: str):
        with self._sm_lock:
            self.state = state_name

        if state_name == 'end':
            return
        if state_name not in _s.states:
            self.bridge.log_warning(
                f'[WOZ] Session {self.rid} unknown state: {state_name}')
            return

        behavior, triggers = _s.states[state_name]
        self.bridge.log_info(f'[WOZ] Session {self.rid} → {state_name}')

        if behavior:
            try:
                self._execute_behavior(behavior)
            except Exception as exc:
                self.bridge.log_warning(
                    f'[WOZ] Session {self.rid} état {state_name}: {exc}')

        for trig in triggers:
            if trig[0] == 'time':
                if self.auto_timer:
                    self.auto_timer.cancel()
                self.auto_timer = threading.Timer(
                    float(trig[1]), self.enter_state, args=(trig[2],)
                )
                self.auto_timer.daemon = True
                self.auto_timer.start()
                break

    def _execute_behavior(self, beh: dict):
        """Lance parole / émotion / mouvement SANS attendre : ils partent en même
        temps sur leurs canaux respectifs (speech / display / motion)."""
        has_joints = 'h' in beh or 'la' in beh or 'ra' in beh

        txt = beh.get('s', '')
        if txt:
            txt = txt.replace('child_name', self.child_name)
            txt = txt.replace('adult_name', self.adult_name)
            txt = txt.replace('robot_name', self.robot_type or 'le robot')
            if txt.startswith('~'):
                txt = txt[1:]
            txt = _STRIP_RE.sub('', txt).strip()
            self.exec_cmd(action='speak', text=txt, language=self.language)

        emotion = beh.get('e', '')
        if emotion:
            self.exec_cmd(action='display', emotion=emotion)

        gesture = beh.get('g', '')
        if gesture and not has_joints:
            spd = beh.get('spd', 0.0)
            self.exec_cmd(action='move', motion_name=gesture, speed=spd)

        # Tête + bras en UN SEUL goal : sur un même canal, un 2e goal PREEMPT
        # annulerait le 1er.
        joints = []
        if 'h' in beh:
            yaw, pitch = beh['h']
            joints += [f'HeadYaw:{math.radians(yaw):.4f}',
                       f'HeadPitch:{math.radians(pitch):.4f}']
        if 'la' in beh:
            p, r, e = beh['la']
            joints += [f'LShoulderPitch:{math.radians(p):.4f}',
                       f'LShoulderRoll:{math.radians(r):.4f}',
                       f'LElbowRoll:{math.radians(e):.4f}']
        if 'ra' in beh:
            p, r, e = beh['ra']
            joints += [f'RShoulderPitch:{math.radians(p):.4f}',
                       f'RShoulderRoll:{math.radians(r):.4f}',
                       f'RElbowRoll:{math.radians(e):.4f}']
        if joints:
            self.exec_cmd(action='move', motion_name=','.join(joints))

    # Block program execution

    def run_program(self, program: list):
        # annule le programme précédent (et son goal EXCLUSIVE)
        self.stop_program()
        previous = self._prog_thread
        stop = threading.Event()
        self._prog_stop = stop

        def _run():
            try:
                # Le goal EXCLUSIVE du programme précédent doit être libéré
                if previous is not None and previous.is_alive():
                    previous.join(timeout=5.0)
                self._exec_blocks(program, stop)
            finally:
                stop.set()  # signal done only from top level

        self._prog_thread = threading.Thread(target=_run, daemon=True)
        self._prog_thread.start()

    def stop_program(self):
        self._prog_stop.set()
        self._cancel_blocking_goals()     # interrompt réellement le robot

    @property
    def program_running(self) -> bool:
        return not self._prog_stop.is_set()

    def _exec_blocks(self, blocks: list, stop: threading.Event):
        import random

        def cmd(**kw):
            # Programme : chaque appel est EXCLUSIVE et bloquant → ordre garanti
            self.exec_cmd(mode=EXCLUSIVE, wait=True, stop=stop, **kw)

        for block in blocks:
            if stop.is_set():
                return

            block_type = block.get('type', '')
            params = block.get('params', {})

            try:
                if block_type == 'move':
                    cmd(action='move',
                        motion_name=params.get('motion', ''),
                        speed=float(params.get('speed', 0.5)),
                        duration_ms=int(params.get('duration_ms', 0)))

                elif block_type == 'speak':
                    cmd(action='speak',
                        text=params.get('text', ''),
                        language=self.language)

                elif block_type == 'led':
                    cmd(action='display',
                        led_name=params.get('led_name', 'eyes'),
                        color=params.get('color', '#ffffff'))

                elif block_type == 'emotion':
                    cmd(action='display',
                        emotion=params.get('emotion', 'happy'))

                elif block_type == 'wait':
                    stop.wait(timeout=max(
                        0.0, float(params.get('seconds', 1.0))
                    ))

                elif block_type == 'repeat':
                    body = block.get('body', [])
                    count = max(1, int(params.get('count', 3)))

                    for _ in range(count):
                        if stop.is_set():
                            return
                        self._exec_blocks(body, stop)

                elif block_type == 'if_else':
                    condition = params.get('condition', 'always')
                    result = (
                        condition == 'always'
                        or (condition == 'random' and random.random() < 0.5)
                    )

                    branch = block.get(
                        'body' if result else 'else_body', []
                    )
                    self._exec_blocks(branch, stop)

            except Exception as exc:
                if stop.is_set():          # annulation voulue, pas une erreur
                    return
                self.bridge.log_warning(
                    f'[WOZ] Robot {self.rid} program block error '
                    f'({block_type}): {exc}'
                )

    def as_dict(self) -> dict:
        return {
            'rid':          self.rid,
            'host':         self.bridge._host,
            'robot_type':   self.robot_type,
            'connected':    self.connected,
            'connecting':   self.connecting,
            'error':        self.error,
        }


class WozNode(Node):

    def __init__(self, executor):
        import sys
        import av
        import faster_whisper
        super().__init__('woz_node')
        self.get_logger().info(
            f"[WOZ] python={sys.executable} av={
                av.__version__} ({av.__file__}) "
            f"faster_whisper={faster_whisper.__version__}")

        self.declare_parameter('woz_host', '0.0.0.0')
        self.declare_parameter('woz_port', 5555)
        self.declare_parameter('language', 'fr-FR')
        self.declare_parameter('naoqi_hosts', Parameter.Type.STRING_ARRAY)
        self.declare_parameter('qt_hosts', Parameter.Type.STRING_ARRAY)
        self.declare_parameter('sensors', False)
        self.declare_parameter('sound_sensitivity', 0.5)

        self._lang = self.get_parameter('language').value

        self._robots_lock = threading.Lock()
        self._robots = {}
        self._next_rid = 0
        self._executor = executor
        self._cb_group = ReentrantCallbackGroup()

        self._sensors_enabled = self.get_parameter('sensors').value
        self._sound_sensitivity = self.get_parameter(
            'sound_sensitivity'
        ).value

        def empty(n): return Parameter(n, Parameter.Type.STRING_ARRAY, [])
        nao_hosts = self.get_parameter_or(
            'naoqi_hosts', empty('naoqi_hosts')).value
        qt_hosts = self.get_parameter_or('qt_hosts', empty('qt_hosts')).value

        for host in nao_hosts:
            self.add_robot(host, 'nao')
        for host in qt_hosts:
            self.add_robot(host, 'qtrobot')

        self._discovery = RobotDiscovery()
        self._discovery.start()

        if not _HAS_FLASK:
            self.get_logger().error(
                '[WOZ] flask not installed — pip install flask')
            return

        host = self.get_parameter('woz_host').value
        port = self.get_parameter('woz_port').value

        threading.Thread(target=self._run_flask, args=(
            host, port), daemon=True).start()
        threading.Thread(target=_get_whisper, daemon=True).start()

        from ros2_robot_bridge.robot_discovery import _local_ips
        _ips = _local_ips() if host == '0.0.0.0' else [host]
        display_host = _ips[0] if _ips else host
        self.get_logger().info(
            f'[WOZ] Web interface → https://{display_host}:{port}')

    def destroy_node(self):
        with self._robots_lock:
            sessions = list(self._robots.values())
            self._robots.clear()

        for s in sessions:
            try:
                s.disconnect()
            except Exception as exc:
                self.get_logger().warning(
                    f'[WOZ] Erreur à la déconnexion du robot {s.rid}: {exc}'
                )
        stop = getattr(self._discovery, 'stop', None)
        if callable(stop):
            try:
                stop()
            except Exception as exc:
                self.get_logger().warning(
                    f'[WOZ] Erreur à l\'arrêt de la discovery : {exc}'
                )

        super().destroy_node()
    # ── Robot management ──────────────────────────────────────────────────────

    def add_robot(self, host: str, robot_type: str) -> int:

        with self._robots_lock:
            rid = self._next_rid
            self._next_rid += 1
        octet = host.split('.')[-1]
        ns = f"{robot_type}_{octet}"
        action_client = ActionClient(
            self, ExecuteCommand, f"/{ns}/execute_command",
            callback_group=self._cb_group)
        bridge = QTBridge(
            rid, host, ns, sensors=self._sensors_enabled) if robot_type == "qtrobot" else NaoBridge(rid, host, ns, sensors=self._sensors_enabled, sound_sensitivity=self._sound_sensitivity)
        self._executor.add_node(bridge)
        session = RobotSession(rid, bridge, self._lang,
                               action_client=action_client)
        with self._robots_lock:
            self._robots[rid] = session

        session.connect_async()
        self.get_logger().info(
            f"[WOZ] add_robot(rid={rid}, host={host!r}, type={robot_type!r})"
        )
        return rid

    def remove_robot(self, rid: int):
        with self._robots_lock:
            session = self._robots.pop(rid, None)
        if session:
            session.disconnect()
            session.destroy_client()
            self._executor.remove_node(session.bridge)
            session.bridge.destroy_node()

    def get_robot(self, rid: int) -> 'RobotSession | None':
        return self._robots.get(rid)

    def all_robots(self) -> list:
        with self._robots_lock:
            return [s.as_dict() for s in self._robots.values()]

    # ── Flask ─────────────────────────────────────────────────────────────────

    def _run_flask(self, host, port):
        kwargs = {}
        if _TEMPLATE_DIR and os.path.isdir(_TEMPLATE_DIR):
            kwargs['template_folder'] = _TEMPLATE_DIR
        if _STATIC_DIR and os.path.isdir(_STATIC_DIR):
            kwargs['static_folder'] = _STATIC_DIR
            kwargs['static_url_path'] = '/static'
        app = Flask(__name__, **kwargs)
        app.secret_key = 'woz'
        _register_routes(app, self)
        try:
            import OpenSSL  # noqa: F401
            ssl_ctx = 'adhoc'
        except ImportError:
            self.get_logger().warning(
                '[WOZ] pyopenssl not installed — serving HTTP (mic blocked on LAN). pip install pyopenssl'
            )
            ssl_ctx = None
        app.run(host=host, port=port, debug=False,
                use_reloader=False, ssl_context=ssl_ctx)


# ── Flask routes ──────────────────────────────────────────────────────────────

def _register_routes(app: 'Flask', node: WozNode):

    # ── Robot list / management ───────────────────────────────────────────────

    @app.route('/')
    def index():
        return redirect('/robots')

    # Legacy redirect so old bookmarks still work
    @app.route('/connect', methods=['GET'])
    def connect_legacy():
        return redirect('/robots')

    @app.route('/login', methods=['GET'])
    def login_legacy():
        return redirect('/robots')

    @app.route('/scenarios')
    @app.route('/reactions')
    @app.route('/maison')
    @app.route('/macros')
    @app.route('/vocal')
    def tab_legacy():
        return redirect('/robots')

    @app.route('/robots', methods=['GET', 'POST'])
    def robots_page():
        error = ''
        if request.method == 'POST':
            robot_type = request.form.get('robot_type', 'nao')
            robot_version = request.form.get('robot_version', '')
            robot_ip = request.form.get('robot_ip', '').strip()
            if not robot_ip:
                error = "Veuillez entrer l'adresse IP du robot."
            else:
                port = 9090 if robot_type == 'qtrobot' else 9559
                try:
                    with socket.create_connection((robot_ip, port), timeout=4):
                        pass
                    rid = node.add_robot(robot_ip, robot_type)
                    return redirect(f'/r/{rid}/login')
                except OSError as exc:
                    error = f"Robot non joignable à {robot_ip}:{port} — {exc}"
        return render_template('robots.html', robots=node.all_robots(), error=error)

    @app.route('/robots/<int:rid>/disconnect', methods=['POST'])
    def disconnect_robot(rid):
        node.remove_robot(rid)
        flask_session.pop(f'rid_{rid}_ok', None)
        return redirect('/robots')

    @app.route('/robots/status')
    def robots_status():
        return jsonify(node.all_robots())

    @app.route('/robots/scan')
    def robots_scan():
        return jsonify({
            'scanning': node._discovery.scanning,
            'robots':   node._discovery.robots,
        })

    @app.route('/robots/scan/refresh', methods=['POST'])
    def robots_scan_refresh():
        node._discovery.refresh()
        return jsonify({'ok': True})

    # ── Per-robot pages ───────────────────────────────────────────────────────

    def _session_ok(rid: int) -> bool:
        return node.get_robot(rid) is not None and bool(flask_session.get(f'rid_{rid}_ok'))

    @app.route('/r/<int:rid>/login', methods=['GET', 'POST'])
    def robot_login(rid):
        session = node.get_robot(rid)
        if session is None:
            return redirect('/robots')
        if request.method == 'POST':
            if not session.connected:
                return render_template('login.html', rid=rid, robot_ip=session.bridge._host,
                                       robot_type=session.robot_type,
                                       connecting=session.connecting,
                                       conn_error=session.error or 'Robot non connecté')
            fname = request.form.get('fname', '').strip() or 'Enfant'
            lname = request.form.get('lname', '').strip()
            fname2 = request.form.get('fname2', '').strip() or 'Accompagnant'
            session.child_name = f'{fname} {lname}'.strip()
            session.adult_name = fname2
            flask_session[f'rid_{rid}_ok'] = True
            session.enter_state('begin')
            return redirect(f'/r/{rid}/scenarios')
        return render_template('login.html', rid=rid, robot_ip=session.bridge._host,
                               robot_type=session.robot_type,
                               connecting=session.connecting,
                               conn_error=session.error)

    @app.route('/r/<int:rid>/')
    def robot_root(rid):
        return redirect(f'/r/{rid}/scenarios')

    def _render_tab(template: str, rid: int):
        if not _session_ok(rid):
            return redirect('/robots')
        session = node.get_robot(rid)
        child = session.child_name if session else ''
        return render_template(template, rid=rid, child_name=child)

    @app.route('/r/<int:rid>/scenarios')
    def robot_scenarios(rid):
        return _render_tab('scenarios.html', rid)

    @app.route('/r/<int:rid>/reactions')
    def robot_reactions(rid):
        return _render_tab('reactions.html', rid)

    @app.route('/r/<int:rid>/maison')
    def robot_maison(rid):
        return _render_tab('maison.html', rid)

    @app.route('/r/<int:rid>/macros')
    def robot_macros(rid):
        return _render_tab('macros.html', rid)

    @app.route('/r/<int:rid>/vocal')
    def robot_vocal(rid):
        return _render_tab('vocal.html', rid)

    @app.route('/r/<int:rid>/blocks')
    def robot_blocks(rid):
        return _render_tab('blocks.html', rid)

    @app.route('/r/<int:rid>/run_program', methods=['POST'])
    def robot_run_program(rid):
        if not _session_ok(rid):
            return jsonify({'error': 'not logged in'}), 403
        session = node.get_robot(rid)
        if session is None:
            return jsonify({'error': 'robot not connected'}), 404
        payload = request.get_json(silent=True) or {}
        session.run_program(payload.get('program', []))
        return jsonify({'ok': True})

    @app.route('/r/<int:rid>/stop_program', methods=['POST'])
    def robot_stop_program(rid):
        session = node.get_robot(rid)
        if session is None:
            return jsonify({'error': 'robot not connected'}), 404
        session.stop_program()
        return jsonify({'ok': True})

    @app.route('/r/<int:rid>/program_status')
    def robot_program_status(rid):
        session = node.get_robot(rid)
        if session is None:
            return jsonify({'running': False})
        return jsonify({'running': session.program_running})

    # ── Per-robot command endpoint ────────────────────────────────────────────

    @app.route('/r/<int:rid>/woz', methods=['POST'])
    def robot_woz(rid):
        session = node.get_robot(rid)
        if session is None:
            return jsonify({'error': 'robot not connected'}), 404

        payload = request.get_json(silent=True) or {}

        if 'motion' in payload:
            spd = max(0.1, min(1.0, float(payload.get('speed', 0.5))))
            session.exec_cmd(action='move', motion_name=str(
                payload['motion']), speed=spd)
            return jsonify({})

        if 'speak_text' in payload:
            session.exec_cmd(action='speak', text=str(
                payload['speak_text']), language=session.language)
            return jsonify({})

        if 'emotion' in payload and 'command' not in payload and 'walk' not in payload:
            session.exec_cmd(action='display', emotion=str(payload['emotion']))
            return jsonify({})

        if 'led_name' in payload:
            session.exec_cmd(action='display',
                             led_name=str(payload['led_name']),
                             color=str(payload.get('led_color', 'white')))
            return jsonify({})

        if payload.get('relax'):
            session.exec_cmd(action='relax', motion_name='body')
            return jsonify({})

        if payload.get('stiffen'):
            session.exec_cmd(action='stiffen')
            return jsonify({})

        if 'volume' in payload:
            try:
                level = max(0.0, min(100.0, float(payload['volume'])))
                session.exec_cmd(action='volume', value=level)
            except (ValueError, TypeError):
                pass
            return jsonify({})

        button = (payload.get('command') or
                  payload.get('direction') or
                  payload.get('walk') or '')
        if not button:
            return jsonify({})

        if button in _WALK_MAP:
            if button == 'stop' and session.program_running:
                session.stop_program()
            walk_spd = max(
                0.0, min(1.0, float(payload.get('walk_speed', 1.0))))
            session.exec_cmd(
                action='move', motion_name=_WALK_MAP[button], mode=PREEMPT, speed=walk_spd)
            return jsonify({})

        if button in _HEAD_MAP:
            yaw, pitch = _HEAD_MAP[button]
            session.exec_cmd(
                action='move',
                motion_name=f'HeadYaw:{math.radians(yaw):.4f},HeadPitch:{
                    math.radians(pitch):.4f}',
                speed=0.15,
            )
            return jsonify({})

        session.on_button(button)
        return jsonify({})

    # ── Per-robot transcription ───────────────────────────────────────────────

    @app.route('/r/<int:rid>/woz_transcribe', methods=['POST'])
    def robot_transcribe(rid):
        session = node.get_robot(rid)
        if session is None:
            return jsonify({'error': 'robot not connected'}), 404

        audio_file = request.files.get('audio')
        if not audio_file:
            return jsonify({'error': 'no audio'}), 400

        model = _get_whisper()
        if model is None:
            return jsonify({'error': 'faster-whisper non installé — pip install faster-whisper'}), 503

        with tempfile.NamedTemporaryFile(suffix='.webm', delete=False) as tmp:
            audio_file.save(tmp)
            tmp_path = tmp.name

        mode = request.form.get('mode', 'repeat')
        prompt = None
        temperature = 0.0 if mode == 'command' else 0.2
        if mode == 'command':
            prompt = (
                'debout, assis, salue, bonjour, applaudis, oui, non, arc, bras ouverts, '
                'donne, pointe, muscles, câlin, content, heureux, triste, rire, peur, '
                'confus, timide, excité, colère, réfléchis, danse, guitare, zombie, '
                'kung fu, avance, recule, gauche, droite, tourne, stop, arrête, '
                'relax, détends-toi, stiffen, raidis-toi'
            )

        try:
            import sys
            import av
            node.get_logger().info(f"[WOZ] python={sys.executable} av={
                av.__version__} {av.__file__}")
            segments, _ = model.transcribe(
                tmp_path, language='fr', initial_prompt=prompt,
                beam_size=5, temperature=temperature,
                condition_on_previous_text=False,
                vad_filter=True, vad_parameters={'min_silence_duration_ms': 300},
            )
            text = ' '.join(s.text.strip() for s in segments)
            node.get_logger().info(f'[WOZ] Session {
                rid} Whisper heard: {text!r}')
            return jsonify({'text': text})
        except Exception as exc:
            import sys
            import av
            node.get_logger().info(f"[WOZ] python={sys.executable} av={
                av.__version__} {av.__file__}")
            node.get_logger().warning(f'[WOZ] Session {
                rid} Whisper error: {exc}')
            return jsonify({'error': str(exc)}), 500
        finally:
            os.unlink(tmp_path)


# ── Entry point ───────────────────────────────────────────────────────────────

def main(args=None):
    rclpy.init(args=args)
    executor = MultiThreadedExecutor(num_threads=16)
    node = WozNode(executor)
    executor.add_node(node)
    try:
        executor.spin()
    except KeyboardInterrupt:
        pass
    finally:
        node.destroy_node()
        executor.shutdown()
        rclpy.try_shutdown()


if __name__ == '__main__':
    main()
