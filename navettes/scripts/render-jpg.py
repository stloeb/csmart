#!/usr/bin/env python3
"""
CSMART TV — horaires des navettes et du funiculaire en images JPG.

Lit navettes/horaires.json et produit, pour le diaporama MXTV (« Le Village »),
une série d'images 1920x1080, en français et en anglais :

  navettes/jpg/<langue>/<sens>-<du>_<au>-<page>.jpg   une page d'horaires
  navettes/jpg/<langue>/funiculaire.jpg               le funiculaire
  navettes/jpg/index.json                             la liste, par période

    python3 navettes/scripts/render-jpg.py

Chaque période et chaque sens ont leur propre série : on charge dans MXTV
celle de la période en cours, et l'on change de série au changement de
période (dates dans le nom du fichier et sur chaque image).

Les horaires sont ceux publiés sur lesarcs.com, sans correction ; chaque
image porte la source et la date du relevé.

Police : Inter (paquet fonts-inter), à défaut DejaVu Sans.
"""

import datetime as dt
import json
import math
import re
import shutil
import subprocess
import sys
import unicodedata
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, features

ICI = Path(__file__).resolve().parent
RACINE = ICI.parent
ENTREE = RACINE / "horaires.json"
SORTIE = RACINE / "jpg"

L, H = 1920, 1080
LIGNES_PAR_PAGE = 17

# Palette des écrans CSMART TV
FOND = (7, 14, 24)
BANDEAU = (12, 22, 38)
CARTE = (17, 30, 49)
CARTE2 = (22, 38, 61)
ACCENT = (74, 168, 232)
ACCENT_FOND = (20, 52, 82)
VERT = (60, 198, 107)
TXT = (232, 239, 247)
TXT2 = (147, 166, 190)
TXT3 = (97, 116, 140)
LIGNE = (30, 44, 64)

MOIS_FR = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet",
           "août", "septembre", "octobre", "novembre", "décembre"]
MOIS_EN = ["January", "February", "March", "April", "May", "June", "July",
           "August", "September", "October", "November", "December"]
JOURS_FR = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
JOURS_EN = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

TEXTES = {
    "fr": {
        "navettes": "NAVETTES GRATUITES",
        "funi": "FUNICULAIRE",
        "funi_sous": "Bourg-Saint-Maurice ↔ Arc 1600 · 7 minutes",
        "tous": "Tous les jours",
        "page": "Page {p} / {n}",
        "source": "Source : lesarcs.com · horaires publiés par la station, relevés le {d}",
        "vide": "· = arrêt non desservi",
        "funi_note": "En cas de retard de train, prévoir un taxi ou un VTC depuis la gare.",
        "suite": "Suite page suivante",
    },
    "en": {
        "navettes": "FREE SHUTTLES",
        "funi": "FUNICULAR",
        "funi_sous": "Bourg-Saint-Maurice ↔ Arc 1600 · 7 minutes",
        "tous": "Every day",
        "page": "Page {p} / {n}",
        "source": "Source: lesarcs.com · timetable published by the resort, retrieved {d}",
        "vide": "· = stop not served",
        "funi_note": "If your train is late, plan a taxi or ride-hailing car from the station.",
        "suite": "Continued on next page",
    },
}


# --------------------------------------------------------------------------
# Polices

def police(style):
    motifs = {"regular": "Inter:style=Regular", "semibold": "Inter:style=SemiBold",
              "bold": "Inter:style=Bold", "black": "Inter:style=ExtraBold"}
    try:
        chemin = subprocess.run(["fc-match", "-f", "%{file}", motifs[style]],
                                capture_output=True, text=True, check=True).stdout.strip()
        if chemin and "inter" in chemin.lower():
            return chemin
    except (OSError, subprocess.CalledProcessError):
        pass
    repli = {"regular": "DejaVuSans.ttf", "semibold": "DejaVuSans-Bold.ttf",
             "bold": "DejaVuSans-Bold.ttf", "black": "DejaVuSans-Bold.ttf"}[style]
    for base in ("/usr/share/fonts/truetype/dejavu/",):
        if Path(base + repli).exists():
            return base + repli
    sys.exit("Aucune police trouvée : installer fonts-inter ou fonts-dejavu.")


_cache = {}


