#!/usr/bin/env python3
"""
woz_node.py — Wizard-of-Oz web interface with multi-robot support.

Each connected robot gets its own WOZ session at /r/<rid>/.
The /robots page lets the operator add and disconnect robots.
Commands execute directly on the robot via qi (NAO/Pepper).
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
from std_msgs.msg import String as _RosString

try:
    from ros2_robot_bridge.msg import RobotConfig
    _HAS_MSG = True
except ImportError:
    _HAS_MSG = False

try:
    from flask import Flask, jsonify, render_template, request, redirect, session
    _HAS_FLASK = True
except ImportError:
    _HAS_FLASK = False

import ros2_robot_bridge.woz_states as _s  # noqa: E402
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

# ── Per-robot slot constants ──────────────────────────────────────────────────

_SLOT_POSTURES = {
    'stand': 'Stand', 'standinit': 'StandInit', 'standzero': 'StandZero',
    'sit': 'Sit', 'sitrelax': 'SitRelax', 'crouch': 'Crouch',
    'lyingback': 'LyingBack', 'lyingbelly': 'LyingBelly',
}

_SLOT_WALK = {
    'walk_forward':  (1.0,   0.0,  0.0),
    'walk_backward': (-1.0,  0.0,  0.0),
    'walk_left':     (0.0,   0.5,  0.0),
    'walk_right':    (0.0,  -0.5,  0.0),
    'turn_left':     (0.0,   0.0,  1.0),
    'turn_right':    (0.0,   0.0, -1.0),
    'stop':          (0.0,   0.0,  0.0),
}

_SLOT_EMOTIONS = {
    'happy':     (1.0, 1.0, 0.0),
    'sad':       (0.0, 0.0, 1.0),
    'angry':     (1.0, 0.0, 0.0),
    'neutral':   (1.0, 1.0, 1.0),
    'surprised': (0.0, 1.0, 1.0),
    'scared':    (0.5, 0.0, 0.5),
    'excited':   (1.0, 0.5, 0.0),
}

_SLOT_LANG = {
    'fr': 'French', 'fr-FR': 'French',
    'en': 'English', 'en-US': 'English', 'en-GB': 'English',
    'de': 'German',  'de-DE': 'German',
    'es': 'Spanish', 'es-ES': 'Spanish',
    'it': 'Italian', 'it-IT': 'Italian',
    'ja': 'Japanese', 'ja-JP': 'Japanese',
    'zh': 'Chinese', 'zh-CN': 'Chinese',
}

_SLOT_LED_GROUPS = {
    'eyes': 'FaceLeds', 'left_eye': 'LeftFaceLeds', 'right_eye': 'RightFaceLeds',
    'ears': 'EarLeds', 'left_ear': 'LeftEarLeds', 'right_ear': 'RightEarLeds',
    'chest': 'ChestLeds', 'feet': 'FeetLeds', 'head': 'BrainLeds',
    'shoulder': 'ShoulderLeds', 'left_shoulder': 'LeftShoulderLeds',
    'right_shoulder': 'RightShoulderLeds', 'all': 'AllLeds',
}

_SLOT_NAMED_COLORS = {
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


# ── Robot slot ────────────────────────────────────────────────────────────────

class _RobotSlot:
    """Holds a qi connection and per-robot WOZ state for one robot."""

    def __init__(self, rid: int, host: str, robot_type: str, robot_version: str,
                 language: str, logger):
        self.rid = rid
        self.host = host
        self.robot_type = robot_type
        self.robot_version = robot_version
        self.language = language
        self._log = logger

        self.child_name = ''
        self.adult_name = ''
        self.state = 'begin'
        self.auto_timer = None
        self._sm_lock = threading.Lock()

        self._qi = None
        self._posture = None
        self._motion = None
        self._tts = None
        self._leds = None
        self._behavior = None
        self._audio = None
        self._qt_client = None   # roslibpy.Ros for QTrobot
        self._qt_pubs = {}     # cached roslibpy.Topic publishers
        self._qt_joint_pos = {}    # last commanded joint angles (degrees)
        self.connected = False
        self.connecting = True
        self.error = ''

        self._prog_stop = threading.Event()
        self._prog_stop.set()  # not running initially

    def start_connect(self):
        threading.Thread(target=self._connect, daemon=True).start()

    def _connect(self):
        if self.robot_type == 'qtrobot':
            self._connect_qt()
            return
        try:
            import qi  # noqa: F401
            s = qi.Session()
            s.connect(f'tcp://{self.host}:9559')
            self._qi = s
            self._posture = s.service('ALRobotPosture')
            self._motion = s.service('ALMotion')
            self._tts = s.service('ALTextToSpeech')
            self._leds = s.service('ALLeds')
            self._behavior = s.service('ALBehaviorManager')
            self._audio = s.service('ALAudioDevice')
            try:
                life = s.service('ALAutonomousLife')
                life_disabled = life.getState() == 'disabled'
            except Exception:
                life = None
                life_disabled = False
            if not life_disabled and life is not None:
                try:
                    # stopFocus() first so Pepper's current activity releases
                    # its lock before we transition to disabled state.
                    try:
                        life.stopFocus()
                        self._log.info(
                            f'[WOZ] Slot {self.rid} autonomous life stopFocus done')
                    except Exception as exc:
                        self._log.info(
                            f'[WOZ] Slot {self.rid} stopFocus: {exc}')
                    life.setState('disabled')
                    self._log.info(f'[WOZ] Slot {
                                   self.rid} autonomous life setState disabled done, state={life.getState()!r}')
                except Exception as exc:
                    self._log.warning(
                        f'[WOZ] Slot {self.rid} failed to disable autonomous life: {exc}')
            elif life is not None:
                self._log.info(
                    f'[WOZ] Slot {self.rid} autonomous life already disabled')
            # Stop any stuck behaviors from previous sessions before stiffening.
            try:
                running = self._behavior.getRunningBehaviors()
                if running:
                    self._log.info(
                        f'[WOZ] Slot {self.rid} stopping running behaviors: {running}')
                    self._behavior.stopAllBehaviors()
            except Exception as exc:
                self._log.info(
                    f'[WOZ] Slot {self.rid} stopAllBehaviors: {exc}')
            # Always stiffen after setup.
            try:
                self._motion.wakeUp()
                self._log.info(f'[WOZ] Slot {self.rid} wakeUp done, isWakeUp={
                               self._motion.robotIsWakeUp()}')
            except Exception as exc:
                self._log.warning(
                    f'[WOZ] Slot {self.rid} wakeUp failed: {exc}')
                try:
                    self._motion.setStiffnesses('Body', 1.0)
                except Exception:
                    pass
            # Disable background autonomous movements (Pepper: breathing/shifting;
            # silently no-ops on NAO which lacks this service).
            try:
                s.service('ALBackgroundMovement').setEnabled(False)
            except Exception:
                pass
            try:
                s.service('ALListeningMovement').setEnabled(False)
            except Exception:
                pass
            try:
                from ros2_robot_bridge.robot_discovery import _naoqi_version_label
                system = s.service('ALSystem')
                robot_name = system.robotName().lower()
                if 'pepper' in robot_name:
                    self.robot_type = 'pepper'
                elif 'nao' in robot_name:
                    self.robot_type = 'nao'
                naoqi_ver = system.systemVersion()
                label = _naoqi_version_label(self.robot_type, naoqi_ver)
                if label:
                    self.robot_version = label
            except Exception:
                pass
            self.connected = True
            self.connecting = False
            self._log.info(f'[WOZ] Slot {self.rid} connected: {
                           self.host} ({self.robot_type} {self.robot_version})')
        except Exception as exc:
            self.connecting = False
            self.error = str(exc)
            self._log.error(f'[WOZ] Slot {self.rid} connect failed: {exc}')

    def _connect_qt(self):
        try:
            import roslibpy  # noqa: F401
        except ImportError:
            self.connecting = False
            self.error = 'roslibpy not installed'
            self._log.error(
                f'[WOZ] Slot {self.rid} QT connect failed: roslibpy not installed')
            return
        version = self.robot_version or 'qt1'
        topics = _QT_TOPICS.get(
            version, _QT_TOPICS['qt1']) if _HAS_QT_MAPS else {}

        def _on_ready():
            self.connected = True
            self.connecting = False
            self._log.info(f'[WOZ] Slot {self.rid} QT connected: {
                           self.host}:9090 ({version})')
            # Pre-advertise speech and emotion topics
            try:
                for key in ('speech', 'display_emotion'):
                    if key in topics and key not in self._qt_pubs:
                        t = roslibpy.Topic(
                            self._qt_client, topics[key], 'std_msgs/String')
                        t.advertise()
                        self._qt_pubs[key] = t
                if 'move' in topics and 'move' not in self._qt_pubs:
                    t = roslibpy.Topic(
                        self._qt_client, topics['move'], 'std_msgs/String')
                    t.advertise()
                    self._qt_pubs['move'] = t
                # Pre-advertise joint topics
                for group_key, topic_name in (_QT_JOINT_TOPICS.items() if _HAS_QT_MAPS else {}.items()):
                    key = f'traj_{group_key}'
                    if key not in self._qt_pubs:
                        t = roslibpy.Topic(
                            self._qt_client, topic_name, 'std_msgs/Float64MultiArray')
                        t.advertise()
                        self._qt_pubs[key] = t
            except Exception as exc:
                self._log.warning(
                    f'[WOZ] Slot {self.rid} QT advertise error: {exc}')

        try:
            self._qt_client = roslibpy.Ros(host=self.host, port=9090)
            self._qt_client.on_ready(_on_ready)
            self._qt_client.run()  # blocks until disconnected
        except Exception as exc:
            self.connecting = False
            self.error = str(exc)
            self._log.error(f'[WOZ] Slot {self.rid} QT connect failed: {exc}')

    def disconnect(self):
        if self.auto_timer:
            self.auto_timer.cancel()
            self.auto_timer = None
        try:
            if self._qi:
                self._qi.close()
        except Exception:
            pass
        try:
            if self._qt_client:
                self._qt_client.terminate()
        except Exception:
            pass
        self._qi = None
        self._qt_client = None
        self._qt_pubs = {}
        self.connected = False
        self.connecting = False

    # ── Command execution ─────────────────────────────────────────────────────

    def exec_cmd(self, action: str, **kwargs):
        if not self.connected:
            return
        threading.Thread(target=self._do_exec, args=(action,),
                         kwargs=kwargs, daemon=True).start()

    def _do_exec(self, action: str, **kwargs):
        is_qt = (self.robot_type == 'qtrobot')
        try:
            if action == 'speak':
                self._do_speak(kwargs.get('text', ''),
                               kwargs.get('language', self.language))
            elif action == 'move':
                self._do_move(kwargs.get('motion_name', ''),
                              float(kwargs.get('speed', 0.5)))
            elif action == 'display':
                self._do_display(
                    kwargs.get('emotion', ''),
                    kwargs.get('led_name', ''),
                    kwargs.get('color', 'white'),
                )
            elif action == 'relax':
                if is_qt:
                    pass  # QTrobot has no stiffness control via WOZ
                else:
                    if self._tts:
                        try:
                            self._tts.stopAll()
                        except Exception:
                            pass
                    part = kwargs.get('motion_name', 'body')
                    if self._motion:
                        if part == 'body':
                            self._motion.rest()
                        else:
                            self._motion.setStiffnesses(part, 0.0)
            elif action == 'stiffen':
                if not is_qt and self._motion:
                    self._motion.wakeUp()
            elif action == 'volume':
                if not is_qt:
                    level = int(float(kwargs.get('speed', 0.5)) * 100)
                    if self._audio:
                        self._audio.setOutputVolume(level)
        except Exception as exc:
            self._log.warning(
                f'[WOZ] Slot {self.rid} exec error ({action}): {exc}')

    def _do_speak(self, text: str, language: str):
        if not text:
            return
        if self.robot_type == 'qtrobot':
            pub = self._qt_pubs.get('speech')
            if pub and self._qt_client and self._qt_client.is_connected:
                import roslibpy
                pub.publish(roslibpy.Message({'data': text}))
            return
        if not self._tts:
            return
        nao_lang = _SLOT_LANG.get(language, 'French')
        self._tts.setLanguage(nao_lang)
        self._tts.say(text)

    def _do_move(self, motion_name: str, speed: float):
        if not motion_name:
            return
        if self.robot_type == 'qtrobot':
            self._do_move_qt(motion_name, speed)
            return
        mn_lower = motion_name.lower()

        # Posture
        posture = _SLOT_POSTURES.get(mn_lower)
        if posture and self._posture:
            self._posture.goToPosture(posture, max(0.1, min(1.0, speed)))
            return

        # Walk
        walk = _SLOT_WALK.get(motion_name)
        if walk is not None and self._motion:
            x, y, theta = walk
            if motion_name == 'stop':
                self._motion.stopMove()
            else:
                try:
                    self._motion.setStiffnesses('Body', 1.0)
                except Exception:
                    pass
                self._motion.moveToward(x * speed, y * speed, theta * speed)
            return

        # Raw joint control: Joint:angle[,Joint:angle,...]
        if ':' in motion_name and self._motion:
            pairs = [p.split(':') for p in motion_name.split(',') if ':' in p]
            joints = [p[0] for p in pairs]
            angles = [float(p[1]) for p in pairs]
            self._motion.setAngles(joints, angles, max(0.05, speed))
            return

        # Named gesture / behavior — resolve via nao_behavior_tables
        if self._behavior:
            try:
                if mn_lower in _NAO_BEHAVIORS:
                    path = _NAO_BEHAVIORS[mn_lower]
                    self._log.info(
                        f'[WOZ] Slot {self.rid} runBehavior → {path!r}')
                    self._behavior.runBehavior(path)
                    self._log.info(
                        f'[WOZ] Slot {self.rid} runBehavior done: {path!r}')
                    return
                if mn_lower in _QT_TO_NAO_BEHAVIOR:
                    nao_name = _QT_TO_NAO_BEHAVIOR[mn_lower]
                    if nao_name and nao_name in _NAO_BEHAVIORS:
                        self._behavior.runBehavior(_NAO_BEHAVIORS[nao_name])
                        return
                if mn_lower in _QT_TO_NAO_MOTION:
                    nao_name = _QT_TO_NAO_MOTION[mn_lower]
                    if nao_name and nao_name in _NAO_BEHAVIORS:
                        self._behavior.runBehavior(_NAO_BEHAVIORS[nao_name])
                        return
            except Exception as exc:
                self._log.warning(
                    f'[WOZ] Slot {self.rid} runBehavior error ({motion_name}): {exc}')
                # Try a known-good fallback for robots with a reduced animation set
                failed_path = _NAO_BEHAVIORS.get(mn_lower) or \
                    (_NAO_BEHAVIORS.get(_QT_TO_NAO_BEHAVIOR.get(mn_lower, '') or '')) or \
                    (_NAO_BEHAVIORS.get(_QT_TO_NAO_MOTION.get(mn_lower, '') or ''))
                if failed_path and failed_path in _BEHAVIOR_FALLBACKS:
                    try:
                        self._behavior.runBehavior(
                            _BEHAVIOR_FALLBACKS[failed_path])
                        return
                    except Exception:
                        pass
            # Last resort: try running as a raw behavior path
            try:
                if self._behavior.isBehaviorInstalled(motion_name):
                    self._behavior.runBehavior(motion_name)
                    return
            except Exception as exc:
                self._log.warning(
                    f'[WOZ] Slot {self.rid} raw behavior error ({motion_name}): {exc}')

        # Joint-angle gesture sequences (wave, nod, shake_head, arms_open, peekaboo, …)
        if mn_lower in _NAO_GESTURES and self._motion:
            gesture = _NAO_GESTURES[mn_lower]
            steps = gesture if isinstance(gesture, list) else (
                gesture.get('init', []) + gesture.get('loop',
                                                      []) + gesture.get('cleanup', [])
            )
            try:
                for joint_names, joint_angles, step_speed, pause in steps:
                    self._motion.angleInterpolationWithSpeed(
                        list(joint_names), [float(a) for a in joint_angles], float(step_speed))
                    if pause > 0:
                        time.sleep(pause)
            except Exception as exc:
                self._log.warning(
                    f'[WOZ] Slot {self.rid} gesture error ({motion_name}): {exc}')

    # ── QTrobot-specific helpers ──────────────────────────────────────────────

    def _qt_pub(self, key: str, data: str):
        """Publish a std_msgs/String to a pre-advertised QTrobot topic."""
        if not (self._qt_client and self._qt_client.is_connected):
            return
        pub = self._qt_pubs.get(key)
        if pub is None:
            return
        try:
            import roslibpy
            pub.publish(roslibpy.Message({'data': data}))
        except Exception as exc:
            self._log.warning(
                f'[WOZ] Slot {self.rid} QT pub error ({key}): {exc}')

    def _qt_pub_joints(self, group_key: str, joints: list, angles: list):
        """Publish a Float64MultiArray to a joint group topic."""
        if not (self._qt_client and self._qt_client.is_connected) or not _HAS_QT_MAPS:
            return
        order = _QT_JOINT_ORDER.get(group_key, [])
        requested = dict(zip(joints, angles))
        data = [requested.get(j, self._qt_joint_pos.get(j, 0.0))
                for j in order]
        for j, v in zip(order, data):
            self._qt_joint_pos[j] = v
        key = f'traj_{group_key}'
        pub = self._qt_pubs.get(key)
        if pub is None:
            return
        try:
            import roslibpy
            pub.publish(roslibpy.Message({
                'layout': {'dim': [], 'data_offset': 0},
                'data': data,
            }))
        except Exception as exc:
            self._log.warning(
                f'[WOZ] Slot {self.rid} QT joint pub error: {exc}')

    def _do_move_qt(self, motion_name: str, speed: float):
        if not _HAS_QT_MAPS:
            return
        raw = motion_name.strip()
        mn_lower = raw.lower()

        # Direct joint control: "Joint:angle,..."
        if ':' in raw:
            head_j, head_a = [], []
            left_j, left_a = [], []
            right_j, right_a = [], []
            _NAO_TO_QT = {
                'LShoulderPitch': 'LeftShoulderPitch', 'LShoulderRoll': 'LeftShoulderRoll',
                'LElbowRoll': 'LeftElbowRoll',
                'RShoulderPitch': 'RightShoulderPitch', 'RShoulderRoll': 'RightShoulderRoll',
                'RElbowRoll': 'RightElbowRoll',
            }
            for token in raw.split(','):
                if ':' not in token:
                    continue
                j, a = token.strip().split(':', 1)
                j = _NAO_TO_QT.get(j.strip(), j.strip())
                try:
                    angle = float(a.strip())
                except ValueError:
                    continue
                if j.startswith('Head'):
                    head_j.append(j)
                    head_a.append(angle)
                elif j.startswith('Left'):
                    left_j.append(j)
                    left_a.append(angle)
                elif j.startswith('Right'):
                    right_j.append(j)
                    right_a.append(angle)
            for gk, jl, al in [('head', head_j, head_a), ('left', left_j, left_a), ('right', right_j, right_a)]:
                if jl:
                    self._qt_pub_joints(gk, jl, al)
            return

        # Custom joint-keyframe gestures
        if mn_lower in _QT_CUSTOM_GESTURES:
            steps = _QT_CUSTOM_GESTURES[mn_lower]

            def _run_custom(steps=steps):
                for joints_dict, hold in steps:
                    h_j, h_a, l_j, l_a, r_j, r_a = [], [], [], [], [], []
                    for joint, angle in joints_dict.items():
                        if joint.startswith('Head'):
                            h_j.append(joint)
                            h_a.append(angle)
                        elif joint.startswith('Left'):
                            l_j.append(joint)
                            l_a.append(angle)
                        elif joint.startswith('Right'):
                            r_j.append(joint)
                            r_a.append(angle)
                    for gk, jl, al in [('head', h_j, h_a), ('left', l_j, l_a), ('right', r_j, r_a)]:
                        if jl:
                            self._qt_pub_joints(gk, jl, al)
                    time.sleep(hold)
            threading.Thread(target=_run_custom, daemon=True).start()
            return

        # Named gestures via QT_MOTION_MAP → /qt_robot/gesture/play
        qt_name = _QT_MOTION_MAP.get(mn_lower)
        if qt_name is None:
            return  # no equivalent
        if not qt_name.startswith('@'):
            qt_name = f'QT/{qt_name}'
        else:
            qt_name = qt_name[1:]  # strip '@'
        self._qt_pub('move', qt_name)

    def _do_display(self, emotion: str, led_name: str, color: str):
        if self.robot_type == 'qtrobot':
            if emotion and _HAS_QT_MAPS:
                qt_emotion = _QT_EMOTION_MAP.get(
                    emotion.lower(), emotion.lower())
                self._qt_pub('display_emotion', qt_emotion)
            return
        if not self._leds:
            return
        if emotion:
            r, g, b = _SLOT_EMOTIONS.get(emotion.lower(), (1.0, 1.0, 1.0))
            rgb_int = int(r * 255) << 16 | int(g * 255) << 8 | int(b * 255)
            try:
                self._leds.fadeRGB('FaceLeds',  rgb_int, 0.3)
                self._leds.fadeRGB('ChestLeds', rgb_int, 0.3)
            except Exception:
                pass
            return
        if led_name:
            rgb_int = _SLOT_NAMED_COLORS.get(color, 0xFFFFFF)
            if color.startswith('#') and len(color) == 7:
                try:
                    rgb_int = int(color[1:], 16)
                except ValueError:
                    pass
            group = _SLOT_LED_GROUPS.get(led_name, led_name)
            try:
                self._leds.fadeRGB(group, rgb_int, 0.3)
            except Exception:
                pass

    # ── State machine ─────────────────────────────────────────────────────────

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
            self._log.warning(
                f'[WOZ] Slot {self.rid} unknown state: {state_name}')
            return

        behavior, triggers = _s.states[state_name]
        self._log.info(f'[WOZ] Slot {self.rid} → {state_name}')

        if behavior:
            self._execute_behavior(behavior)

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

        if 'h' in beh:
            yaw, pitch = beh['h']
            self.exec_cmd(
                action='move',
                motion_name=f'HeadYaw:{math.radians(yaw):.4f},HeadPitch:{
                    math.radians(pitch):.4f}',
            )
        if 'la' in beh:
            p, r, e = beh['la']
            self.exec_cmd(
                action='move',
                motion_name=(f'LShoulderPitch:{math.radians(p):.4f},'
                             f'LShoulderRoll:{math.radians(r):.4f},'
                             f'LElbowRoll:{math.radians(e):.4f}'),
            )
        if 'ra' in beh:
            p, r, e = beh['ra']
            self.exec_cmd(
                action='move',
                motion_name=(f'RShoulderPitch:{math.radians(p):.4f},'
                             f'RShoulderRoll:{math.radians(r):.4f},'
                             f'RElbowRoll:{math.radians(e):.4f}'),
            )

    # ── Block program execution ───────────────────────────────────────────────

    def run_program(self, program: list):
        self._prog_stop.set()
        self._prog_stop = threading.Event()
        stop = self._prog_stop

        def _run():
            try:
                self._exec_blocks(program, stop)
            finally:
                stop.set()  # signal done only from top level
        threading.Thread(target=_run, daemon=True).start()

    def stop_program(self):
        self._prog_stop.set()

    @property
    def program_running(self) -> bool:
        return not self._prog_stop.is_set()

    def _exec_blocks(self, blocks: list, stop: threading.Event):
        import random as _rnd
        for block in blocks:
            if stop.is_set():
                return
            t = block.get('type', '')
            p = block.get('params', {})
            try:
                if t == 'move':
                    self._do_move(p.get('motion', ''),
                                  float(p.get('speed', 0.5)))
                elif t == 'speak':
                    self._do_speak(p.get('text', ''), self.language)
                elif t == 'led':
                    self._do_display(
                        '', p.get('led_name', 'eyes'), p.get('color', '#ffffff'))
                elif t == 'emotion':
                    self._do_display(p.get('emotion', 'happy'), '', '')
                elif t == 'wait':
                    stop.wait(timeout=max(0.0, float(p.get('seconds', 1.0))))
                elif t == 'repeat':
                    body = block.get('body', [])
                    count = max(1, int(p.get('count', 3)))
                    for _ in range(count):
                        if stop.is_set():
                            return
                        self._exec_blocks(body, stop)
                elif t == 'if_else':
                    cond = p.get('condition', 'always')
                    result = (cond == 'always') or (
                        cond == 'random' and _rnd.random() < 0.5)
                    branch = block.get('body' if result else 'else_body', [])
                    self._exec_blocks(branch, stop)
            except Exception as exc:
                self._log.warning(
                    f'[WOZ] Slot {self.rid} program block error ({t}): {exc}')

    def as_dict(self) -> dict:
        return {
            'rid':          self.rid,
            'host':         self.host,
            'robot_type':   self.robot_type,
            'robot_version': self.robot_version,
            'connected':    self.connected,
            'connecting':   self.connecting,
            'error':        self.error,
        }


# ── WOZ node ──────────────────────────────────────────────────────────────────

class WozNode(Node):

    def __init__(self):
        super().__init__('woz_node')

        self.declare_parameter('woz_host', '0.0.0.0')
        self.declare_parameter('woz_port', 5555)
        self.declare_parameter('language', 'fr-FR')

        self._lang = self.get_parameter('language').value
        self._robots: dict[int, _RobotSlot] = {}
        self._next_rid = 0
        self._robots_lock = threading.Lock()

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

    # ── Robot management ──────────────────────────────────────────────────────

    def add_robot(self, host: str, robot_type: str, robot_version: str) -> int:
        with self._robots_lock:
            rid = self._next_rid
            self._next_rid += 1
        slot = _RobotSlot(rid, host, robot_type, robot_version,
                          self._lang, self.get_logger())
        slot.start_connect()
        with self._robots_lock:
            self._robots[rid] = slot
        return rid

    def remove_robot(self, rid: int):
        with self._robots_lock:
            slot = self._robots.pop(rid, None)
        if slot:
            slot.disconnect()

    def get_robot(self, rid: int) -> '_RobotSlot | None':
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
                    rid = node.add_robot(robot_ip, robot_type, robot_version)
                    return redirect(f'/r/{rid}/login')
                except OSError as exc:
                    error = f"Robot non joignable à {robot_ip}:{port} — {exc}"
        return render_template('robots.html', robots=node.all_robots(), error=error)

    @app.route('/robots/<int:rid>/disconnect', methods=['POST'])
    def disconnect_robot(rid):
        node.remove_robot(rid)
        session.pop(f'rid_{rid}_ok', None)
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

    def _slot_ok(rid: int) -> bool:
        return node.get_robot(rid) is not None and bool(session.get(f'rid_{rid}_ok'))

    @app.route('/r/<int:rid>/login', methods=['GET', 'POST'])
    def robot_login(rid):
        slot = node.get_robot(rid)
        if slot is None:
            return redirect('/robots')
        if request.method == 'POST':
            if not slot.connected:
                return render_template('login.html', rid=rid, robot_ip=slot.host,
                                       robot_type=slot.robot_type,
                                       connecting=slot.connecting,
                                       conn_error=slot.error or 'Robot non connecté')
            fname = request.form.get('fname', '').strip() or 'Enfant'
            lname = request.form.get('lname', '').strip()
            fname2 = request.form.get('fname2', '').strip() or 'Accompagnant'
            slot.child_name = f'{fname} {lname}'.strip()
            slot.adult_name = fname2
            session[f'rid_{rid}_ok'] = True
            slot.enter_state('begin')
            return redirect(f'/r/{rid}/scenarios')
        return render_template('login.html', rid=rid, robot_ip=slot.host,
                               robot_type=slot.robot_type,
                               connecting=slot.connecting,
                               conn_error=slot.error)

    @app.route('/r/<int:rid>/')
    def robot_root(rid):
        return redirect(f'/r/{rid}/scenarios')

    def _render_tab(template: str, rid: int):
        if not _slot_ok(rid):
            return redirect('/robots')
        slot = node.get_robot(rid)
        child = slot.child_name if slot else ''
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
        if not _slot_ok(rid):
            return jsonify({'error': 'not logged in'}), 403
        slot = node.get_robot(rid)
        if slot is None:
            return jsonify({'error': 'robot not connected'}), 404
        payload = request.get_json(silent=True) or {}
        slot.run_program(payload.get('program', []))
        return jsonify({'ok': True})

    @app.route('/r/<int:rid>/stop_program', methods=['POST'])
    def robot_stop_program(rid):
        slot = node.get_robot(rid)
        if slot is None:
            return jsonify({'error': 'robot not connected'}), 404
        slot.stop_program()
        return jsonify({'ok': True})

    @app.route('/r/<int:rid>/program_status')
    def robot_program_status(rid):
        slot = node.get_robot(rid)
        if slot is None:
            return jsonify({'running': False})
        return jsonify({'running': slot.program_running})

    # ── Per-robot command endpoint ────────────────────────────────────────────

    @app.route('/r/<int:rid>/woz', methods=['POST'])
    def robot_woz(rid):
        slot = node.get_robot(rid)
        if slot is None:
            return jsonify({'error': 'robot not connected'}), 404

        payload = request.get_json(silent=True) or {}

        if 'motion' in payload:
            spd = max(0.1, min(1.0, float(payload.get('speed', 0.5))))
            slot.exec_cmd(action='move', motion_name=str(
                payload['motion']), speed=spd)
            return jsonify({})

        if 'speak_text' in payload:
            slot.exec_cmd(action='speak', text=str(
                payload['speak_text']), language=slot.language)
            return jsonify({})

        if 'emotion' in payload and 'command' not in payload and 'walk' not in payload:
            slot.exec_cmd(action='display', emotion=str(payload['emotion']))
            return jsonify({})

        if 'led_name' in payload:
            slot.exec_cmd(action='display',
                          led_name=str(payload['led_name']),
                          color=str(payload.get('led_color', 'white')))
            return jsonify({})

        if payload.get('relax'):
            slot.exec_cmd(action='relax', motion_name='body')
            return jsonify({})

        if payload.get('stiffen'):
            slot.exec_cmd(action='stiffen')
            return jsonify({})

        if 'volume' in payload:
            try:
                level = max(0.0, min(1.0, float(payload['volume']) / 100.0))
                slot.exec_cmd(action='volume', speed=level)
            except (ValueError, TypeError):
                pass
            return jsonify({})

        button = (payload.get('command') or
                  payload.get('direction') or
                  payload.get('walk') or '')
        if not button:
            return jsonify({})

        if button in _WALK_MAP:
            walk_spd = max(
                0.0, min(1.0, float(payload.get('walk_speed', 1.0))))
            slot.exec_cmd(
                action='move', motion_name=_WALK_MAP[button], speed=walk_spd)
            return jsonify({})

        if button in _HEAD_MAP:
            yaw, pitch = _HEAD_MAP[button]
            slot.exec_cmd(
                action='move',
                motion_name=f'HeadYaw:{math.radians(yaw):.4f},HeadPitch:{
                    math.radians(pitch):.4f}',
                speed=0.15,
            )
            return jsonify({})

        slot.on_button(button)
        return jsonify({})

    # ── Per-robot transcription ───────────────────────────────────────────────

    @app.route('/r/<int:rid>/woz_transcribe', methods=['POST'])
    def robot_transcribe(rid):
        slot = node.get_robot(rid)
        if slot is None:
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
            segments, _ = model.transcribe(
                tmp_path, language='fr', initial_prompt=prompt,
                beam_size=5, temperature=temperature,
                condition_on_previous_text=False,
                vad_filter=True, vad_parameters={'min_silence_duration_ms': 300},
            )
            text = ' '.join(s.text.strip() for s in segments)
            node.get_logger().info(f'[WOZ] Slot {rid} Whisper heard: {text!r}')
            return jsonify({'text': text})
        except Exception as exc:
            node.get_logger().warning(f'[WOZ] Slot {rid} Whisper error: {exc}')
            return jsonify({'error': str(exc)}), 500
        finally:
            os.unlink(tmp_path)


# ── Entry point ───────────────────────────────────────────────────────────────

def main(args=None):
    rclpy.init(args=args)
    node = WozNode()
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        node.destroy_node()
        rclpy.try_shutdown()


if __name__ == '__main__':
    main()
