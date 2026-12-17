#!/usr/bin/env python3
"""
CSMART TV — vidéos MP4 et images JPG pour les sous-menus MXTV.

Les sous-menus de « Gestion de contenus » n'acceptent pas de WebApp : seulement
Texte, Vidéo URL, Diaporama, Vidéo locale, Météo, Dossier. Ce script fabrique
donc, à partir des mêmes sources que les pages web :

  medias/plans-ski.mp4, medias/plans-pieton.mp4   visite animée des plans (Vidéo URL)
  medias/animations.mp4                           programme de la semaine, défilement lent (Vidéo URL)
  medias/jpg/plans-ski-<n>.jpg, plans-pieton-<n>.jpg   une image par étape (Diaporama)

    python3 medias/scripts/render.py plans        # lit plans/plans.json, télécharge les plans
    python3 medias/scripts/render.py animations   # lit animations/programme.json
    python3 medias/scripts/render.py plans --image ski=chemin.jpg   (mise au point hors ligne)

Les adresses restent fixes : un élément « Vidéo URL » de MXTV n'a jamais à
être modifié, le fichier derrière change. Le rendu est fait par OpenCV et
ffmpeg (H.264, yuv420p, faststart : lisible par les boîtiers Android TV).
"""

import argparse
import json
import math
import subprocess
import sys
import re
import urllib.parse
import urllib.request
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

RACINE = Path(__file__).resolve().parents[2]
SORTIE = RACINE / "medias"
L, H = 1920, 1080
BANDE = 138                 # hauteur du bandeau du bas
FPS = 25
TRANSITION = 2.6            # secondes d'un cadre à l'autre
ZOOM_FIN = 1.07             # léger zoom pendant la pause

FOND = (24, 14, 7)          # BGR
BANDEAU = (38, 22, 12)
ACCENT = (232, 168, 74)
VERT = (107, 198, 60)


def police(gras, taille):
    noms = ["Inter:style=ExtraBold" if gras else "Inter:style=SemiBold"]
    for n in noms:
        try:
            f = subprocess.run(["fc-match", "-f", "%{file}", n], capture_output=True, text=True).stdout
            if f and "nter" in f:
                return ImageFont.truetype(f, taille)
        except OSError:
            pass
    return ImageFont.truetype("DejaVuSans-Bold.ttf" if gras else "DejaVuSans.ttf", taille)


def bandeau(sur_titre, titre, n=None, total=None):
    """Bandeau du bas, dessiné une fois par étape (BGR, L x BANDE)."""
    im = Image.new("RGB", (L, BANDE), BANDEAU[::-1])
    d = ImageDraw.Draw(im)
    d.rectangle([0, 0, L, 2], fill=(40, 56, 78))
    d.rounded_rectangle([42, 31, 118, 107], radius=18, fill=ACCENT[::-1])
    d.text((80, 69), "LA", font=police(True, 30), fill=(7, 34, 58), anchor="mm")
    d.text((146, 44), sur_titre.upper(), font=police(False, 20), fill=ACCENT[::-1], anchor="lm")
    d.text((146, 88), titre, font=police(True, 52), fill=(232, 239, 247), anchor="lm")
    if total and total > 1:
        x = L - 50
        for i in reversed(range(total)):
            on = i == n
            w = 44 if on else 18
            d.rounded_rectangle([x - w, 60, x, 78], radius=9,
                                fill=ACCENT[::-1] if on else (70, 84, 104))
            x -= w + 14
    return cv2.cvtColor(np.array(im), cv2.COLOR_RGB2BGR)


def lisse(t):
    return t * t * (3 - 2 * t)


class Encodeur:
    def __init__(self, chemin):
        chemin.parent.mkdir(parents=True, exist_ok=True)
        self.p = subprocess.Popen(
            ["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "bgr24",
             "-s", f"{L}x{H}", "-r", str(FPS), "-i", "-",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "24",
             "-profile:v", "high", "-level", "4.1", "-pix_fmt", "yuv420p",
             "-movflags", "+faststart", str(chemin)],
            stdin=subprocess.PIPE)

    def image(self, frame):
        self.p.stdin.write(frame.tobytes())

    def fin(self):
        self.p.stdin.close()
        if self.p.wait() != 0:
            sys.exit("ffmpeg a échoué")


