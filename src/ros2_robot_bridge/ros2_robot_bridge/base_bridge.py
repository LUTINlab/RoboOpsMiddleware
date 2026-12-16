#!/usr/bin/env python3
"""
    Classe abstraite, super classe de QTBridge et NaoBridge, pose les
    spécifications pour ces 2 sous classes, et toutes les potentielles futures

    Le bridge n'expose qu'une seule action ROS2 /<ns>/execute_commande, et
    répartit les commandes sur 3 canaux indépendants : speech, motion, display.
    Chaque canal à sont propre arbitrage de mode d'exécution :
        PARALLEL : s'exécute en parallèle, rejetée si le canal est réservé en
                   exclusif
        PREEMPT  : annule et interrompt tout ce qui tourne sur le canal, rejeté
                   tout de même si un goal EXCLUSIVE est en cours sur le canal
        EXCLUSIVE: s'approprie le canal, rejette tout goal concurrent, et
                   préempte les goals déjà en cours

    Chaque goal reçoit un cancel_event (Threading.Event), transmis au thread
    d'exécution via threading.local -> self._get_cancel_event().

    Arrêt d'urgence : emergency_stop() (ou le service std_srvs/Trigger
    /<ns>/emergency_stop) annule tous les goals de tous les canaux et
    interrompt physiquement le robot, sans dépendre d'un client.
"""

import threading

from rclpy.node import Node
from rclpy.qos import QoSProfile, DurabilityPolicy, ReliabilityPolicy
from rclpy.action import ActionServer, GoalResponse, CancelResponse
from rclpy.callback_groups import ReentrantCallbackGroup

from std_srvs.srv import Trigger

from ros2_robot_bridge.msg import RobotConfig
from ros2_robot_bridge.voices import voice_tags
from ros2_robot_bridge.action import ExecuteCommand

from abc import ABC, abstractmethod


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


