#!/usr/bin/env python3
r"""
    Reachy Mini bridge adapter.
    Traduit les goals ExecuteCommand en appels ReachyMiniSDK via le daemon du
    robot (FastAPI + WebSocket, port 8000 par défaut, mDNS reachy-mini.local).

    Le SDK Reachy Mini n'a pas de synthèse vocale ni de contrôle du volume :
    l'audio passe par des échantillons float32 16 kHz. do_speak() synthétise
    donc la parole localement (pyttsx3 ou espeak-ng), convertit le WAV en
    échantillons 16 kHz et les joue via media.push_audio_sample(). Les tags
    Acapela (\rst\, \vct=, \rspd=, \vol=) produits par voices.py ne sont pas
    compris par Reachy Mini : ils sont retirés du texte et leurs valeurs sont
    appliquées à la synthèse (vitesse, hauteur, volume).

    Mouvements : tête (plateforme de Stewart), antennes et body_yaw via
    goto_target, postures wake_up / goto_sleep, raideur via enable_motors /
    disable_motors. Pas de bras ni de base mobile. Affichage : les antennes
    servent de support d'expression.
"""

import math
import os
import re
import subprocess
import tempfile
import threading
import time
import urllib.request
import wave

import rclpy

from ros2_robot_bridge.action import ExecuteCommand
from ros2_robot_bridge.base_bridge import RobotBridge
from ros2_robot_bridge.reachy_tables import (
    REACHY_GESTURES, REACHY_EMOTIONS, REACHY_POSTURES, REACHY_WALK_CMDS,
    QT_TO_REACHY_MOTION, NAO_TO_REACHY_MOTION,
    QT_TO_REACHY_BEHAVIOR, NAO_TO_REACHY_BEHAVIOR,
)
from rclpy.executors import MultiThreadedExecutor

try:
    from reachy_mini import ReachyMini
    _HAS_REACHY_MINI_SDK = True
except ImportError:
    _HAS_REACHY_MINI_SDK = False

try:
    import numpy as np
    _HAS_NUMPY = True
except ImportError:
    _HAS_NUMPY = False

try:
    import pyttsx3
    _HAS_PYTTSX3 = True
except ImportError:
    _HAS_PYTTSX3 = False


_ESPEAK_VOICES = {
    "fr-fr": "fr-fr",
    "fr": "fr-fr",
    "fr-be": "fr-be",
    "fr-ca": "fr-ca",
    "fr-ch": "fr-ch",
    "en-us": "en-us",
    "en-gb": "en-gb",
    "en": "en-us",
    "de-DE": "de",
    "de": "de",
    "es-ES": "es",
    "es": "es",
    "it-IT": "it",
    "it": "it",
}

_TARGET_SAMPLE_RATE = 16000

_TAG_RE = re.compile(r"\\(rst|vct|rspd|vol)(?:=(-?\d+))?\\", re.IGNORECASE)


