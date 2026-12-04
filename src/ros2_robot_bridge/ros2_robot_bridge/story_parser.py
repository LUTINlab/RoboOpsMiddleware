import re

from ros2_robot_bridge.nao_tables import BEHAVIORS
from ros2_robot_bridge.voices import RESET, preset_to_tags

# ecrire prompt réutilisable pour valentina, pour que chat n'est qu'à insérer les balises d'intention (pas de perso), défini via Acapela par valentina au préalable


PONCTUATION = r'[.,;:!?..."\']+'
PATTERN = re.compile(rf"<(\w+)>(?:\s*({PONCTUATION}))?")

PHONETIQUE_TR = {
    "est": "ait",
    "phénix": "féniksse",
}
PHONETIQUE_PATTERN = re.compile(
    r"\b(" + "|".join(map(re.escape, PHONETIQUE_TR)) + r")\b", re.IGNORECASE,)

LIAISONS = {
    ("fait", "est"): "tait",
    ("eux", "aussi"): "zaussi",
    ("disent", "elles"): "telles",
    ("tint", "à"): "ta",
    # ("tenait", "en"): "ten",
    # ("vit", "aux"): "tau",
    # ("rapporte", "à"): "ta",
}
LIAISONS_PATTERN = [
    (re.compile(rf"(?<=\b{prec}\s)\b{suiv}\b", re.IGNORECASE), forme)
    for (prec, suiv), forme in LIAISONS.items()
]


GESTURE_BEGIN_PATTERN = re.compile(r"\^start\(([\w\s/-]*)\)")
GESTURE_STOP_PATTERN = re.compile(r"\^stop")


def phonetique(txt):
    def tr(m):
        mot = m.group(0)
        trad = PHONETIQUE_TR[mot.lower()]
        return trad.capitalize() if mot[0].isupper() else trad
    return PHONETIQUE_PATTERN.sub(tr, txt)


def liaisons(txt):
    for pattern, forme in LIAISONS_PATTERN:
        def tr(m, forme=forme):
            return forme.capitalize() if m.group(0)[0].isupper() else forme
        txt = pattern.sub(tr, txt)
    return txt


def gestes(txt):
    ouvertes = []

    def begin(m):
        nom = m.group(1).strip()
        if nom in BEHAVIORS:
            chemin = BEHAVIORS[nom]
        elif "/" in nom:
            chemin = nom
        else:
            raise ValueError("Geste inconnu : %s" % nom)
        ouvertes.append(chemin)
        return "^start(%s)" % chemin

    def stop(m):
        if ouvertes:
            return "^stop(%s)" % ouvertes.pop()
        return m.group(0)

    txt = GESTURE_BEGIN_PATTERN.sub(begin, txt)
    return GESTURE_STOP_PATTERN.sub(stop, txt)


def convertir_texte(txt, presets=None):
    voix = {nom.lower(): preset_to_tags(p)
            for nom, p in (presets or {}).items()}

    def remplace(match):
        nom = match.group(1).lower()
        ponct = match.group(2) or ""
        if nom not in voix:
            raise ValueError("Balise inconnue : <%s>" % match.group(1))
        return ponct + RESET + voix[nom]

    return PATTERN.sub(remplace, gestes(phonetique(liaisons(txt))))
