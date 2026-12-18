#!/usr/bin/env python3
"""
    woz_node.py — interface web Wizard-of-Oz avec support multi-robot.

    Chaque robot connecté reçoit sa propre session WOZ de chemin /r/<rid>.
    La page /robots permets de (dé)connecté des robots depuis l'interface web.
    Les commandes sont exécutés par les sous classes de RobotBridge.
"""
import math
import os
import random
import rclpy
import re
import socket
import tempfile
import threading

from action_msgs.msg import GoalStatus
from functools import partial
from rclpy.action import ActionClient
from rclpy.callback_groups import ReentrantCallbackGroup
from rclpy.executors import MultiThreadedExecutor
from rclpy.node import Node
from ros2_robot_bridge.action import ExecuteCommand
from ros2_robot_bridge.base_bridge import (
    PARALLEL, PREEMPT, EXCLUSIVE,
    RobotBridge, ACTION_CHANNELS, CHANNEL_ACTIONS,
)
from ros2_robot_bridge.nao_bridge import NaoBridge
from ros2_robot_bridge.nao_tables import BEHAVIORS
from ros2_robot_bridge.qt_bridge import QTBridge
# EXPERIMENTAL
# from ros2_robot_bridge.reachy_bridge import ReachyBridge
from ros2_robot_bridge.story_parser import convertir_texte
from ros2_robot_bridge.voices import (
    load_texts as _load_texts, store_texts as _store_texts,
    load_theatre_voices as _load_theatre_voices, voice_tags as _voice_tags,
)

try:
    from rclpy.parameter import Parameter
    _HAS_MSG = True
except ImportError:
    _HAS_MSG = False

try:
    from flask import (Flask, jsonify, render_template,
                       request, redirect, session as flask_session)
    _HAS_FLASK = True
except ImportError:
    _HAS_FLASK = False

import ros2_robot_bridge.woz_states as s_machine  # noqa: E402
from ros2_robot_bridge.robot_discovery import RobotDiscovery  # noqa: E402

# Whisper (lazy)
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


_texts_lock = threading.Lock()


try:
    from ament_index_python.packages import (
        get_package_share_directory as _gpsd)

    _share = _gpsd('ros2_robot_bridge')
    _TEMPLATE_DIR = os.path.join(_share, 'woz_templates')
    _STATIC_DIR = os.path.join(_share, 'woz_static')
except Exception:
    _TEMPLATE_DIR = None
    _STATIC_DIR = None

# Mode d'exécution des commandes manuelles (boutons WOZ, joystick, états).
#   PARALLEL  : tout se lance en même temps (comportement de l'ancien topic) ;
#               rejeté tant qu'un programme (EXCLUSIVE) tient le canal
#   PREEMPT   : la dernière commande remplace celle en cours sur le même canal,
#               y compris le bloc en cours d'un programme
#   EXCLUSIVE : tant que la commande courante n'est pas annulée ou terminée,
#               les autres sont rejetées
# Les programmes à blocs utilisent toujours EXCLUSIVE + attente du résultat.
DEFAULT_MODE = PARALLEL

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

HEAD_YAW_MAX = 30.0
HEAD_PITCH_UP_MAX = 20.0
HEAD_PITCH_DOWN_MAX = 15.0


