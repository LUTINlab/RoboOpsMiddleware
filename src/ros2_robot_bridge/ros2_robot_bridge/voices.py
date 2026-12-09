import json
import os

TEXTS_PATH = os.path.join(os.path.expanduser('~'), '.woz_texts.json')
THEATRE_PATH = os.path.join(os.path.expanduser('~'), '.woz_theatre_voices.json')

RESET = "\\rst\\"


def load_texts():
    try:
        with open(TEXTS_PATH, 'r', encoding='utf-8') as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {'texts': {}, 'presets': {}}

    if isinstance(data, dict) and 'texts' in data:
        return {'texts': data.get('texts') or {},
                'presets': data.get('presets') or {}}
    if not isinstance(data, dict):
        return {'texts': {}, 'presets': {}}


def load_theatre_voices():
    """Contenu de ~/.woz_theatre_voices.json, {table: {voix: {pitch, rate, volume}}}.

    Chaque clé de premier niveau est le nom d'une table de voix, par convention
    le texte du bouton de groupe du théâtre qui l'utilise.
    """
    try:
        with open(THEATRE_PATH, 'r', encoding='utf-8') as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {table: voices for table, voices in data.items()
            if isinstance(voices, dict)}


def store_texts(data):
    tmp = TEXTS_PATH + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, TEXTS_PATH)


def preset_to_tags(preset):
    pitch = max(50, min(200, int(preset.get("pitch", 100))))
    rate = max(50, min(400, int(preset.get("rate", 100))))
    vol = max(0, min(100, int(preset.get("volume", 80))))
    return r"\vct=%d\ \rspd=%d\ \vol=%d\ " % (pitch, rate, vol)


def voice_tags(name):
    preset = load_texts()['presets'].get(name) if name else None
    if not isinstance(preset, dict):
        for voices in load_theatre_voices().values():
            if isinstance(voices.get(name), dict):
                preset = voices[name]
                break
    if not isinstance(preset, dict):
        return ''
    return RESET + preset_to_tags(preset)
