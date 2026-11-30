import re

# ecrire prompt réutilisable pour valentina, pour que chat n'est qu'à insérer les balises d'intention (pas de perso), défini via Acapela par valentina au préalable

CHARACTERS = {
    "narrateur": r"\vct=100\ \rspd=90\ ",
    "enfant": r"\vct=150\ \rspd=115\ \vol=75\ ",
    "autruche": r"\vct=65\ \rspd=90\ \vol=90\ ",
    "pere": r"\vct=60\ \rspd=85\ \vol=100\ ",
    "mere": r"\vct=120\ \rspd=105\ \vol=95\ ",
    "paysan": r"\vct=70\ \rspd=80\ \vol=80\ ",
    "paysanne": r"\vct=110\ \rspd=90\ \vol=70\ ",
}

RESET = "\\rst\\ "
PONCTUATION = r'[.,;:!?..."\']+'
PATTERN = re.compile(rf"<(\w+)>(?:\s*({PONCTUATION}))?")

PHONETIQUE_TR = {
    "est": "ait",
}
PHONETIQUE_PATTERN = re.compile(
    r"\b(" + "|".join(map(re.escape, PHONETIQUE_TR)) + r")\b", re.IGNORECASE,)

LIAISONS = {
    ("fait", "est"): "tait",
    ("eux", "aussi"): "zaussi",
    ("disent", "elles"): "telles",
}
LIAISONS_PATTERN = [
    (re.compile(rf"(?<=\b{prec}\s)\b{suiv}\b", re.IGNORECASE), forme)
    for (prec, suiv), forme in LIAISONS.items()
]


def _preset_vers_balises(p):
    pitch = max(50, min(200, int(p.get("pitch", 100))))
    rate = max(50, min(400, int(p.get("rate", 100))))
    vol = max(0, min(100, int(p.get("volume", 80))))
    return "\\vct=%d\\ \\rspd=%d\\ \\vol=%d\\ " % (pitch, rate, vol)


def remplace(match):
    nom = match.group(1).lower()
    ponct = match.group(2) or ""
    if nom not in CHARACTERS:
        raise ValueError(f"Balise inconnue : <{match.group(1)}>")
    return ponct + RESET + CHARACTERS[nom]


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


def convertir_texte(txt, presets=None):
    voix = dict(CHARACTERS)
    for nom, p in (presets or {}).items():
        voix[nom.lower()] = _preset_vers_balises(p)

    def remplace(match):
        nom = match.group(1).lower()
        ponct = match.group(2) or ""
        if nom not in voix:
            raise ValueError("Balise inconnue : <%s>" % match.group(1))
        return ponct + RESET + voix[nom]

    return PATTERN.sub(remplace, phonetique(liaisons(txt)))