# --------------------------------------------------------------------------
# Plans

def camera(plan, cadre, zoom=1.0):
    """Échelle et centre (en pixels de l'image) qui font tenir le cadre au-dessus du bandeau."""
    x, y, w, h = cadre
    w, h = w * plan["largeur"], h * plan["hauteur"]
    s = min(L / w, (H - BANDE) / h) * zoom
    return s, (x * plan["largeur"] + w / 2), (y * plan["hauteur"] + h / 2)


def vue(img, s, cx, cy, plan):
    m = np.float32([[s, 0, L / 2 - cx * s], [0, s, (H - BANDE) / 2 - cy * s]])
    f = cv2.warpAffine(img, m, (L, H), flags=cv2.INTER_AREA if s < 1 else cv2.INTER_LINEAR,
                       borderMode=cv2.BORDER_CONSTANT, borderValue=FOND)
    ici = plan.get("ici")
    if ici:
        px = int(L / 2 + (ici["x"] * plan["largeur"] - cx) * s)
        py = int((H - BANDE) / 2 + (ici["y"] * plan["hauteur"] - cy) * s)
        if -200 < px < L + 200 and -50 < py < H:
            cv2.circle(f, (px, py), 30, (255, 255, 255), -1, cv2.LINE_AA)
            cv2.circle(f, (px, py), 22, VERT, -1, cv2.LINE_AA)
            lab = ici.get("libelle", "")
            if lab:
                (tw, th), _ = cv2.getTextSize(lab, cv2.FONT_HERSHEY_DUPLEX, 1.3, 2)
                cv2.rectangle(f, (px + 42, py - 30), (px + 66 + tw, py + 30), (255, 255, 255), -1)
                cv2.putText(f, lab, (px + 54, py + th // 2), cv2.FONT_HERSHEY_DUPLEX, 1.3,
                            (24, 42, 11), 2, cv2.LINE_AA)
    return f


def rendre_plan(plan, img, nom):
    etapes = plan["etapes"]
    bandes = [bandeau(plan["titre"], e["titre"], i, len(etapes)) for i, e in enumerate(etapes)]
    enc = Encodeur(SORTIE / f"plans-{nom}.mp4")
    jpg = SORTIE / "jpg"
    jpg.mkdir(parents=True, exist_ok=True)
    prec = camera(plan, etapes[-1]["cadre"])           # la vidéo boucle : on part du dernier cadre
    for i, e in enumerate(etapes):
        dep = camera(plan, e["cadre"], 1.0)
        fin = camera(plan, e["cadre"], ZOOM_FIN)
        nt = int(TRANSITION * FPS) if i else 0
        nh = int(max(2, e["duree"] - TRANSITION) * FPS)
        for k in range(nt):
            t = lisse((k + 1) / nt)
            # interpolation de l'échelle en log : un zoom paraît régulier
            s = math.exp(math.log(prec[0]) * (1 - t) + math.log(dep[0]) * t)
            cx = prec[1] * (1 - t) + dep[1] * t
            cy = prec[2] * (1 - t) + dep[2] * t
            f = vue(img, s, cx, cy, plan); f[H - BANDE:] = bandes[i]; enc.image(f)
        for k in range(nh):
            t = lisse(k / max(nh - 1, 1))
            s = dep[0] * (1 - t) + fin[0] * t
            f = vue(img, s, dep[1], dep[2], plan); f[H - BANDE:] = bandes[i]
            if k == 0:
                cv2.imwrite(str(jpg / f"plans-{nom}-{i + 1}.jpg"), f, [cv2.IMWRITE_JPEG_QUALITY, 90])
            enc.image(f)
        prec = fin
    enc.fin()
    print(f"plans-{nom}.mp4 et {len(etapes)} images")


def charger(url_ou_chemin):
    if url_ou_chemin.startswith("http"):
        req = urllib.request.Request(url_ou_chemin, headers={"User-Agent": "CSMART-TV/1.0"})
        data = urllib.request.urlopen(req, timeout=60).read()
        img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    else:
        img = cv2.imread(url_ou_chemin, cv2.IMREAD_COLOR)
    if img is None:
        sys.exit(f"Image illisible : {url_ou_chemin}")
    return img


def resoudre():
    """arc1950.com renomme ses fichiers d'une saison à l'autre (et parfois en cours
    de saison). On relit la page de chaque plan et l'on y prend l'image de contenu
    qui n'est pas une photo ; plans.json est mis à jour si l'adresse a changé, et
    la page web comme les vidéos suivent."""
    chemin = RACINE / "plans/plans.json"
    data = json.loads(chemin.read_text(encoding="utf-8"))
    change = False
    for plan in data["plans"]:
        page = plan.get("page")
        if not page:
            continue
        req = urllib.request.Request(page, headers={"User-Agent": "CSMART-TV/1.0"})
        html = urllib.request.urlopen(req, timeout=60).read().decode("utf-8", "replace")
        trouves = []
        for m in re.findall(r"/uploads/photos/contenus/hd/[^\"'\s?>]+\.(?:jpg|jpeg|png)", html):
            nom = m.rsplit("/", 1)[-1].lower()
            if "photo" in nom or "dsc_" in nom:        # photos d'ambiance, pas le plan
                continue
            if m not in trouves:
                trouves.append(m)
        if not trouves:
            sys.exit(f"Aucune image de plan trouvée sur {page}")
        url = urllib.parse.urljoin(page, trouves[0])
        if url != plan["image"]:
            print(f"{plan['id']} : {plan['image']} -> {url}")
            plan["image"] = url
            change = True
    if change:
        chemin.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("plans.json " + ("mis à jour" if change else "inchangé"))


def plans(locaux):
    data = json.loads((RACINE / "plans/plans.json").read_text(encoding="utf-8"))
    for plan in data["plans"]:
        src = locaux.get(plan["id"]) or plan["image"]
        if not src.startswith("http") and plan["id"] not in locaux:
            src = str(RACINE / "plans" / src)
        img = charger(src)
        h, w = img.shape[:2]
        plan["largeur"], plan["hauteur"] = w, h      # la taille réelle fait foi
        rendre_plan(plan, img, plan["id"])


# --------------------------------------------------------------------------
# Animations : l'affiche verticale défile lentement, en pleine largeur utile

def animations():
    prog = json.loads((RACINE / "animations/programme.json").read_text(encoding="utf-8"))
    if not prog.get("visuels"):
        sys.exit("Aucun visuel de programme.")
    affiches = [charger(str(RACINE / "animations" / v["fichier"])) for v in prog["visuels"]]
    enc = Encodeur(SORTIE / "animations.mp4")
    zone = H - BANDE
    titre = "Programme de la semaine"
    for n, img in enumerate(affiches):
        band = bandeau("Animations · Arc 1950", titre, n, len(affiches))
        h, w = img.shape[:2]
        # 1) l'affiche entière, 6 s
        s0 = zone / h
        petite = cv2.resize(img, (int(w * s0), zone), interpolation=cv2.INTER_AREA)
        fond = np.full((H, L, 3), FOND, np.uint8)
        x0 = (L - petite.shape[1]) // 2
        fond[:zone, x0:x0 + petite.shape[1]] = petite
        fond[zone:] = band
        for _ in range(6 * FPS):
            enc.image(fond)
        # 2) en largeur de lecture (1500 px), défilement de haut en bas
        lw = 1500
        s1 = lw / w
        grande = cv2.resize(img, (lw, int(h * s1)), interpolation=cv2.INTER_AREA)
        course = grande.shape[0] - zone
        duree = max(20, course / 45)                # ~45 px/s : lisible
        nb = int(duree * FPS)
        xg = (L - lw) // 2
        for k in range(nb + 3 * FPS):
            t = lisse(min(k / nb, 1.0))
            y = int(course * t)
            f = np.full((H, L, 3), FOND, np.uint8)
            f[:zone, xg:xg + lw] = grande[y:y + zone]
            f[zone:] = band
            enc.image(f)
    enc.fin()
    print("animations.mp4")


if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("quoi", choices=["resoudre", "plans", "animations"])
    a.add_argument("--image", action="append", default=[], help="id=chemin, pour les plans")
    o = a.parse_args()
    if o.quoi == "resoudre":
        resoudre()
    elif o.quoi == "plans":
        plans(dict(x.split("=", 1) for x in o.image))
    else:
        animations()