class RobotBridge(Node, ABC):
    """
        Classe de base pour les adaptateurs.

        Chaque adaptateur doit implémenter connect(), disconnect(), do_speak(),
        do_move(), do_display. Il peut également override do_stiffness(),
        do_volume(),_on_activate(), _on_deactivate() et interrupt(channel)

        Chaque canal traque indépendamment ses goals, et a son propre arbitrage
        de l'exécution de ses goals.
    """

    SUPPORTED_TYPES: tuple[str, ...] = ()

    def __init__(self, node_name: str, namespace: str = "",
                 rob_version: str = ""):
        super().__init__(node_name, namespace=namespace)

        self._active = True
        self._robot_type = self.SUPPORTED_TYPES[0] if self.SUPPORTED_TYPES else ""
        self._robot_version = rob_version

        self._state_lock = threading.RLock()
        # Event d'annulation du goal en cours, par thread d'exécution :
        # les callbacks tournent dans les threads de l'executor, le do_* du
        # bridge récupère celui de son propre goal via _get_cancel_event()
        self._goal_context = threading.local()

        # État par canal, indépendants. Sous-clés :
        #  "goals"            : goal_uuid (bytes) → record
        #    record["cancel_event"] : Event pour annuler ce goal précis
        #    record["mode"] / ["action"] : arbitrage et logs
        #    record["preempted"]     : marqué à la préemption (traité dans
        #                              _execute)
        #    record["stopped"]       : marqué par emergency_stop() (message du
        #                              résultat)
        #    record["victims"]       : records préemptés avant ce goal, qu'il
        #                              attend avant de s'exécuter
        #    record["done"]          : Event posé au nettoyage — un goal qui
        #                              préempte attend que ses victimes soient
        #                              sorties
        #  Le record est créé dans _on_accepted, dès l'acceptation : un goal
        #  accepté mais pas encore en exécution est donc déjà annulable.
        #  "exclusive_goal"   : uuid du goal EXCLUSIVE en cours, sinon None
        #  "exclusive_pending": un EXCLUSIVE est accepté mais pas encore
        #                       entré dans _execute (fenêtre non préemptable)
        # L'ActionServer est créé après _channels ; l'UUID sert à associer
        # les annulations.
        self._channels = {
            channel: {
                "lock": threading.RLock(),
                "goals": {},
                "exclusive_goal": None,
                "exclusive_pending": False,
            }
            for channel in CHANNEL_ACTIONS
        }

        self._cb_group = ReentrantCallbackGroup()

        self._action_server = ActionServer(
            self,
            ExecuteCommand,
            "execute_command",
            execute_callback=self._execute,
            goal_callback=self._on_goal,
            handle_accepted_callback=self._on_accepted,
            cancel_callback=self._on_cancel,
            callback_group=self._cb_group,
        )

        # Arrêt d'urgence appelable depuis n'importe quel client ROS :
        #   ros2 service call /<ns>/emergency_stop std_srvs/srv/Trigger
        self._stop_service = self.create_service(
            Trigger, "emergency_stop", self._on_stop_service,
            callback_group=self._cb_group,
        )

        # QoS latched : un bridge crée après l'émetteur de robot_config reçoit
        # immédiatement le dernier état
        latched_qos = QoSProfile(
            depth=1,
            durability=DurabilityPolicy.TRANSIENT_LOCAL,
            reliability=ReliabilityPolicy.RELIABLE,
        )

        self.create_subscription(
            RobotConfig, "robot_config", self._on_config, latched_qos
        )

        self.get_logger().debug(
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
            self.get_logger().debug(
                f"[{self.get_name()}] Activated for "
                f"{msg.robot_type.upper()} {msg.robot_version}"
            )
            self._on_activate(msg)
            threading.Thread(target=self.connect, daemon=True).start()

        elif not self._active and was_active:
            self.get_logger().debug(f"[{self.get_name()}] Deactivated.")

            # Cancel every running Goal before disconnecting.
            self.cancel_all_goals()

            self._on_deactivate()
            threading.Thread(target=self.disconnect, daemon=True).start()

    def destroy_node(self):
        self.cancel_all_goals()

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
        """
            Canal qui gère une action ('speek' -> speech ...), None si inconnue
        """
        return ACTION_CHANNELS.get(action.lower().strip())

    @staticmethod
    def _cancel_records(state, stopped: bool = False) -> bool:
        """
            Pose cancel_event et preempted sur tous les goals du canal. À
            appeler sous state["lock"]. True s'il y avait au moins un goal.
        """
        for record in state["goals"].values():
            record["preempted"] = True
            if stopped:
                record["stopped"] = True
            record["cancel_event"].set()
        return bool(state["goals"])

    def _interrupt_safe(self, channel: str):
        """interrupt(channel) HORS lock (I/O robot), sans jamais lever."""
        try:
            self.interrupt(channel)
        except Exception as exc:
            self.get_logger().warning(
                f"[ACTION:{channel}] Interrupt failed: {exc}"
            )

    def cancel_all_goals(self, stopped: bool = False):
        """
            Annule tous les goals de tous les canaux, puis interrompt
            physiquement CHAQUE canal, même sans goal suivi : un mouvement
            peut avoir été lancé hors action (topic legacy, autre client).

            Deux passes : d'abord les drapeaux de tous les canaux (rapide, sous
            lock), ensuite l'I/O robot, pour qu'un interrupt lent ne retarde
            pas l'annulation des autres canaux.
        """
        for channel in self._channels:
            self.cancel_channel(channel)
        self.get_logger().warning("[ACTION] All goals canceled")

    def cancel_channel(self, channel: str, stopped: bool = True):
        """
            Annule les goals d'UN canal (speech / motion / display) et
            l'interrompt physiquement. Lève ValueError si le canal est
            inconnu.
        """
        state = self._channels.get(channel)
        if state is None:
            raise ValueError(f"Unknown channel: {channel!r}")

        with state["lock"]:
            self._cancel_records(state, stopped=stopped)
            state["exclusive_goal"] = None

        self._interrupt_safe(channel)
        self.get_logger().info(f"[ACTION:{channel}] Channel stopped")
        threading.Thread(
            target=lambda c=channel: self._after_channel_stop(c),
            daemon=True
        ).start()

    def emergency_stop(self):
        """
            Arrêt d'urgence : cancel_all_goals(stopped=True) puis hook
            _after_emergency_stop. Thread-safe, ne lève jamais.

            Les goals victimes terminent en "cancelled by emergency stop" ; les
            goals suivants attendent leur sortie (victims) avant de démarrer.
            Un goal accepté mais pas encore enregistré (fenêtre entre
            _on_goal et _on_accepted, quelques µs) n'est pas couvert.
        """
        self.cancel_all_goals(stopped=True)
        for channel in self._channels:
            threading.Thread(
                target=lambda c=channel: self._after_channel_stop(c),
                daemon=True
            ).start()
        self.get_logger().warning("[ACTION] EMERGENCY STOP")

    def _on_stop_service(self, request, response):
        self.emergency_stop()
        response.success = True
        response.message = "All goals cancelled, robot interrupted."
        return response

    def _after_channel_stop(self, channel: str):
        """
            Hook après un arrêt d'urgence (thread dédié), à surcharger : par
            exemple remettre le robot dans une posture stable.
        """
        pass

    def _on_goal(self, goal_request):
        """
            Phase 1 de l'action : accepter/rejeter le goal (rapide, pas d'I/O
                                  robot).

            Arbitrage par canal sous le lock de l'état :
            - PARALLEL  : rejeté si un EXCLUSIVE est actif ou en attente de
                          lancement
            - PREEMPT   : rejeté si un EXCLUSIVE est "pending" (accepté,
                          pas encore en exécution → impossible à annuler
                          proprement) ; sinon marque tous les goals du canal
                          comme préemptés ;
            - EXCLUSIVE : rejeté si un EXCLUSIVE coexiste (actif ou pending) ;
                          sinon préempte tout le canal et réserve (pending).

            La préemption est en DEUX temps : pose des cancel_events sous le
            lock, puis interrupt(channel) HORS lock (I/O robot) — les callbacks
            des goals victimes feront le reste.
            La ligne INFO finale est LA trace d'audit : 1 ligne par goal 
            accepté.
        """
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
        if not getattr(self, "connected", True):
            self.get_logger().warning(f"[ACTION] Rejected {
                action}, robot not connected")

        mode = int(goal_request.execution_mode)
        if mode not in (PARALLEL, PREEMPT, EXCLUSIVE):
            self.get_logger().warning(
                f"[ACTION] Rejected {action}: invalid execution mode {mode}"
            )
            return GoalResponse.REJECT

        state = self._channels[channel]
        should_interrupt = False

        with state["lock"]:
            self.get_logger().debug(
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
                    self.get_logger().warning(
                        f"[ACTION:{channel}] PARALLEL rejected: "
                        "channel is exclusively reserved"
                    )
                    return GoalResponse.REJECT

            elif mode == PREEMPT:
                # Un goal EXCLUSIVE, accepté mais qui n'a pas encore appelé son
                # callback, ne peut pas être préempté
                if exclusive_pending:
                    self.get_logger().warning(
                        f"[ACTION:{channel}] PREEMPT rejected: "
                        "an exclusive Goal is starting"
                    )
                    return GoalResponse.REJECT

                should_interrupt = self._cancel_records(state)

                # PREEMPT replaces any currently active exclusive Goal.
                state["exclusive_goal"] = None

            elif mode == EXCLUSIVE:
                if exclusive_active or exclusive_pending:
                    self.get_logger().warning(
                        f"[ACTION:{channel}] EXCLUSIVE rejected: "
                        "another exclusive Goal is active or starting"
                    )
                    return GoalResponse.REJECT

                should_interrupt = self._cancel_records(state)

                state["exclusive_pending"] = True
                state["exclusive_goal"] = None

        if should_interrupt:
            self._interrupt_safe(channel)

        self.get_logger().info(
            f"[ACTION:{channel}] Goal: {action} mode={mode} "
            f"text={goal_request.text!r} motion={goal_request.motion_name!r} "
            f"emotion={goal_request.emotion!r} led={goal_request.led_name!r} "
            f"value={goal_request.value} duration_ms={
                goal_request.duration_ms}"
        )
        return GoalResponse.ACCEPT

    def _on_accepted(self, goal_handle):
        """
            Goal accepté : enregistre son record tout de suite (pas dans
            _execute, qui ne démarre qu'au prochain tour de l'executor), puis
            lance l'exécution. _on_cancel et emergency_stop voient ainsi aussi
            les goals acceptés mais pas encore démarrés.

            Pour un EXCLUSIVE, consomme la réservation posée par _on_goal : il
            devient "actif" et peut être préempté normalement.
        """
        request = goal_handle.request
        channel = self.channel_for_action(request.action)

        if channel is not None:
            mode = int(request.execution_mode)
            goal_id = bytes(goal_handle.goal_id.uuid)
            state = self._channels[channel]

            with state["lock"]:
                victims = [
                    r for r in state["goals"].values() if r["preempted"]
                ]
                state["goals"][goal_id] = {
                    "cancel_event": threading.Event(),
                    "mode": mode,
                    "action": request.action.lower().strip(),
                    "preempted": False,
                    "stopped": False,
                    "victims": victims,
                    "done": threading.Event(),
                }

                if mode == EXCLUSIVE:
                    state["exclusive_pending"] = False
                    state["exclusive_goal"] = goal_id

        goal_handle.execute()

    def _on_cancel(self, goal_handle):
        """
            Phase annulation externe, pose le cancel_event du goal visé, et
            interrupt(channel) pour couper le robot immédiatement. REJECT si le 
            goal est inconnu du canal
        """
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

        self.get_logger().debug(
            f"[ACTION:{channel}] Cancellation requested for {action}"
        )

        self._interrupt_safe(channel)

        return CancelResponse.ACCEPT

    def _execute(self, goal_handle):
        """
            Phase 2 : exécution du goal accepté (dans un thread de l'executor)

            1. Récupère le record créé par _on_accepted (il peut déjà avoir
               été annulé ou préempté depuis : cancel_event posé).
            2. Fait sortir les goals préemptés : abandon des "victimes" (goals
               préemptés avant le goal courant) après 3s d'attente
            3. Transmet le cancel_event via threading.local au dispatch
            4. Classemnt du résultat : canceled, preempted, succès ou exception
            5. Nettoyage dans le finally
        """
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

        with state["lock"]:
            record = state["goals"].get(goal_id)

        if record is None:
            result.success = False
            result.message = "Goal was not registered."
            goal_handle.abort()
            return result

        cancel_event = record["cancel_event"]
        casualties = record["victims"]

        # threading.local est partagé par tous les goals du thread : on
        # sauvegarde/restaure l'Event précédent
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

            self.get_logger().debug(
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
                result.message = (
                    "Command cancelled by emergency stop."
                    if record["stopped"]
                    else "Command preempted by another Goal."
                )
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

                self.get_logger().debug(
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

    def dispatch(self, req):
        """
            Action -> do_* de la sous-classe.
            Lève ValueError si action inconnue.
        """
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

    @abstractmethod
    def connect(self): ...

    @abstractmethod
    def disconnect(self): ...

    def interrupt(self, channel: str):
        """Physically interrupt the specified resource channel."""
        pass

    def _after_cmd(self, msg):
        """
            Hook après chaque commande, utile pour Pepper qui réactive
            AutonomousLife après chaque commande
        """
        pass

    def text_with_voices(self, msg) -> str:
        voice = getattr(msg, 'voice', '')
        if not voice:
            return msg.text
        tags = voice_tags(voice)
        if not tags:
            self.log_warning(f"Voix inconnue : {voice}")
        return tags + msg.text

    @abstractmethod
    def do_speak(self, msg: ExecuteCommand.Goal):
        raise NotImplementedError

    @abstractmethod
    def do_move(self, msg: ExecuteCommand.Goal):
        raise NotImplementedError

    @abstractmethod
    def do_display(self, msg: ExecuteCommand.Goal):
        raise NotImplementedError

    def do_stiffness(self, msg: ExecuteCommand.Goal, stiff: bool):
        """
            Relax/stiffen : implémentation par défaut log not supported en
            warning
        """
        label = "stiffen" if stiff else "relax"
        self.get_logger().warning(
            f"[{self.get_name()}] '{label}' not supported — skipped."
        )

    def do_volume(self, msg: ExecuteCommand.Goal):
        """
            Volume entre 0.0 et 1.0, implémentation par défaut, log not
            supported en warning
        """
        self.get_logger().warning(
            f"[{self.get_name()}] 'volume' not supported — skipped."
        )

    def log_warning(self, msg: str):
        self.get_logger().warning(msg)

    def log_error(self, msg: str):
        self.get_logger().error(msg)

    def log_info(self, msg: str):
        self.get_logger().info(msg)
