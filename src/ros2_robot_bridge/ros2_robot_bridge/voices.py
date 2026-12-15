import json
import os

DATA_DIR = (os.environ.get("WOZ_DATA_DIR")
            or os.path.join(
                os.environ.get("XDG_DATA_HOME",
                               os.path.expanduser("~/.local/share")),
                "woz"))
DATA_PATH = os.path.join(DATA_DIR, "woz_data.json")

RESET = "\\rst\\"

EMPTY = {'texts': {}, 'presets': {}, 'theatre_voices': {}}


def load_data():
    """Contenu complet de woz_data.json, sections par défaut si absentes."""
    try:
        with open(DATA_PATH, 'r', encoding='utf-8') as f:
            data = json.load(f)
    except (OSError, ValueError):
        return dict(EMPTY)
    if not isinstance(data, dict):
        return dict(EMPTY)
    merged = dict(EMPTY)
    for key, value in data.items():
        merged[key] = value
    return merged


def store_data(data):
    """Écriture atomique du fichier fusionné (crée le dossier si besoin)."""
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = DATA_PATH + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, DATA_PATH)


def load_texts():
    """{'texts': {...}, 'presets': {...}} depuis la section du fichier fusionné."""
    data = load_data()
    return {'texts': data.get('texts') or {},
            'presets': data.get('presets') or {}}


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
    """Fusionne texts/presets dans le fichier fusionné, sans toucher aux autres sections."""
    if not isinstance(data, dict):
        return
    merged = load_data()
    if 'texts' in data:
        merged['texts'] = data.get('texts') or {}
    if 'presets' in data:
        merged['presets'] = data.get('presets') or {}
    store_data(merged)


def load_theatre_voices():
    """Voix du théâtre : {table: {nom: {pitch, rate, volume}}}.

    Chaque clé de premier niveau est le nom d'une table de voix, par
    convention le texte du bouton de groupe du théâtre qui l'utilise.
    """
    voices = load_data().get('theatre_voices')
    if not isinstance(voices, dict):
        return {}
    return {table: table_voices for table, table_voices in voices.items()
            if isinstance(table_voices, dict)}


def store_theatre_voices(voices):
    """Remplace la section theatre_voices du fichier fusionné."""
    merged = load_data()
    merged['theatre_voices'] = voices if isinstance(voices, dict) else {}
    store_data(merged)


def preset_to_tags(preset):
    pitch = max(50, min(200, int(preset.get("pitch", 100))))
    rate = max(50, min(400, int(preset.get("rate", 100))))
    vol = max(0, min(100, int(preset.get("volume", 80))))
    return r"\vct=%d\ \rspd=%d\ \vol=%d\ " % (pitch, rate, vol)


def voice_tags(name):
    preset = load_texts()['presets'].get(name) if name else None
    if not isinstance(preset, dict):
        for table_voices in load_theatre_voices().values():
            if isinstance(table_voices.get(name), dict):
                preset = table_voices[name]
                break
    if not isinstance(preset, dict):
        return ''
    return RESET + preset_to_tags(preset)