class ReachyBridge(RobotBridge):
    """
        Bridge adaptateur Reachy Mini : ReachyMiniSDK → daemon du robot.

        Reachy Mini n'a ni bras, ni base mobile, ni LEDs, ni TTS embarqué :
        speak passe par une synthèse locale jouée sur le haut-parleur du robot,
        display anime les antennes. Erreurs gérées :
            - SDK absent ou daemon injoignable -> mode dry-run, les commandes
              sont loggées
            - Reconnexion automatique : keepalive 60s (ping HTTP du daemon)
    """

    SUPPORTED_TYPES = ("reachy",)

    def __init__(self, id: int, host: str, namespace: str = "",
                 port: int = 8000):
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
        if self._reachy is None:
            return False
        try:
            url = f"http://{self._host}:{self._port}/"
            with urllib.request.urlopen(url, timeout=3):
                return True
        except Exception:
            return False

    def connect(self):
        """
            Ouvre la connexion au daemon (bloquant), no-op si déjà connecté.
        """
        with self._connect_lock:
            if self._reachy is not None:
                return
            self._connect_impl()

    def _connect_impl(self):
        host = self.get_parameter(
            "reachy_host").get_parameter_value().string_value
        if host:
            self._host = host
        self._port = self.get_parameter(
            "reachy_port").get_parameter_value().integer_value

        if not _HAS_REACHY_MINI_SDK:
            self.get_logger().warning(
                "[ReachyBridge] reachy-mini SDK not installed — dry-run mode.")
            return
        try:
            self.get_logger().info(
                f"[ReachyBridge] Connecting to Reachy Mini daemon @ "
                f"{self._host}:{self._port} ...")
            self._reachy = ReachyMini(
                host=self._host,
                port=self._port,
                connection_mode="network",
            )
            self.get_logger().info(
                "[ReachyBridge] connected — head, antennas & audio available.")
            self._reachy.wake_up()
            self._reachy.enable_motors()
            if self._keepalive_timer is None:
                self._keepalive_timer = self.create_timer(
                    60.0, self._keepalive)
        except Exception as exc:
            self.get_logger().warning(
                f"[ReachyBridge] connect failed: {exc} — commands in dry-run "
                "mode.")
            self._reachy = None

    def disconnect(self):
        self._reachy.goto_sleep()
        self._reachy.disable_motors()
        timer, self._keepalive_timer = self._keepalive_timer, None
        if timer is not None:
            try:
                timer.cancel()
            except Exception:
                pass
        reachy, self._reachy = self._reachy, None
        if reachy is not None:
            try:
                reachy.__exit__(None, None, None)
            except Exception as exc:
                self.get_logger().debug(f"[ReachyBridge] disconnect: {exc}")

    def _keepalive(self):
        if self.connected or self._reconnect_lock.locked():
            return
        self.get_logger().warning(
            "[ReachyBridge] daemon unreachable — reconnecting.")
        threading.Thread(target=self._reconnect, daemon=True).start()

    def _reconnect(self):
        with self._reconnect_lock:
            if self._reachy is not None and self.connected:
                return
            self.disconnect()
            for attempt in range(5):
                try:
                    self._connect_impl()
                    if self._reachy is not None:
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
            Le SDK Reachy Mini n'expose pas de contrôle du volume : la valeur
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
            Synthèse locale (pyttsx3 ou espeak), puis lecture des échantillons
            float32 16 kHz sur le haut-parleur du robot. Bloque jusqu'à la fin
            de la lecture.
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
            self._play_samples(cancel, wav_path, duration)
        finally:
            self._safe_remove(wav_path)

    def _synthesize(self, text, lang, pitch, rate, vol):
        """
            Génère un WAV local, retourne (chemin, durée estimée en secondes).
            Pour une langue non anglaise, le binaire espeak(-ng) est utilisé en
            priorité : sa voix est imposée par l'option -v, donc l'accent est
            garanti correct (pyttsx3 sur Linux repose déjà sur espeak mais son
            choix de voix est peu fiable — d'où les accents anglais à tort).
            pyttsx3 est utilisé sinon, avec repli sur le binaire espeak.
            Retourne (None, 0.0) si aucun moteur n'est disponible.
        """
        wav_path = tempfile.gettempdir(
        ) + f"/woz_tts_{int(time.time() * 1000)}.wav"
        speed = _espeak_speed(rate)
        vol_int = max(0, min(200, int(vol * 2)))
        non_english = not lang.startswith("en")
        binary = _espeak_binary()
        if _HAS_PYTTSX3 and (not non_english or binary is None):
            try:
                engine = pyttsx3.init()
                engine.setProperty("rate", speed)
                engine.setProperty("volume", max(0.0, min(1.0, vol / 100.0)))
                voice_id = _pick_voice(engine, lang)
                if voice_id is not None:
                    engine.setProperty("voice", voice_id)
                    self.get_logger().info(
                        f"[ReachyBridge] speak via pyttsx3 (voice={voice_id})")
                else:
                    names = [str(getattr(v, "id", v)) for v in
                             (engine.getProperty("voices") or [])]
                    self.get_logger().warning(
                        f"[ReachyBridge] aucune voix pyttsx3 pour '{lang}' — "
                        "voix par défaut utilisée (accent probablement faux) ; "
                        f"voix disponibles : {names}")
                engine.save_to_file(text, wav_path)
                engine.runAndWait()
                engine.stop()
                if os.path.exists(wav_path) and os.path.getsize(wav_path) > 44:
                    return wav_path, _wav_duration(wav_path)
            except Exception as exc:
                self.get_logger().debug(
                    f"[ReachyBridge] pyttsx3 failed ({exc}) — fallback espeak")
        if binary is None:
            self.get_logger().warning(
                "[ReachyBridge] aucun moteur TTS : pip install pyttsx3 ne "
                "suffit pas, il faut aussi la bibliothèque système "
                "(sudo apt install espeak-ng)")
            return None, 0.0
        try:
            cmd = [binary, "-v", lang, "-s", str(speed), "-w", wav_path]
            if pitch is not None:
                cmd += ["-p", str(max(0, min(99, pitch)))]
            if vol is not None:
                cmd += ["-a", str(vol_int)]
            cmd.append(text)
            subprocess.run(cmd, check=True, timeout=60)
            return wav_path, _wav_duration(wav_path)
        except Exception as exc:
            self.get_logger().error(
                f"[ReachyBridge] TTS synthesis failed: {exc}")
            return None, 0.0

    def _play_samples(self, cancel, wav_path, duration):
        """
            Lecture sur le robot : WAV → float32 16 kHz → push_audio_sample.
            push_audio_sample est non bloquant, la durée est attendue ici.
        """
        if not _HAS_NUMPY or self._reachy is None:
            self.get_logger().warning(
                "[ReachyBridge][DRY-RUN] speak (Reachy Mini not connected)")
            return
        media = getattr(self._reachy, "media", None)
        if media is None or getattr(media, "audio", None) is None:
            self.get_logger().warning(
                "[ReachyBridge][DRY-RUN] speak (audio backend unavailable)")
            return
        try:
            samples = _wav_to_float32(wav_path)
            gain = max(0.0, min(1.5, self._volume / 100.0))
            if gain != 1.0:
                samples = samples * gain
            media.start_playing()
            media.push_audio_sample(samples)
            self.get_logger().info(
                f"[ReachyBridge] playing {len(samples)} samples "
                f"({duration:.2f}s) on Reachy Mini")
            elapsed = 0.0
            while elapsed < duration and not cancel.wait(0.1):
                elapsed += 0.1
        finally:
            self._safe("stop_playing", lambda: media.stop_playing())

    def _safe_remove(self, wav_path):
        try:
            os.remove(wav_path)
        except OSError:
            pass

    # ------------------------------------------------------------------
    # move
    # ------------------------------------------------------------------

    def do_move(self, msg: ExecuteCommand.Goal):
        """
            Dispatch : behavior → mapping QT/NAO → geste → marche → posture →
            consignes directes. Synchrone, suit le modèle de NaoBridge.
        """
        cancel = self._cancel()
        name = (msg.motion_name or "").strip()
        if not name:
            self.get_logger().warning("[ReachyBridge] move: motion_name vide")
            return
        speed = msg.speed if msg.speed > 0 else 0.5
        speed = min(1.0, max(0.1, speed))
        if self._reachy is None:
            self.get_logger().warning(
                f"[ReachyBridge][DRY-RUN] move '{name}' (Reachy Mini not connected)")
            return

        key = name.lower().replace(" ", "_")
        for table in (QT_TO_REACHY_BEHAVIOR, NAO_TO_REACHY_BEHAVIOR):
            if key in table:
                mapped = table[key]
                if mapped is None:
                    self.get_logger().debug(
                        f"[ReachyBridge] move: '{name}' has no Reachy "
                        "equivalent — skipped.")
                    return
                self.get_logger().debug(
                    f"[ReachyBridge] move: '{name}' → '{mapped}'")
                key = mapped
                break

        if key not in REACHY_GESTURES:
            for table in (NAO_TO_REACHY_MOTION, QT_TO_REACHY_MOTION):
                if key in table:
                    mapped = table[key]
                    if mapped is None:
                        self.get_logger().debug(
                            f"[ReachyBridge] move: '{name}' has no Reachy "
                            "equivalent — skipped.")
                        return
                    self.get_logger().debug(
                        f"[ReachyBridge] move: '{name}' → '{mapped}'")
                    key = mapped
                    break

        if key in REACHY_GESTURES:
            self._execute_gesture(key, speed, cancel)
            return

        if key in REACHY_WALK_CMDS:
            duration = max(0.5, msg.duration_ms / 1000.0) \
                if msg.duration_ms > 0 else 1.0
            self._do_walk(key, speed, duration, cancel)
            return

        if key in REACHY_POSTURES:
            posture = REACHY_POSTURES[key]
            self.get_logger().info(f"[ReachyBridge] posture → {posture}")
            try:
                if posture == "wake_up":
                    self._reachy.wake_up()
                else:
                    self._reachy.goto_sleep()
            except Exception as exc:
                if cancel.is_set():
                    return
                self._on_sdk_error("posture", exc)
                raise
            return

        targets = _parse_targets(name)
        if targets:
            duration = max(0.5, msg.duration_ms / 1000.0) \
                if msg.duration_ms > 0 else 2.0
            self._do_direct(name, duration, cancel, **targets)
            return

        raise ValueError(
            f"unknown motion_name '{msg.motion_name}'. Valid gestures: "
            f"{', '.join(sorted(REACHY_GESTURES.keys()))}, walks: "
            f"{', '.join(sorted(REACHY_WALK_CMDS.keys()))}, postures: "
            f"{', '.join(sorted(REACHY_POSTURES.keys()))} or "
            "'head_yaw=20, head_pitch=10, antennas=45,45'.")

    def _execute_gesture(self, name, speed, cancel):
        """
            Joue les pas du geste (tête, antennes, body_yaw), chaque
            goto_target bloquant jusqu'à la fin de son interpolation.
        """
        from reachy_mini.utils import create_head_pose
        steps = REACHY_GESTURES[name]
        self.get_logger().info(
            f"[ReachyBridge] gesture → {name} ({len(steps)} steps)")
        try:
            for yaw, pitch, roll, antennas, body_yaw, dur in steps:
                if cancel.is_set():
                    return
                head = None
                if any(v is not None for v in (yaw, pitch, roll)):
                    head = create_head_pose(
                        yaw=yaw or 0.0, pitch=pitch or 0.0,
                        roll=roll or 0.0, degrees=True, mm=True)
                antennas_rad = None
                if antennas is not None:
                    antennas_rad = [math.radians(antennas[0]),
                                    math.radians(antennas[1])]
                yaw_rad = math.radians(
                    body_yaw) if body_yaw is not None else None
                self._reachy.goto_target(
                    head=head, antennas=antennas_rad, body_yaw=yaw_rad,
                    duration=max(0.15, dur / speed))
        except Exception as exc:
            if cancel.is_set():
                return
            self._on_sdk_error("gesture", exc)
            raise

    def _do_walk(self, name, speed, duration_s, cancel):
        """
            Reachy Mini ne se déplace pas : les translations deviennent des
            penchements de tête, les rotations du body_yaw.
        """
        from reachy_mini.utils import create_head_pose
        x_mm, y_mm, yaw_deg_s = REACHY_WALK_CMDS[name]
        try:
            if yaw_deg_s:
                yaw_deg = yaw_deg_s * speed * duration_s
                self.get_logger().info(
                    f"[ReachyBridge] walk '{name}' → body_yaw {yaw_deg:.1f}°")
                self._reachy.goto_target(
                    body_yaw=math.radians(yaw_deg), duration=duration_s)
            else:
                self.get_logger().info(
                    f"[ReachyBridge] walk '{name}' → penchement "
                    f"x={x_mm}mm y={y_mm}mm")
                self._reachy.goto_target(
                    head=create_head_pose(
                        x=x_mm, y=y_mm, degrees=True, mm=True),
                    duration=duration_s)
        except Exception as exc:
            if cancel.is_set():
                return
            self._on_sdk_error("walk", exc)
            raise

    def _do_direct(self, name, duration, cancel, head_yaw=None,
                   head_pitch=None, head_roll=None, antennas=None,
                   body_yaw=None):
        """
            Consignes directes en degrés via goto_target
            ('head_yaw=20, head_pitch=10, antennas=45,45').
        """
        from reachy_mini.utils import create_head_pose
        head = None
        if any(v is not None for v in (head_yaw, head_pitch, head_roll)):
            head = create_head_pose(
                yaw=head_yaw or 0.0, pitch=head_pitch or 0.0,
                roll=head_roll or 0.0, degrees=True, mm=True)
        antennas_rad = None
        if antennas is not None:
            right, left = antennas
            antennas_rad = [math.radians(right), math.radians(left)]
        yaw_rad = math.radians(body_yaw) if body_yaw is not None else None
        self.get_logger().info(
            f"[ReachyBridge] goto head=({head_yaw}, {
                head_pitch}, {head_roll}) "
            f"antennas={antennas} body_yaw={body_yaw} in {duration:.1f}s")
        try:
            self._reachy.goto_target(
                head=head, antennas=antennas_rad, body_yaw=yaw_rad,
                duration=duration)
        except Exception as exc:
            if cancel.is_set():
                return
            self._on_sdk_error("move", exc)
            raise

    # ------------------------------------------------------------------
    # display
    # ------------------------------------------------------------------

    def do_display(self, msg: ExecuteCommand.Goal):
        """
            Reachy Mini n'a pas de LEDs : les antennes (et la tête) servent de
            support d'expression selon l'émotion demandée.
        """
        cancel = self._cancel()
        duration = max(0.5, msg.duration_ms /
                       1000.0) if msg.duration_ms > 0 else 3.0
        emotion = (msg.emotion or "neutral").lower().strip()
        if msg.led_name:
            self.get_logger().warning(
                f"[ReachyBridge][DRY-RUN] led '{msg.led_name}' not supported "
                "— Reachy Mini has no LEDs.")
            return
        if self._reachy is None:
            self.get_logger().warning(
                f"[ReachyBridge][DRY-RUN] display '{emotion}' (Reachy Mini not connected)")
            return
        amplitude, cycles = REACHY_EMOTIONS.get(
            emotion, REACHY_EMOTIONS["neutral"])
        self.get_logger().info(
            f"[ReachyBridge] display '{emotion}' (antennes)")
        try:
            for _ in range(cycles):
                if cancel.is_set():
                    return
                for sign in (1.0, -1.0):
                    if cancel.is_set():
                        return
                    self._reachy.goto_target(
                        antennas=[math.radians(sign * amplitude),
                                  math.radians(sign * amplitude)],
                        duration=duration / (cycles * 2))
            self._reachy.goto_target(
                antennas=[0.0, 0.0], duration=min(0.5, duration / 2))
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
            stiffen → enable_motors (torque on), relax → disable_motors.
            motion_name sélectionne la partie ('body', 'antennas', 'head').
        """
        part_key = (msg.motion_name or "body").strip().lower()
        label = "stiffen" if stiff else "relax"
        if self._reachy is None:
            self.get_logger().warning(
                f"[ReachyBridge][DRY-RUN] {label} '{part_key}' (Reachy Mini not connected)")
            return
        ids = _MOTOR_IDS.get(part_key)
        if ids is None and part_key not in ("body", "all", "reachy"):
            raise ValueError(
                f"unknown part '{part_key}'. Valid: body, "
                f"{', '.join(_MOTOR_IDS.keys())}")
        try:
            if stiff:
                self._reachy.enable_motors(ids)
            else:
                self._reachy.disable_motors(ids)
            self.get_logger().info(
                f"[ReachyBridge] {label} → {part_key or 'body'}")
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
            media = getattr(self._reachy, "media",
                            None) if self._reachy else None
            if media is not None:
                self._safe("stop_playing", lambda: media.stop_playing())
        elif channel == "motion":
            if self._reachy is not None:
                self._safe("antennas rest", lambda: self._reachy.set_target(
                    antennas=[0.0, 0.0]))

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


_MOTOR_IDS = {
    "antennas": ["right_antenna", "left_antenna"],
    "antenna": ["right_antenna", "left_antenna"],
    "head": ["stewart_1", "stewart_2", "stewart_3",
             "stewart_4", "stewart_5", "stewart_6"],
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


def _pick_voice(engine, lang):
    """
        Voix pyttsx3 correspondant à la langue demandée ('fr-FR' → voix
        française), sinon None (voix par défaut, souvent anglaise).
    """
    lang_code = (lang or "").lower().split("-")[0]
    if not lang_code:
        return None
    try:
        voices = engine.getProperty("voices")
    except Exception:
        return None
    for voice in voices or []:
        languages = getattr(voice, "languages", None) or []
        parts = [str(getattr(voice, "id", "")).lower(),
                 str(getattr(voice, "name", "")).lower()]
        for item in languages:
            if isinstance(item, (bytes, bytearray)):
                parts.append(item.decode("utf-8", "ignore").lower())
            else:
                parts.append(str(item).lower())
        if any(lang_code in part for part in parts):
            return getattr(voice, "id", None)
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


def _wav_to_float32(wav_path):
    """
        WAV PCM 16 bits → numpy float32 (samples, 1|2) rééchantillonné à
        16 kHz, format attendu par media.push_audio_sample().
    """
    import numpy as np
    with wave.open(wav_path, "rb") as wav:
        rate = wav.getframerate() or _TARGET_SAMPLE_RATE
        channels = max(1, wav.getnchannels())
        frames = wav.readframes(wav.getnframes())
    raw = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
    raw = raw.reshape(-1, channels)
    if rate != _TARGET_SAMPLE_RATE and len(raw) > 1:
        n_target = int(len(raw) * _TARGET_SAMPLE_RATE / rate)
        x = np.linspace(0.0, len(raw) - 1, num=len(raw))
        x_target = np.linspace(0.0, len(raw) - 1, num=n_target)
        raw = np.stack(
            [np.interp(x_target, x, raw[:, c]) for c in range(channels)],
            axis=1).astype(np.float32)
    if raw.shape[1] == 1:
        raw = raw[:, 0]
    return raw


def _parse_targets(spec):
    """
        'head_yaw=20, head_pitch=10, antennas=45,45' → kwargs pour _do_direct.
    """
    targets = {}
    for chunk in spec.split(","):
        chunk = chunk.strip()
        if "=" not in chunk:
            continue
        name, _, value = chunk.partition("=")
        name = name.strip().lower()
        values = [v.strip() for v in value.split() if v.strip()]
        try:
            nums = [float(v) for v in values]
        except ValueError:
            continue
        if not nums:
            continue
        if name in ("head_yaw", "head_pitch", "head_roll", "body_yaw"):
            targets[name] = nums[0]
        elif name in ("antennas", "antenna") and len(nums) >= 2:
            targets["antennas"] = (nums[0], nums[1])
    return targets


def main(args=None):
    rclpy.init(args=args)
    node = ReachyBridge(0, "reachy-mini.local")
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