def F(style, taille):
    cle = (style, taille)
    if cle not in _cache:
        _cache[cle] = ImageFont.truetype(police(style), taille)
    return _cache[cle]


CHIFFRES = {"features": ["tnum"]} if features.check("raqm") else {}


def texte(d, xy, s, f, couleur, ancre="la", chiffres=False):
    d.text(xy, s, font=f, fill=couleur, anchor=ancre, **(CHIFFRES if chiffres else {}))


def largeur(d, s, f):
    return d.textlength(s, font=f)


def couper(d, s, f, lmax):
    """Coupe un nom d'arrêt sur deux lignes au plus."""
    mots, lignes, cour = s.split(), [], ""
    for m in mots:
        essai = (cour + " " + m).strip()
        if largeur(d, essai, f) <= lmax or not cour:
            cour = essai
        else:
            lignes.append(cour)
            cour = m
    lignes.append(cour)
    if len(lignes) > 2:
        lignes = [lignes[0], " ".join(lignes[1:])]
    return lignes


# --------------------------------------------------------------------------
# Libellés

def norm(s):
    s = unicodedata.normalize("NFD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"\s+", " ", s.replace("’", " ").replace("'", " ")).strip()


def date_txt(iso, langue, annee=True):
    d = dt.date.fromisoformat(iso)
    if langue == "fr":
        s = f"{d.day} {MOIS_FR[d.month - 1]}"
    else:
        s = f"{d.day} {MOIS_EN[d.month - 1]}"
    return s + (f" {d.year}" if annee else "")


def periode_txt(p, langue):
    t = TEXTES[langue]
    if p["du"] == p["au"]:
        d = dt.date.fromisoformat(p["du"])
        jour = (JOURS_FR if langue == "fr" else JOURS_EN)[d.weekday()]
        s = f"{jour.capitalize()} {date_txt(p['du'], langue)}"
        return s
    meme_annee = p["du"][:4] == p["au"][:4]
    if langue == "fr":
        s = f"Du {date_txt(p['du'], 'fr', not meme_annee)} au {date_txt(p['au'], 'fr')}"
    else:
        s = f"{date_txt(p['du'], 'en', not meme_annee)} – {date_txt(p['au'], 'en')}"
    if "tous les jours" in norm(p.get("libelle", "")):
        s += f" · {t['tous']}"
    return s


def sens_txt(nom, langue):
    """« Arc 1600 > Arc 1950/2000 » → « Arc 1600 → Arc 1950 / Arc 2000 »."""
    a, _, b = nom.partition(">")
    fl = "→"
    return f"{a.strip()} {fl} {b.strip().replace('/', ' / Arc ').replace('Arc Arc', 'Arc')}"


JOURS_TRAD = dict(zip(JOURS_FR, JOURS_EN))


def arret_txt(a, langue):
    """Les noms d'arrêts restent tels quels ; seuls les mots génériques sont traduits."""
    if langue == "fr":
        return a
    n = norm(a)
    if "funiculaire" in n:
        return "Funicular departure" if "depart" in n else "Funicular arrival"
    return re.sub(r"(?i)gare routi[eè]re", "bus station", a)


def heure_en(h):
    m = re.fullmatch(r"(\d{1,2})h(\d{2})?", h)
    if not m:
        return h
    hh, mm = int(m.group(1)), m.group(2)
    suf = "am" if hh < 12 else "pm"
    h12 = hh if 1 <= hh <= 12 else (hh - 12 if hh > 12 else 12)
    return f"{h12}{':' + mm if mm and mm != '00' else ''}{suf}"


def plage_en(s):
    """Traduit les tournures de la page funiculaire ; à défaut, rend le français."""
    t = s.strip().rstrip("  ")
    m = re.fullmatch(r"Du (\w+) au (\w+) de (\S+) à (\S+)", t)
    if m and m.group(1) in JOURS_TRAD and m.group(2) in JOURS_TRAD:
        return f"{JOURS_TRAD[m.group(1)]} to {JOURS_TRAD[m.group(2)]}, {heure_en(m.group(3))} – {heure_en(m.group(4))}"
    m = re.fullmatch(r"Le (\w+) de (\S+) à (\S+)", t)
    if m and m.group(1) in JOURS_TRAD:
        return f"{JOURS_TRAD[m.group(1)]}s, {heure_en(m.group(2))} – {heure_en(m.group(3))}"
    m = re.fullmatch(r"De (\S+) à (\S+) toutes les heures", t)
    if m:
        return f"{heure_en(m.group(1))} – {heure_en(m.group(2))}, every hour"
    m = re.fullmatch(r"De (\S+) à (\S+)", t)
    if m:
        return f"{heure_en(m.group(1))} – {heure_en(m.group(2))}"
    return t


# --------------------------------------------------------------------------
# Dessin

def entete(d, titre, sous_titre, periode, page_txt):
    d.rectangle([0, 0, L, 150], fill=BANDEAU)
    d.rectangle([0, 150, L, 152], fill=LIGNE)
    d.rounded_rectangle([56, 37, 132, 113], radius=18, fill=ACCENT)
    texte(d, (94, 75), "LA", F("black", 30), (7, 34, 58), "mm")
    texte(d, (162, 40), titre, F("semibold", 22), ACCENT)
    texte(d, (162, 70), sous_titre, F("black", 46), TXT)
    texte(d, (L - 56, 46), periode, F("bold", 30), TXT, "ra")
    if page_txt:
        texte(d, (L - 56, 92), page_txt, F("regular", 22), TXT2, "ra")


def pied(d, langue, releve, note=""):
    texte(d, (56, H - 40), TEXTES[langue]["source"].format(d=releve), F("regular", 20), TXT3, "lm")
    if note:
        texte(d, (L - 56, H - 40), note, F("regular", 20), TXT3, "rm")


def page_horaires(sens, p, lignes, num, total, langue, releve):
    im = Image.new("RGB", (L, H), FOND)
    d = ImageDraw.Draw(im)
    t = TEXTES[langue]
    entete(d, t["navettes"], sens_txt(sens["nom"], langue), periode_txt(p, langue),
           t["page"].format(p=num, n=total) if total > 1 else "")

    arrets = p["arrets"]
    n = len(arrets)
    x0, x1 = 56, L - 56
    y0 = 186
    tete = 96
    # la hauteur de ligne remplit l'espace disponible (plus grand quand la page est courte)
    hl = min(58, int((H - 96 - y0 - tete - 12) / max(len(lignes), 1)))
    lc = (x1 - x0) / n

    # colonne de l'arrêt Arc 1950 mise en avant
    # colonne mise en avant : Arc 1950 sur sa ligne ; sur la ligne Arc 1800,
    # la gare routière d'Arc 1600, où l'on change de navette
    if sens.get("ligne", "1950") == "1950":
        i1950 = next((i for i, a in enumerate(arrets) if "1950" in norm(a)), -1)
    else:
        i1950 = next((i for i, a in enumerate(arrets) if "1600" in norm(a) and "gare" in norm(a)), -1)

    d.rounded_rectangle([x0, y0, x1, y0 + tete + hl * len(lignes) + 12], radius=18, fill=CARTE)
    if i1950 >= 0:
        cx = x0 + lc * i1950
        d.rounded_rectangle([cx + 4, y0 + 6, cx + lc - 4, y0 + tete + hl * len(lignes) + 6],
                            radius=14, fill=ACCENT_FOND)

    ft = F("semibold", 21)
    for i, a in enumerate(arrets):
        cx = x0 + lc * i + lc / 2
        # un nom trop long pour sa colonne passe en corps réduit plutôt que déborder
        fa = ft
        for taille in (21, 19, 17, 15):
            fa = F("semibold", taille)
            morceaux = couper(d, arret_txt(a, langue), fa, lc - 16)
            if max(largeur(d, m, fa) for m in morceaux) <= lc - 12:
                break
        yb = y0 + tete / 2 - (len(morceaux) - 1) * 13
        for k, m in enumerate(morceaux):
            texte(d, (cx, yb + k * 26), m, fa, ACCENT if i == i1950 else TXT2, "mm")
    d.line([x0 + 16, y0 + tete, x1 - 16, y0 + tete], fill=LIGNE, width=2)

    fh = F("bold", min(36, hl - 12))
    fv = F("regular", min(31, hl - 16))
    for r, row in enumerate(lignes):
        y = y0 + tete + hl * r + hl / 2 + 6
        if r % 2 == 1:
            d.rectangle([x0 + 8, y - hl / 2, x1 - 8, y + hl / 2], fill=CARTE2)
            if i1950 >= 0:
                cx = x0 + lc * i1950
                d.rectangle([cx + 4, y - hl / 2, cx + lc - 4, y + hl / 2], fill=(26, 62, 96))
        for i, v in enumerate(row):
            cx = x0 + lc * i + lc / 2
            if v:
                texte(d, (cx, y), v, fh if i == i1950 else fv, TXT if i == i1950 else TXT2, "mm", True)
            else:
                texte(d, (cx, y), "·", fv, TXT3, "mm")

    note = t["vide"] + ("   ·   " + t["suite"] if num < total else "")
    pied(d, langue, date_txt(releve, langue), note)
    return im


def page_funiculaire(funi, langue, releve):
    im = Image.new("RGB", (L, H), FOND)
    d = ImageDraw.Draw(im)
    t = TEXTES[langue]
    entete(d, t["funi"], t["funi_sous"], "", "")
    y = 210
    colonnes = len(funi)
    lc = (L - 112 - 32 * (colonnes - 1)) / max(colonnes, 1)
    for k, b in enumerate(funi):
        x = 56 + k * (lc + 32)
        hb = 120 + 92 * len(b["plages"])
        d.rounded_rectangle([x, y, x + lc, y + hb], radius=18, fill=CARTE)
        texte(d, (x + 40, y + 50), periode_txt(b, langue), F("bold", 34), ACCENT, "lm")
        for i, pl in enumerate(b["plages"]):
            s = pl if langue == "fr" else plage_en(pl)
            yy = y + 130 + 92 * i
            d.ellipse([x + 40, yy - 9, x + 58, yy + 9], fill=VERT)
            texte(d, (x + 80, yy), s.strip(), F("semibold", 40), TXT, "lm")
    texte(d, (56, H - 120), t["funi_note"], F("regular", 28), TXT2, "lm")
    pied(d, langue, date_txt(releve, langue))
    return im


# --------------------------------------------------------------------------

def decouper(lignes):
    n = max(1, math.ceil(len(lignes) / LIGNES_PAR_PAGE))
    taille = math.ceil(len(lignes) / n)
    return [lignes[i:i + taille] for i in range(0, len(lignes), taille)]


def main():
    data = json.loads(ENTREE.read_text(encoding="utf-8"))
    releve = (data.get("releve") or dt.date.today().isoformat())[:10]

    if SORTIE.exists():
        shutil.rmtree(SORTIE)
    index = {"releve": releve, "langues": {}}

    for langue in ("fr", "en"):
        dossier = SORTIE / langue
        dossier.mkdir(parents=True)
        series = []
        for sens in data["navettes"]:
            # « Arc 1600 > Arc 1950/2000 » → 1600-1950 ; « Arc 1800 > Arc 1600 » → 1800-1600
            de, _, vers = sens["nom"].partition(">")
            num = lambda x: (re.findall(r"\d{4}", x) or ["x"])[0]
            cle = f"{num(de)}-{num(vers)}"
            for p in sens["periodes"]:
                pages = decouper(p["departs"])
                fichiers = []
                for k, lignes in enumerate(pages, 1):
                    nom = f"{cle}-{p['du']}_{p['au']}-{k}.jpg"
                    page_horaires(sens, p, lignes, k, len(pages), langue, releve).save(
                        dossier / nom, "JPEG", quality=88, optimize=True)
                    fichiers.append(f"{langue}/{nom}")
                series.append({"ligne": sens.get("ligne", "1950"), "sens": cle, "nom": sens["nom"], "du": p["du"], "au": p["au"],
                               "libelle": p["libelle"], "fichiers": fichiers})
        page_funiculaire(data["funiculaire"], langue, releve).save(
            dossier / "funiculaire.jpg", "JPEG", quality=90, optimize=True)
        index["langues"][langue] = {"series": series, "funiculaire": f"{langue}/funiculaire.jpg"}

    (SORTIE / "index.json").write_text(json.dumps(index, ensure_ascii=False, indent=2) + "\n",
                                       encoding="utf-8")
    total = sum(len(s["fichiers"]) for s in index["langues"]["fr"]["series"]) + 1
    print(f"{total} images par langue écrites dans {SORTIE.relative_to(RACINE.parent)}/")


if __name__ == "__main__":
    main()
