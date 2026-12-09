#!/usr/bin/env python3
r"""
    Reachy 2 bridge adapter.
    Traduit les goals ExecuteCommand en appels ReachySDK (gRPC, port 50051).

    Le SDK Reachy 2 n'a pas de synthèse vocale : l'API audio ne permet que
    d'uploader et de jouer des fichiers. do_speak() synthétise donc la parole
    localement (pyttsx3 ou espeak-ng), envoie le WAV au robot puis le joue.
    Les tags Acapela (\rst\, \vct=, \rspd=, \vol=) produits par voices.py ne
    sont pas compris par Reachy : ils sont retirés du texte et leurs valeurs
    sont appliquées à la synthèse (vitesse, hauteur, volume).

    Mouvements : postures standard (goto_posture), base mobile (goto),
    articulations via motion_name de la forme "joint=value, joint=value".
    Affichage : Reachy n'a pas de LEDs d'émotion, les antennes servent de
    support d'expression.
"""

import math
import re
import subprocess
import tempfile
import threading
import time
import wave

import rclpy

from ros2_robot_bridge.action import ExecuteCommand
from ros2_robot_bridge.base_bridge import RobotBridge
from rclpy.executors import MultiThreadedExecutor

try:
    from reachy2_sdk import ReachySDK
    _HAS_REACHY2_SDK = True
except ImportError:
    _HAS_REACHY2_SDK = False

try:
    import pyttsx3
    _HAS_PYTTSX3 = True
except ImportError:
    _HAS_PYTTSX3 = False


_ESPEAK_VOICES = {
    "fr-FR": "fr-fr",
    "fr": "fr-fr",
    "en-US": "en-us",
    "en": "en-us",
}

_WALK_CMDS = {"forward", "backward", "left", "right", "turn_left", "turn_right"}

_TAG_RE = re.compile(r"\\(rst|vct|rspd|vol)(?:=(-?\d+))?\\", re.IGNORECASE)