class RobotSession:
    """Session WOZ associée à un robot connecté.

    Regroupe tout ce qui est propre à UN robot :
    - bridge : l'adaptateur ROS2 vers NaoQi (NaoBridge) ou ROS1 (QTBridge),
               sert à piloter le robot.
    - action_client : le client de l'action ROS2 /<ns>/execute_command tout ce
                      que l'interface WOZ déclenche passe par un goal sur cette
                      action, de même que le controle des robots par CLI ros2
    - state machine : la machine à état de la session, pilotée par les routes
                      Flask
    - programmes "en blocs" : séquence d'action construite dans l'interface WOZ
                            exécuté dans un thread dédié, chaque bloc devenant
                            un goal EXCLUSIVE (bloquant)


    WozNode en crée une par robot connexté, (clé: "rid"), et les routes Flask
    "/r/<rid>/..." y accèdent.

    """

    def __init__(self, rid: int, bridge: RobotBridge, language: str,
                 action_client: ActionClient):

        # Identifiant de session
        self.rid = rid
        self.bridge = bridge

        # Déduit du type de bridge, sert pour les tables de gestes, de led et
        # les topics des sensors
        # EXPERIMENTAL
        # self.robot_type = "qtrobot" if isinstance(bridge, QTBridge) else \
        #     "reachy" if isinstance(bridge, ReachyBridge) else "nao"
        self.robot_type = "qtrobot" if isinstance(bridge, QTBridge) else "nao"

        # Langue parlée par défaut, fixée une fois à la création, puis passé à
        # chaque goal 'speak'
        self.language = language

        # Client ActionClient vers /<robot_type>_<rid>/execute_command,
        self.action_client = action_client

        # Information pour l'utilisation en situation d'expérience médicale,
        # remplace child_name et adult_name dans les textes des behaviors
        self.child_name = ''
        self.adult_name = ''

        # État de départ de la state machine, 'end' est terminal
        self.state = 'begin'
        self.auto_timer = None  # timer d'une transition automatique
        self._sm_lock = threading.Lock()  # protège 'state'

        # Programme "en bloc": _prog_stop est SET quand aucun programme ne
        # tourne, clear au lancement, set à nouveau à la fin, ou à l'arrêt
        # demandé
        self._prog_stop = threading.Event()
        self._prog_stop.set()  # not running initially
        self._prog_thread = None

        # État de connexion vu par l'UI
        self.connected = False
        self.connecting = True
        self.error = ''
        self._closed = False

    def connect(self):
        """
            Connexion au robot (bloquante), met à jour les états de connexion
            pour l'UI
        """

        self.connecting = True
        self.connected = False
        self.error = ''

        try:
            # Bloque jusqu'à l'établissement de la connexion
            # (NAOqi ou rosbridge)
            self.bridge.connect()
            if self._closed:    # déconnexion demandée pdt la connexion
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
        """Lance connect() dans un thread, ne bloque pas la route Flask"""

        self.connecting = True
        threading.Thread(target=self.connect, daemon=True).start()

    def disconnect(self):
        """Déconnexion définitive : timer + programme annulés, bridge fermé"""

        self._closed = True
        self.connected = False
        if self.auto_timer:
            self.auto_timer.cancel()
        self.stop_program()
        self.bridge.disconnect()

    # ── Envoi de commandes ────────────────────────────────────────────────

    @staticmethod
    def _build_goal(action: str, kwargs: dict):
        """
            kwargs interface Woz -> goal ExecuteCommand rempli selon l'action
            Renvoie none si l'action est inconnue
        """

        goal = ExecuteCommand.Goal()
        goal.action = action

        if action == 'speak':
            goal.text = kwargs.get('text', '')
            goal.language = kwargs.get('language', 'fr-FR')
            goal.voice = kwargs.get('voice', '')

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
        """
            Envoie une commande au bridge du robot visé.

            mode : PARALLEL / PREEMPT / EXCLUSIVE (politique côté bridge).
            wait : True  → bloque jusqu'au résultat et lève si rejeté / échoué
                   / annulé.
                   False → fire-and-forget ; rejets et échecs sont seulement
                   loggés.
            stop : Event optionnel ; s'il est posé pendant l'attente, le goal
                   est annulé.
        """

        goal = self._build_goal(action, kwargs)
        wait = (mode == EXCLUSIVE) or wait
        if goal is None:
            self.bridge.log_warning(f'[WOZ] Unknown command: {action}')
            return None
        goal.execution_mode = mode
        self.bridge.log_info(f"goal : {goal}")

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

        try:
            # stop posé pendant l'envoi : le bridge n'a pas pu l'annuler
            if stop is not None and stop.is_set():
                handle.cancel_goal_async()
            wrapped = self._wait_future(
                handle.get_result_async(), timeout=timeout)
        except TimeoutError:
            handle.cancel_goal_async()      # ne laisse pas le robot occupé
            raise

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
                f"[WOZ] Robot {self.rid} '{action}' rejetée (canal '{channel}'\
                        occupé ou inactif)")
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
        if (wrapped.status == GoalStatus.STATUS_CANCELED
                or 'preempt' in res.message
                or 'cancel' in res.message
                or 'préempt' in res.message):
            self.bridge.log_info(f"[WOZ] Robot {self.rid} '{
                                 action}' interrompue: {res.message}")
        else:
            self.bridge.log_warning(f"[WOZ] Robot {self.rid} '{
                                    action}' échouée: {res.message}")

    def _wait_future(self, future, timeout=None):
        """
            Attend un ROS Future avec un threading Event, lève TimeoutError en
            en cas de dépassement
        """

        event = threading.Event()
        future.add_done_callback(lambda _: event.set())

        if not event.wait(timeout):
            raise TimeoutError("ROS 2 action timed out.")

        return future.result()

    def destroy_client(self):
        """Détruit l'ActionClient, à appeler avant remove_node(bridge)"""
        try:
            self.action_client.destroy()
        except Exception:
            pass

    # State machine

    def on_button(self, button_name: str, voice: str = ''):
        """
            Bouton WOZ de l'état courant : annule le timer auto en attente,
            change d'état, (le wizard reste maitre des transitions
        """

        if self.auto_timer:
            self.auto_timer.cancel()
        self.enter_state(button_name, voice)

    def enter_state(self, state_name: str, voice: str = ''):
        """
            Change d'état, exécute son comportement, puis programme la première
            transition 'time' rencontrée
        """

        with self._sm_lock:
            self.state = state_name

        if state_name == 'end':  # État terminal, plus rien à faire
            return
        if state_name not in s_machine.states:
            self.bridge.log_warning(
                f'[WOZ] Session {self.rid} unknown state: {state_name}')
            return

        # Table woz_states : state -> (behavior dict, liste de triggers)
        behavior, triggers = s_machine.states[state_name]
        self.bridge.log_info(f'[WOZ] Session {self.rid} → {state_name}')

        if behavior:
            try:
                self._execute_behavior(behavior, voice)
            except Exception as exc:
                self.bridge.log_warning(
                    f'[WOZ] Session {self.rid} état {state_name}: {exc}')

        for trig in triggers:
            if trig[0] == 'time':  # Le premier trigger time gagne
                if self.auto_timer:
                    self.auto_timer.cancel()
                self.auto_timer = threading.Timer(
                    float(trig[1]), self.enter_state, args=(trig[2], voice)
                )
                self.auto_timer.daemon = True
                self.auto_timer.start()
                break

    def _execute_behavior(self, beh: dict, voice: str = ''):
        """Lance parole / émotion / mouvement SANS attendre : ils partent en même
        temps sur leurs canaux respectifs (speech / display / motion)."""
        has_joints = 'h' in beh or 'la' in beh or 'ra' in beh

        txt = beh.get('s', '')
        if isinstance(txt, list):
            txt = random.choice(txt)
        if txt:
            txt = txt.replace('child_name', self.child_name)
            txt = txt.replace('adult_name', self.adult_name)
            txt = txt.replace('robot_name', self.robot_type or 'le robot')
            if txt.startswith('~'):
                txt = txt[1:]
            txt = _STRIP_RE.sub('', txt).strip()
            self.exec_cmd(action='speak', text=txt,
                          language=self.language, voice=voice)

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
        """
            Joue une séquence de blocs dans un thread dédié (non bloquant pour
            Flask). Un seul programme à la fois : le précédent est stoppé, puis
            attendu avant de lancer le nouveau
        """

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
                stop.set()  # signal uniquement depuis l'interface web

        self._prog_thread = threading.Thread(target=_run, daemon=True)
        self._prog_thread.start()

    def stop_program(self):
        """
            Demande l'arrêt du programme : plus aucun bloc n'est lancé (Event),
            et le bridge annule les goals en cours et interrompt le robot.
        """
        self._prog_stop.set()
        self.bridge.cancel_all_goals()

    def stop_channel(self, channel: str):
        """Coupe un seul canal du robot (speech / motion / display)."""
        self.bridge.cancel_channel(channel)

    def emergency_stop(self):
        """
            STOP d'urgence : programme en blocs, transition automatique de la
            state machine, et tout ce que fait le robot (côté bridge).
        """
        self._prog_stop.set()
        if self.auto_timer:
            self.auto_timer.cancel()
        self.bridge.emergency_stop()

    @property
    def program_running(self) -> bool:
        return not self._prog_stop.is_set()

    def _exec_blocks(self, blocks: list, stop: threading.Event):
        """
            Exécute récursivement une liste de blocs jusqu'à stop ou fin
            Arrêt effectif uniquement aux "frontières" des blocs (stop.is_set
            vérifié en tête de boucle, pendant les wait/repeat ou à
            l'annulation du goal courant)
        """
        import random

        def cmd(**kw):
            # Chaque appel est EXCLUSIVE et bloquant → ordre garanti
            self.exec_cmd(mode=EXCLUSIVE, wait=True, stop=stop, **kw)

        for block in blocks:
            if stop.is_set():   # Annulation demandée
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
    """
        Noeud ROS2 hébergeant l'interface web Wizard-of-Oz

        Crée une RobotSession par robot connecté, et ajoutes les bridges au
        MultiThreadedExecutor.
        Sert l'interface WOZ (Flask, HTTPS si pyopenssl est présent) dans un
        thread daemon.
        lance la découverte réseau des robots et load faster-whisper (plus ou
        moins cassé)

        Le noeud lui même n'exécute aucun callback bloquant, tout le travail
        est dans les bridges et les threads
    """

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

        self.declare_parameter('whisper', True)
        self._whisper = self.get_parameter('whisper').value

        try:
            import av
            av_info = f"av={av.__version__} ({av.__file__})"
        except ImportError:
            av_info = "av=absent"
        if not self._whisper:
            whisper_info = "désactivé (whisper:=false)"
        else:
            try:
                import faster_whisper
                whisper_info = faster_whisper.__version__
            except ImportError:
                whisper_info = "demandé mais absent — pip install faster-whisper"
        self.get_logger().info(
            f"[WOZ] python={sys.executable} {av_info} faster_whisper={whisper_info}")

        # Robots ajoutés au lancement, passé en argument de ros2 launch ...
        self.declare_parameter('naoqi_hosts', Parameter.Type.STRING_ARRAY)
        self.declare_parameter('qt_hosts', Parameter.Type.STRING_ARRAY)
        # EXPERIMENTAL
        # self.declare_parameter('reachy_hosts', Parameter.Type.STRING_ARRAY)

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

        # Robots passés en arguments : ajouts immédiat, connexion non bloquante
        # lancées en async
        for host in nao_hosts:
            self.add_robot(host, 'nao')
        for host in qt_hosts:
            self.add_robot(host, 'qtrobot')
        # EXPERIMENTAL
        # reachy_hosts = self.get_parameter_or(
        #     'reachy_hosts', empty('reachy_hosts')).value
        # for host in reachy_hosts:
        #     self.add_robot(host, 'reachy')

        self._discovery = RobotDiscovery()
        self._discovery.start()

        if not _HAS_FLASK:
            self.get_logger().error(
                '[WOZ] flask not installed — pip install flask')
            return      # Le noeud ROS reste vivant, CLI toujours possible

        host = self.get_parameter('woz_host').value
        port = self.get_parameter('woz_port').value

        threading.Thread(target=self._run_flask, args=(
            host, port), daemon=True).start()
        if self._whisper:
            threading.Thread(target=_get_whisper, daemon=True).start()
        from ros2_robot_bridge.robot_discovery import _local_ips
        _ips = _local_ips() if host == '0.0.0.0' else [host]
        display_host = _ips[0] if _ips else host
        self.get_logger().info(
            f'[WOZ] Web interface → https://{display_host}:{port}')

    def destroy_node(self):
        """
            Déconnexion de tous les robots, stop la discovery
        """
        with self._robots_lock:
            rids = list(self._robots.keys())
            self._robots.clear()

        for rid in rids:
            try:
                self.remove_robot(rid)
            except Exception as exc:
                self.get_logger().warning(
                    f'[WOZ] Erreur à la déconnexion du robot {rid}: {exc}'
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

    # Robot management

    def add_robot(self, host: str, robot_type: str) -> int:
        """
            Crée et enregistre une session robot, lance la connexion en async
            (non bloquant)
            robot_type : 'nao' (ou 'pepper') -> NaoBridge,
                         'qtrobot' -> QTBridge,
            Le namespace est déduit du dernier octet de l'IP
        """

        with self._robots_lock:
            rid = self._next_rid
            self._next_rid += 1

        octet = host.split('.')[-1]
        ns = f"{robot_type}_{octet}"

        # ActionClient sur woz_node
        action_client = ActionClient(
            self, ExecuteCommand, f"/{ns}/execute_command",
            callback_group=self._cb_group)

        if robot_type == "qtrobot":
            bridge = QTBridge(rid, host, ns)
        # EXPERIMENTAL
        # elif robot_type == "reachy":
        #     bridge = ReachyBridge(rid, host, ns)
        else:
            bridge = NaoBridge(rid, host, ns, sensors=self._sensors_enabled,
                               sound_sensitivity=self._sound_sensitivity)
        # Bridge ajouté à l'executor avant connect_async, ses callbacks doivent
        # tourner pendant la connexion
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
        """
            Déconnecte proprement un robot : session, ActionClient, bridge.
        """
        with self._robots_lock:
            session = self._robots.pop(rid, None)
        if session:
            session.disconnect()
            session.destroy_client()
            self._executor.remove_node(session.bridge)
            session.bridge.destroy_node()

    def get_robot(self, rid: int) -> 'RobotSession | None':
        """
            Session d'un robot, ou None si rid inconnu
        """
        return self._robots.get(rid)

    def all_robots(self) -> list:
        with self._robots_lock:
            return [s.as_dict() for s in self._robots.values()]

    # Flask

    def _run_flask(self, host, port):
        """
            Lance le serveur web dans un thread daemon.
            Templates/statics pris dans le share du package (installé par
            colcon).
        """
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


# Flask routes

def _register_routes(app: 'Flask', node: WozNode):
    # Robot list / management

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
                if robot_type == 'qtrobot':
                    port = 9090
                # EXPERIMENTAL
                # elif robot_type == 'reachy':
                #     port = 8000
                else:
                    port = 9559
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

    @app.route('/r/<int:rid>/theatre')
    def robot_theatre(rid):
        return _render_tab('theatre.html', rid)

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

    @app.route('/r/<int:rid>/emergency_stop', methods=['POST'])
    def robot_emergency_stop(rid):
        # Volontairement sans _session_ok : un arrêt d'urgence ne doit jamais
        # être refusé (comme stop_program).
        session = node.get_robot(rid)
        if session is None:
            return jsonify({'error': 'robot not connected'}), 404
        session.emergency_stop()
        return jsonify({'ok': True})

    @app.route('/r/<int:rid>/stop_channel/<channel>', methods=['POST'])
    def robot_stop_channel(rid, channel):
        session = node.get_robot(rid)
        if session is None:
            return jsonify({'error': 'robot not connected'}), 404
        if channel not in CHANNEL_ACTIONS:
            return jsonify({'error': f'unknown channel: {channel}'}), 400
        session.stop_channel(channel)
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
        mode = payload.get('execution_mode', 1)

        session.bridge.log_info(f"{payload}")
        if 'motion' in payload:
            spd = max(0.1, min(1.0, float(payload.get('speed', 0.5))))
            session.exec_cmd(action='move', mode=mode, motion_name=str(
                payload['motion']), speed=spd)
            return jsonify({})

        if 'speak_text' in payload:
            text = str(payload['speak_text'])
            if payload.get('parse'):
                try:
                    text = convertir_texte(text, payload.get('presets') or {})
                except ValueError as exc:
                    return jsonify({'error': str(exc)}), 400
            pitch = max(50, min(200, int(payload.get('pitch', 100))))
            rate = max(50, min(400, int(payload.get('rate', 100))))
            volume = max(0, min(100, int(payload.get('volume', 80))))
            tags = '\\rst\\'
            voice = str(payload.get('voice', ''))
            if voice:
                tags += _voice_tags(voice)
            if pitch != 100:
                tags += '\\vct=%d\\ ' % pitch
            if rate != 100:
                tags += '\\rspd=%d\\ ' % rate
            if volume != 80:
                tags += '\\vol=%d\\ ' % volume
            session.exec_cmd(action='speak', mode=mode, text=tags + text,
                             language=session.language)
            return jsonify({})

        if 'emotion' in payload and 'command' not in payload and 'walk' not in payload:
            session.exec_cmd(action='display', mode=mode,
                             emotion=str(payload['emotion']))
            return jsonify({})

        if 'led_name' in payload:
            session.exec_cmd(action='display',
                             mode=mode, led_name=str(payload['led_name']),
                             color=str(payload.get('led_color', 'white')))
            return jsonify({})

        if payload.get('relax'):
            session.exec_cmd(action='relax', mode=1, motion_name='body')
            return jsonify({})

        if payload.get('stiffen'):
            session.exec_cmd(action='stiffen', mode=1)
            return jsonify({})

        if 'volume' in payload:
            try:
                level = max(0.0, min(100.0, float(payload['volume'])))
                session.exec_cmd(action='volume', value=level)
            except (ValueError, TypeError):
                pass
            return jsonify({})

        head = payload.get('head')
        if head is not None:
            x = max(-1.0, min(1.0, float(head.get('x', 0))))
            y = max(-1.0, min(1.0, float(head.get('y', 0))))
            yaw = -x * HEAD_YAW_MAX
            pitch = y * (HEAD_PITCH_UP_MAX if y > 0 else HEAD_PITCH_DOWN_MAX)
            # EXPERIMENTAL
            # if getattr(session, 'robot_type', '') == 'reachy':
            #     motion_name = f'head_yaw={yaw:.1f}, head_pitch={pitch:.1f}'
            # else:
            motion_name = f'HeadYaw:{math.radians(yaw):.4f},HeadPitch:{
                math.radians(pitch):.4f}'
            session.exec_cmd(
                action='move',
                motion_name=motion_name,
                mode=PREEMPT,
                speed=0.15,
            )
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

        session.on_button(button, str(payload.get('voice', '')))
        return jsonify({})

    # ── Per-robot transcription ───────────────────────────────────────────────

    @app.route('/r/<int:rid>/woz_texts', methods=['GET', 'POST'])
    def robot_woz_texts(rid):
        if not _session_ok(rid):
            return jsonify({'error': 'not logged in'}), 403
        if request.method == 'POST':
            payload = request.get_json(silent=True) or {}
            if 'presets' in payload:
                presets = payload.get('presets')
                if not isinstance(presets, dict):
                    return jsonify({'error': 'presets invalides'}), 400
                with _texts_lock:
                    data = _load_texts()
                    data['presets'] = presets
                    _store_texts(data)
                return jsonify({'ok': True})
            name = str(payload.get('name', '')).strip()
            text = str(payload.get('text', ''))
            if not name:
                return jsonify({'error': 'nom manquant'}), 400

            with _texts_lock:
                data = _load_texts()
                data['texts'][name] = text
                _store_texts(data)
            return jsonify({'ok': True})
        return jsonify(_load_texts())

    @app.route('/r/<int:rid>/woz_theatre_voices', methods=['GET'])
    def robot_woz_theatre_voices(rid):
        if not _session_ok(rid):
            return jsonify({'error': 'not logged in'}), 403
        return jsonify(_load_theatre_voices())

    @app.route('/r/<int:rid>/woz_behaviors', methods=['GET'])
    def robot_woz_behaviors(rid):
        if not _session_ok(rid):
            return jsonify({'error': 'not logged in'}), 403
        return jsonify({'behaviors': BEHAVIORS})

    @app.route('/r/<int:rid>/woz_transcribe', methods=['POST'])
    def robot_transcribe(rid):
        if not node._whisper:
            return jsonify({
                'error': 'reconnaissance vocale désactivée — relancez avec whisper:=true'
            }), 503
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