class ReachyBridge(RobotBridge):
    """
        Bridge adaptateur Reachy 2 : ReachySDK (gRPC) → commandes du robot.

        Reachy 2 n'a ni LEDs ni TTS embarqué : speak passe par une synthèse
        locale uploadée sur le robot, display anime les antennes. Erreurs
        gérées :
            - SDK absent ou gRPC injoignable -> mode dry-run, les commandes
              sont loggées
            - Reconnexion automatique : keepalive 60s
    """

    SUPPORTED_TYPES = ("reachy",)

    def __init__(self, id: int, host: str, namespace: str = "",
                 port: int = 50051):
        node_name = "reachy_bridge_" + str(id)
        super().__init__(node_name, namespace=namespace)

        self.declare_parameter("reachy_host", host)
        self.declare_parameter("reachy_port", port)
        self.declare_parameter("sensors", False)

        self._host = self.get_parameter("reachy_host").value
        self._port = self.get_parameter("reachy_port").value

        self._reachy = None
        self._volume = 80
        self._connect_lock = threading.Lock()
        self._reconnect_lock = threading.Lock()
        self._keepalive_timer = None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    @property
    def connected(self):
        r = self._reachy
        try:
            return r is not None and r.is_connected()
        except Exception:
            return False

    def connect(self):
        """
            Ouvre la connexion gRPC (bloquant), no-op si déjà connecté.
        """
        with self._connect_lock:
            if self.connected:
                return
            self._connect_impl()

    def _connect_impl(self):
        host = self.get_parameter(
            "reachy_host").get_parameter_value().string_value
        if host:
            self._host = host
        self._port = self.get_parameter(
            "reachy_port").get_parameter_value().integer_value

        if not _HAS_REACHY2_SDK:
            self.get_logger().warning(
                "[ReachyBridge] reachy2-sdk not installed — dry-run mode.")
            return
        try:
            self.get_logger().info(
                f"[ReachyBridge] Connecting to Reachy 2 @ {self._host}:{self._port} ...")
            reachy = ReachySDK(host=self._host, sdk_port=self._port)
            if not reachy.is_connected():
                raise ConnectionError("gRPC handshake failed")
            self._reachy = reachy
            self.get_logger().info(
                "[ReachyBridge] connected — head, arms, mobile base & audio "
                "available.")
            if self._keepalive_timer is None:
                self._keepalive_timer = self.create_timer(60.0, self._keepalive)
        except Exception as exc:
            self.get_logger().warning(
                f"[ReachyBridge] connect failed: {exc} — commands in dry-run "
                "mode.")
            self._reachy = None

    def disconnect(self):
        timer, self._keepalive_timer = self._keepalive_timer, None
        if timer is not None:
            try:
                timer.cancel()
            except Exception:
                pass
        reachy, self._reachy = self._reachy, None
        if reachy is not None:
            try:
                reachy.disconnect()
            except Exception as exc:
                self.get_logger().debug(f"[ReachyBridge] disconnect: {exc}")

    def _keepalive(self):
        if self.connected or self._reconnect_lock.locked():
            return
        self.get_logger().warning("[ReachyBridge] connection lost — reconnecting.")
        threading.Thread(target=self._reconnect, daemon=True).start()

    def _reconnect(self):
        with self._reconnect_lock:
            if self.connected:
                return
            self.disconnect()
            for attempt in range(5):
                try:
                    self._connect_impl()
                    if self.connected:
                        return
                except Exception as exc:
                    self.get_logger().debug(
                        f"[ReachyBridge] reconnect attempt {attempt + 1}: {exc}")
                time.sleep(2.0)
            self.get_logger().error(
                "[ReachyBridge] reconnect failed after 5 attempts.")

    # ------------------------------------------------------------------
    # volume
    # ------------------------------------------------------------------

    def do_volume(self, msg: ExecuteCommand.Goal):
        """
            Reachy 2 n'expose pas de contrôle du volume via le SDK : la valeur
            est mémorisée et appliquée à la synthèse locale du speak.
            (msg.value = 0.0–1.0)
        """
        self._volume = max(0, min(100, int(msg.value * 100)))
        self.get_logger().info(f"[ReachyBridge] VOLUME → {self._volume}%")

    # ------------------------------------------------------------------
    # speak
    # ------------------------------------------------------------------

    def do_speak(self, msg: ExecuteCommand.Goal):
        """
            Synthèse locale (pyttsx3 ou espeak), upload du WAV puis lecture sur
            le robot. Bloque jusqu'à la fin de la lecture.
        """
        cancel = self._cancel()
        if not msg.text or cancel.is_set():
            return
        raw = self.text_with_voices(msg)
        text, pitch, rate, vol = _split_voice_tags(raw)
        vol = vol if vol is not None else self._volume
        lang = _ESPEAK_VOICES.get((msg.language or "fr-FR").lower(), "fr-fr")
        self.get_logger().info(f"[ReachyBridge] speak: {text}")

        wav_path, duration = self._synthesize(
            text, lang, pitch, rate, vol)
        if wav_path is None:
            self.get_logger().warning(
                "[ReachyBridge][DRY-RUN] speak (aucun moteur TTS local, ni "
                "pyttsx3 ni espeak)")
            return
        try:
            if not self.connected:
                self.get_logger().warning(
                    "[ReachyBridge][DRY-RUN] speak (Reachy not connected)")
                return
            name = wav_path.split("/")[-1]
            audio = self._reachy.audio
            audio.upload_audio_file(wav_path)
            audio.play_audio_file(name)
            self._wait_playback(cancel, duration)
        finally:
            self._cleanup_audio(wav_path)

    def _synthesize(self, text, lang, pitch, rate, vol):
        """
            Génère un WAV local, retourne (chemin, durée estimée en secondes).
            Retourne (None, 0.0) si aucun moteur TTS n'est disponible.
        """
        wav_path = tempfile.gettempdir() + f"/woz_tts_{int(time.time() * 1000)}.wav"
        speed = _espeak_speed(rate)
        vol_int = max(0, min(200, int(vol * 2)))
        try:
            if _HAS_PYTTSX3:
                engine = pyttsx3.init()
                engine.setProperty("rate", speed)
                engine.setProperty("volume", max(0.0, min(1.0, vol / 100.0)))
                engine.save_to_file(text, wav_path)
                engine.runAndWait()
                engine.stop()
            else:
                binary = _espeak_binary()
                if binary is None:
                    return None, 0.0
                cmd = [binary, "-v", lang, "-s", str(speed), "-w", wav_path]
                if pitch is not None:
                    cmd += ["-p", str(max(0, min(99, pitch)))]
                if vol is not None:
                    cmd += ["-a", str(vol_int)]
                cmd.append(text)
                subprocess.run(cmd, check=True, timeout=60)
            return wav_path, _wav_duration(wav_path)
        except Exception as exc:
            self.get_logger().error(f"[ReachyBridge] TTS synthesis failed: {exc}")
            return None, 0.0

    def _wait_playback(self, cancel, duration):
        elapsed = 0.0
        while elapsed < duration and not cancel.wait(0.1):
            elapsed += 0.1

    def _cleanup_audio(self, wav_path):
        audio = getattr(self._reachy, "audio", None) if self._reachy else None
        if audio is None:
            return
        name = wav_path.split("/")[-1]
        try:
            audio.stop_playing()
        except Exception:
            pass
        try:
            audio.remove_audio_file(name)
        except Exception as exc:
            self.get_logger().debug(f"[ReachyBridge] cleanup {name}: {exc}")

    # ------------------------------------------------------------------
    # move
    # ------------------------------------------------------------------

    def do_move(self, msg: ExecuteCommand.Goal):
        """
            Dispatch : posture standard → base mobile → articulations.
            motion_name accepte 'stand', 'elbow_90', les noms de marche
            (forward, backward, left, right, turn_left, turn_right), ou une
            liste d'articulations 'joint=value, joint=value'.
        """
        cancel = self._cancel()
        name = (msg.motion_name or "").strip().lower().replace(" ", "")
        if not name:
            self.get_logger().warning("[ReachyBridge] move: motion_name vide")
            return
        if not self.connected:
            self.get_logger().warning(
                f"[ReachyBridge][DRY-RUN] move '{msg.motion_name}' (Reachy not connected)")
            return

        posture = _POSTURES.get(name)
        if posture is not None:
            self._reachy.goto_posture(posture, duration=max(0.5, msg.duration_ms / 1000.0)
                                      if msg.duration_ms > 0 else 2.0)
            return

        if name in _WALK_CMDS:
            self._do_walk(name, msg.speed or 0.3,
                          max(0.5, msg.duration_ms / 1000.0)
                          if msg.duration_ms > 0 else 1.0, cancel)
            return

        joints = _parse_joint_targets(msg.motion_name)
        if joints:
            self._do_joints(joints)
            return

        raise ValueError(
            f"unknown motion_name '{msg.motion_name}'. Use a posture "
            f"({_POSTURES.keys()}), a walk command {_WALK_CMDS.keys()} or "
            "'joint=value, joint=value'.")

    def _do_walk(self, name, speed, duration_s, cancel):
        """
            Déplacement de la base mobile, en coordonnées relatives au robot.
        """
        base = getattr(self._reachy, "mobile_base", None)
        if base is None:
            self.get_logger().warning(
                "[ReachyBridge] mobile base not available — walk skipped.")
            return
        distance = speed * duration_s
        targets = {
            "forward": (distance, 0.0, 0.0),
            "backward": (-distance, 0.0, 0.0),
            "left": (0.0, distance, 0.0),
            "right": (0.0, -distance, 0.0),
            "turn_left": (0.0, 0.0, math.degrees(speed * duration_s)),
            "turn_right": (0.0, 0.0, -math.degrees(speed * duration_s)),
        }
        x, y, theta = targets[name]
        self.get_logger().info(
            f"[ReachyBridge] walk '{name}' → x={x:.2f} y={y:.2f} θ={theta:.1f}°")
        try:
            base.goto(x=x, y=y, theta=theta, timeout_sec=duration_s + 5.0)
        except Exception as exc:
            if cancel.is_set():
                return
            self._on_sdk_error("walk", exc)
            raise

    def _do_joints(self, joints):
        """
            Applique des consignes d'articulation 'part.joint=value' en degrés.
        """
        known = self._reachy.joints
        for full_name, value in joints.items():
            joint = known.get(full_name) if hasattr(known, "get") else getattr(
                known, full_name, None)
            if joint is None:
                raise ValueError(f"unknown joint '{full_name}'")
            joint.goal_position = value
        self._reachy.send_goal_positions()
        self.get_logger().info(f"[ReachyBridge] joints → {joints}")

    # ------------------------------------------------------------------
    # display
    # ------------------------------------------------------------------

    def do_display(self, msg: ExecuteCommand.Goal):
        """
            Reachy n'a pas de LEDs d'émotion : les antennes servent de support
            d'expression (balancement selon l'émotion demandée).
        """
        cancel = self._cancel()
        duration = max(0.5, msg.duration_ms / 1000.0) if msg.duration_ms > 0 else 3.0
        emotion = (msg.emotion or "neutral").lower().strip()
        if msg.led_name:
            self.get_logger().warning(
                f"[ReachyBridge][DRY-RUN] led '{msg.led_name}' not supported "
                "— Reachy 2 has no LEDs.")
            return
        if not self.connected:
            self.get_logger().warning(
                f"[ReachyBridge][DRY-RUN] display '{emotion}' (Reachy not connected)")
            return
        head = getattr(self._reachy, "head", None)
        antennas = []
        for attr in ("l_antenna", "r_antenna"):
            antenna = getattr(head, attr, None) if head is not None else None
            if antenna is not None:
                antennas.append(antenna)
        if not antennas:
            self.get_logger().warning(
                "[ReachyBridge][DRY-RUN] display '{emotion}' (no antenna available)")
            return
        self.get_logger().info(f"[ReachyBridge] display '{emotion}' (antennes)")
        amplitude, cycles = _ANTENNA_EMOTIONS.get(
            emotion, _ANTENNA_EMOTIONS["neutral"])
        rest = [a.present_position for a in antennas]
        try:
            for cycle in range(cycles):
                if cancel.is_set():
                    return
                for sign in (1.0, -1.0):
                    if cancel.is_set():
                        return
                    for i, antenna in enumerate(antennas):
                        offset = sign * amplitude * (1 if i % 2 == 0 else -1)
                        antenna.goal_position = rest[i] + offset
                    self._reachy.send_goal_positions()
                    if cancel.wait(duration / (cycles * 2)):
                        return
            for i, antenna in enumerate(antennas):
                antenna.goal_position = rest[i]
            self._reachy.send_goal_positions()
        except Exception as exc:
            if cancel.is_set():
                return
            self._on_sdk_error("display", exc)
            raise

    # ------------------------------------------------------------------
    # relax / stiffen
    # ------------------------------------------------------------------

    def do_stiffness(self, msg: ExecuteCommand.Goal, stiff: bool):
        """
            stiffen → turn_on (moteurs stiff), relax → turn_off_smoothly.
            motion_name sélectionne la partie ('body', 'head', 'larm', 'rarm').
        """
        part_key = (msg.motion_name or "body").strip().lower()
        label = "stiffen" if stiff else "relax"
        if not self.connected:
            self.get_logger().warning(
                f"[ReachyBridge][DRY-RUN] {label} '{part_key}' (Reachy not connected)")
            return
        try:
            if part_key in ("body", "all", "reachy"):
                if stiff:
                    self._reachy.turn_on()
                else:
                    self._reachy.turn_off_smoothly()
            else:
                part = _PARTS.get(part_key)
                part_obj = getattr(self._reachy, part, None) if part else None
                if part_obj is None:
                    raise ValueError(
                        f"unknown part '{part_key}'. Valid: body, "
                        f"{', '.join(_PARTS.keys())}")
                if stiff:
                    part_obj.turn_on()
                else:
                    part_obj.turn_off()
            self.get_logger().info(f"[ReachyBridge] {label} → {part_key}")
        except Exception as exc:
            self._on_sdk_error("stiffness", exc)
            raise

    # ------------------------------------------------------------------
    # interruption (par canal) + helpers
    # ------------------------------------------------------------------

    def interrupt(self, channel: str):
        """
            Arrête réellement le robot sur ce canal (best-effort, ne lève
            jamais d'exception).
        """
        self.get_logger().debug(f"[ReachyBridge] interrupt '{channel}'")
        if channel == "speech":
            self._safe("stop_playing", lambda: self._reachy.audio.stop_playing())
        elif channel == "motion":
            base = getattr(self._reachy, "mobile_base", None)
            if base is not None and hasattr(base, "cancel_goto"):
                self._safe("cancel_goto", base.cancel_goto)
            if hasattr(self._reachy, "cancel_all_goto"):
                self._safe("cancel_all_goto", self._reachy.cancel_all_goto)

    def _cancel(self):
        """
            Event d'annulation du goal en cours (posé par base_bridge, propre
            au thread).
        """
        return self._get_cancel_event() or threading.Event()

    def _safe(self, label, fn):
        if self._reachy is None:
            return
        try:
            fn()
        except Exception as exc:
            self.get_logger().debug(f"[ReachyBridge] {label} failed: {exc}")

    def _on_sdk_error(self, what, exc):
        self.get_logger().error(f"[ReachyBridge] {what} error: {exc}")
        if not self.connected:
            threading.Thread(target=self._reconnect, daemon=True).start()


_POSTURES = {"stand": "default", "default": "default", "elbow_90": "elbow_90"}

_PARTS = {"head": "head", "larm": "l_arm", "rarm": "r_arm",
          "left_arm": "l_arm", "right_arm": "r_arm", "arm": "r_arm",
          "arms": "r_arm"}

_ANTENNA_EMOTIONS = {
    "neutral": (5.0, 1),
    "happy": (25.0, 2),
    "joy": (25.0, 2),
    "surprised": (35.0, 2),
    "sad": (10.0, 1),
    "angry": (30.0, 3),
    "excited": (35.0, 3),
    "curious": (15.0, 2),
}


def _split_voice_tags(raw):
    """
        Retire les tags Acapela du texte et retourne (texte, pitch, rate, vol).
    """
    pitch = rate = vol = None
    for match in _TAG_RE.finditer(raw):
        name, value = match.group(1).lower(), match.group(2)
        if value is None:
            continue
        value = int(value)
        if name == "vct":
            pitch = value
        elif name == "rspd":
            rate = value
        elif name == "vol":
            vol = value
    return _TAG_RE.sub("", raw).strip(), pitch, rate, vol


def _espeak_binary():
    for binary in ("espeak-ng", "espeak"):
        try:
            subprocess.run([binary, "--version"], capture_output=True,
                           timeout=5)
            return binary
        except Exception:
            continue
    return None


def _espeak_speed(rate):
    if rate is None:
        return 175
    return max(80, min(350, int(rate * 1.75)))


def _wav_duration(wav_path):
    try:
        with wave.open(wav_path, "rb") as wav:
            return wav.getnframes() / float(wav.getframerate() or 1)
    except Exception:
        return 5.0


def _parse_joint_targets(spec):
    """
        'r_arm.elbow.pitch=90, l_arm.gripper=40' → dict {nom: valeur}.
    """
    joints = {}
    for chunk in spec.split(","):
        chunk = chunk.strip()
        if "=" not in chunk:
            continue
        name, _, value = chunk.partition("=")
        try:
            joints[name.strip()] = float(value)
        except ValueError:
            continue
    return joints


def main(args=None):
    rclpy.init(args=args)
    node = ReachyBridge(0, "192.168.1.200")
    threading.Thread(target=node.connect, daemon=True).start()
    # MultiThreaded obligatoire : les execute_callback sont bloquants
    executor = MultiThreadedExecutor(num_threads=8)
    executor.add_node(node)
    try:
        executor.spin()
    except KeyboardInterrupt:
        pass
    finally:
        node.destroy_node()
        executor.shutdown()
        rclpy.try_shutdown()


if __name__ == "__main__":
    main()
