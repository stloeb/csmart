#!/usr/bin/env node
/**
 * CSMART Weather — récupération du bulletin du domaine (schéma 2)
 *
 * Produit bulletin.json, consommé par la page TV.
 * Aucun téléviseur n'interroge la source : un seul job la sollicite,
 * tous les écrans lisent le fichier publié.
 *
 *   node fetch-bulletin.mjs                 → télécharge et écrit bulletin.json
 *   node fetch-bulletin.mjs page.html       → lit un fichier local (mise au point)
 *
 * Deux gabarits de source sont reconnus.
 *
 * Gabarit de décembre 2026 (relevé le 16/12/2026) — météo et neige seules :
 *   li[id^=slide]                          un point de mesure
 *     .card-header div (dernier)           « GRAND COL - 3000 m »
 *     .left_weather .icon ×3               matin · après-midi · vent
 *       img.image[title]                   ciel (« Soleil »…)
 *       .littleText                        direction du vent
 *     .middle_weather .icon ×2             hauteur de neige + qualité
 *                                          dernière chute + date
 *     .right_weather .avalanche .bold      risque d'avalanche (sur 5)
 *     .libelle_avalanche                   libellé du risque
 *   Les remontées et les pistes ne figurent plus dans la page.
 *
 * Gabarit d'août 2026 — météo, puis secteurs :
 *   .middle_weather .icon ×3               neige 24 h · limite · dernière chute
 *   .card > .card-header .sector           un secteur
 *   .card-body > .prl_group                une remontée ou une piste
 *
 * Le domaine (remontées, pistes) est donc facultatif : son absence est
 * consignée dans `domaine.publie = false`, l'écran le dit, et le bulletin
 * n'est pas rejeté pour autant. Ce rejet systématique est ce qui avait
 * figé l'écran au 27 octobre.
 */

import { writeFileSync, readFileSync, existsSync } from "node:fs";
import * as cheerio from "cheerio";

const SOURCE =
  "https://bulletin.lumiplan.pro/bulletin.php?station=les-arcs&region=alpes&pays=France";
const SORTIE = "bulletin.json";
const DELAI_MS = 20000;
const SCHEMA = 2;

/* Station de référence pour le bandeau.
   Arc 1950 se situe entre Arc 1800 et Arc 2000. */
const REFERENCE = "ARC 2000";

const ETATS = { O: "O", F: "F", HP: "F", P: "P" };
const COULEURS = { V: "v", B: "b", R: "r", N: "n", J: "k" };
const REMONTEES = ["FUNI","TC","TPH","TSD","TSDB","TS","TK","TB","TLC","TR","TSF","TPHB"];
const inconnus = new Set();

const propre = (s) => (s || "").replace(/\s+/g, " ").trim();
/* « 230 », « N/D », « » → nombre ou null. Un zéro reste un zéro. */
const nombre = (s) => {
  const m = propre(s).match(/^-?\d+(?:[.,]\d+)?$/);
  return m ? Number(m[0].replace(",", ".")) : null;
};

/* ------------------------------------------------------------------ */

async function telecharger(url) {
  const ctrl = new AbortController();
  const t = setTimeout(() => ctrl.abort(), DELAI_MS);
  try {
    const r = await fetch(url, {
      signal: ctrl.signal,
      headers: { "User-Agent": "CSMART-Weather/1.0 (affichage en residence)" },
    });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    return await r.text();
  } finally {
    clearTimeout(t);
  }
}

function codeIcone(src) {
  const m = (src || "").match(/image\/[a-z_]+\/([^/]+)\.svg/i);
  return m ? m[1] : "";
}

function decoder(code) {
  const i = code.indexOf("-");
  if (i === -1) return { famille: code, couleur: "" };
  return { famille: code.slice(0, i), couleur: COULEURS[code.slice(i + 1).toUpperCase()] || "" };
}

/* ------------------------------------------------------------------ */
/* Points de mesure                                                   */

function lirePoint($, li) {
  const $li = $(li);
  const entete = propre($li.find(".card-header div").last().text());
  const mm = entete.match(/^(.*?)\s*-\s*(\d+)\s*m$/i);
  if (!mm) return null;

  const gauche = $li.find(".left_weather .icon");
  const milieu = $li.find(".middle_weather .icon");
  const g = (i, sel) => propre($(gauche[i]).find(sel).first().text());
  const m = (i, sel) => propre($(milieu[i]).find(sel).first().text());

  const p = {
    lieu: mm[1].trim(),
    alt: parseInt(mm[2], 10),
    ciel: propre($(gauche[0]).find("img.image, svg.image").first().attr("title")),
    matin: nombre(g(0, ".bold")),
    aprem: nombre(g(1, ".bold")),
    vent: nombre(g(2, ".bold")),
    dir: g(2, ".littleText").replace(/^N\/D$/i, ""),
    hauteur: null,       // hauteur de neige au sol, cm
    qualite: "",         // FRAICHE, DURE…
    neige24: null,       // ancien gabarit seulement
    limite: null,        // ancien gabarit seulement
    chute: null,         // dernière chute, cm
    chuteDate: "",       // JJ/MM/AAAA
    avalanche: null,     // 1 à 5, null si non communiqué
    avalancheLib: "",
  };

  if (milieu.length >= 3) {
    /* gabarit d'août */
    p.neige24 = nombre(m(0, ".bold"));
    p.qualite = m(0, ".text");
    p.limite = nombre(m(1, ".bold"));
    p.chute = nombre(m(2, ".bold"));
    p.chuteDate = m(2, ".text_italic");
  } else {
    /* gabarit de décembre */
    p.hauteur = nombre(m(0, ".bold"));
    p.qualite = m(0, ".text");
    p.chute = nombre(m(1, ".bold"));
    p.chuteDate = m(1, ".text_italic");
  }
  if (/^n\/?d$/i.test(p.qualite)) p.qualite = "";

  const av = nombre($li.find(".right_weather .avalanche .bold").first().text());
  p.avalanche = av && av >= 1 && av <= 5 ? av : null;   // 0/5 = non défini
  p.avalancheLib = p.avalanche ? propre($li.find(".libelle_avalanche").first().text()) : "";

  return p;
}

/* ------------------------------------------------------------------ */
/* Domaine (ancien gabarit)                                           */

function lireGroupe($, el) {
  const $g = $(el);
  const code = codeIcone($g.find("img.img_type").attr("src"));
  const { famille, couleur } = decoder(code);
  const etatBrut = codeIcone($g.find(".status img").attr("src")).toUpperCase();
  if (code && !REMONTEES.includes(famille) && !["ZL", "LIAISON", "PISTE", ""].includes(famille))
    inconnus.add(code);
  const nom = (propre($g.find(".prl_name .text").first().text()) || propre($g.attr("title")))
    .replace(/[.\s]+$/, "");
  const horaires = propre($g.find(".prl_name .subtext").first().text());
  const message = propre($g.find(".prl_message .text").first().text());
  return {
    ty: REMONTEES.includes(famille) ? famille : "",
    c: couleur || (famille === "LIAISON" || famille === "ZL" ? "k" : ""),
    nm: nom,
    hr: horaires ? horaires.replace(/\s+/, "–") : "—",
    e: ETATS[etatBrut] || "F",
    no: message && !/^non[- ]stop$/i.test(message) ? message : undefined,
  };
}

function lireDomaine($) {
  const blocs = [];
  $(".card").each((_, card) => {
    const $c = $(card);
    const nom = propre($c.find(".card-header .sector").first().text());
    if (!nom) return;
    const bloc = { nom, sections: [] };
    $c.find(".card-body").each((__, body) => {
      const $b = $(body);
      const titre = propre($b.find("p.center").first().text());
      const ouvTxt = propre($b.find("p.right .right_bold").first().text());
      const totTxt = propre($b.find("p.right").first().text()).replace(/^\D*\d+\s*\/\s*/, "");
      const items = [];
      $b.find(".prl_group").each((___, g) => {
        const it = lireGroupe($, g);
        if (it.nm) items.push(it);
      });
      if (!items.length) return;
      bloc.sections.push({
        titre: titre || "Détail",
        ouv: ouvTxt ? parseInt(ouvTxt, 10) : items.filter((i) => i.e !== "F").length,
        tot: totTxt ? parseInt(totTxt, 10) : items.length,
        items,
      });
    });
    if (bloc.sections.length) blocs.push(bloc);
  });
  return blocs;
}

function compter(blocs) {
  let rmO = 0, rmT = 0, pO = 0, pT = 0;
  const parCouleur = { v: [0, 0], b: [0, 0], r: [0, 0], n: [0, 0], k: [0, 0] };
  for (const b of blocs) for (const s of b.sections) {
    const remontee = /remont/i.test(s.titre);
    for (const it of s.items) {
      const ouvert = it.e !== "F";
      if (remontee) { rmT++; if (ouvert) rmO++; }
      else {
        pT++; if (ouvert) pO++;
        const c = it.c || "k";
        if (parCouleur[c]) { parCouleur[c][1]++; if (ouvert) parCouleur[c][0]++; }
      }
    }
  }
  return [
    { p: "",  ouv: rmO, tot: rmT, l: "Remontées" },
    { p: "s", ouv: pO,  tot: pT,  l: "Pistes" },
    { p: "v", ouv: parCouleur.v[0], tot: parCouleur.v[1], l: "Vertes" },
    { p: "b", ouv: parCouleur.b[0], tot: parCouleur.b[1], l: "Bleues" },
    { p: "r", ouv: parCouleur.r[0], tot: parCouleur.r[1], l: "Rouges" },
    { p: "n", ouv: parCouleur.n[0], tot: parCouleur.n[1], l: "Noires" },
    { p: "o", ouv: parCouleur.k[0], tot: parCouleur.k[1], l: "Itinéraires" },
  ].filter((c) => c.tot > 0);
}

/* ------------------------------------------------------------------ */
/* Bandeau                                                            */

const deg = (v) => (v === null ? "—" : `${v}°`);
const cm = (v) => (v === null ? "—" : `${v} cm`);

function bandeau(points) {
  const ref = points.find((a) => a.lieu === REFERENCE) || points[0];
  const haut = points.slice().sort((a, b) => b.alt - a.alt)[0];
  const hero = [];
  if (!ref) return hero;

  hero.push({ k: "Temp. sommet", v: deg(haut.aprem), l: `${haut.lieu} · ${haut.alt} m`, c: "" });
  hero.push({ k: "Temp. station", v: deg(ref.aprem), l: `${ref.lieu} · ${ref.alt} m`, c: "n" });

  if (haut.hauteur !== null || ref.hauteur !== null) {
    hero.push({ k: "Neige au sommet", v: cm(haut.hauteur), l: haut.qualite || "Hauteur au sol", c: "n" });
    hero.push({ k: "Neige en station", v: cm(ref.hauteur), l: ref.qualite || "Hauteur au sol", c: "n" });
  } else {
    hero.push({ k: "Vent", v: ref.vent === null ? "—" : `${ref.vent} km/h`, l: ref.dir ? `Secteur ${ref.dir}` : "—", c: "w" });
    hero.push({ k: "Neige sur 24 h", v: cm(ref.neige24), l: ref.qualite || "—", c: "" });
  }

  /* dernière chute : la plus récente des points de domaine skiable */
  const dateDe = (s) => { const m = (s || "").match(/(\d{2})\/(\d{2})\/(\d{4})/); return m ? `${m[3]}${m[2]}${m[1]}` : ""; };
  const chute = points
    .filter((p) => p.chute !== null && p.chuteDate && p.alt >= 1500)
    .sort((a, b) => dateDe(b.chuteDate).localeCompare(dateDe(a.chuteDate)) || b.alt - a.alt)[0];
  hero.push(chute
    ? { k: "Dernière chute", v: `+${chute.chute} cm`, l: `${chute.chuteDate} · ${chute.lieu}`, c: "" }
    : { k: "Dernière chute", v: "—", l: "Non communiquée", c: "" });

  /* risque d'avalanche : le plus élevé annoncé sur le domaine */
  const av = points.filter((p) => p.avalanche).sort((a, b) => b.avalanche - a.avalanche)[0];
  hero.push(av
    ? { k: "Risque avalanche", v: `${av.avalanche}/5`, l: av.avalancheLib || "—", c: av.avalanche >= 3 ? "w" : "" }
    : { k: "Risque avalanche", v: "—", l: "Non communiqué", c: "" });

  return hero;
}

/* ------------------------------------------------------------------ */

function extraire(html) {
  const $ = cheerio.load(html);
  const texte = $("body").text();

  const data = {
    schema: SCHEMA,
    ecusson: "LA",
    station: "LES ARCS",
    soustitre: "Arc 1950 · Paradiski · Bulletin du domaine",
    maj: null,                         // heure annoncée par la source
    collecte: new Date().toISOString(),// heure du relevé par CSMART
    source: "Lumiplan",
    hero: [],
    compteurs: [],
    altitudes: [],
    domaine: { publie: false, motif: "" },
    blocs: [],
  };

  const m = texte.match(/Mise à jour le\s+(\d{2})\/(\d{2})\/(\d{4})\s+à\s+(\d{2}):(\d{2})/);
  if (m) data.maj = `${m[3]}-${m[2]}-${m[1]}T${m[4]}:${m[5]}:00`;

  $("li[id^=slide]").each((_, li) => {
    const p = lirePoint($, li);
    if (p) data.altitudes.push(p);
  });
  data.altitudes.sort((a, b) => b.alt - a.alt);

  data.blocs = lireDomaine($);
  if (data.blocs.length) {
    data.domaine = { publie: true, motif: "" };
    data.compteurs = compter(data.blocs);
  } else {
    data.domaine = { publie: false, motif: "Non publié par la source" };
  }

  data.hero = bandeau(data.altitudes);
  return data;
}

/* ------------------------------------------------------------------ */

function verifier(d) {
  const e = [];
  if (!d.maj) e.push("horodatage absent");
  if (!d.altitudes.length) e.push("aucun point de mesure");
  const lus = d.altitudes.filter((a) => a.matin !== null || a.aprem !== null).length;
  if (d.altitudes.length && !lus) e.push("aucune température lisible — le gabarit a sans doute changé");
  if (d.domaine.publie) {
    const n = d.blocs.reduce((t, b) => t + b.sections.reduce((u, s) => u + s.items.length, 0), 0);
    if (n < 5) e.push(`domaine : seulement ${n} éléments`);
    if (d.blocs.some((b) => b.sections.some((s) => s.items.some((i) => !i.nm))))
      e.push("domaine : des éléments sans nom");
  }
  return e;
}

async function main() {
  const local = process.argv[2];
  let html;
  try {
    html = local ? readFileSync(local, "utf8") : await telecharger(SOURCE);
  } catch (err) {
    console.error("Récupération impossible :", err.message);
    process.exit(1);
  }

  const data = extraire(html);
  const erreurs = verifier(data);

  if (erreurs.length) {
    console.error("Bulletin rejeté —", erreurs.join(", "));
    if (existsSync(SORTIE)) {
      try {
        const ancien = JSON.parse(readFileSync(SORTIE, "utf8"));
        console.error(`Fichier existant conservé (source du ${ancien.maj}).`);
      } catch { /* fichier illisible : rien à dire de plus */ }
    }
    process.exit(1);
  }

  writeFileSync(SORTIE, JSON.stringify(data, null, 2) + "\n");

  const rm = data.compteurs[0];
  console.log(
    `Bulletin écrit — ${data.altitudes.length} points · ` +
      (data.domaine.publie
        ? `${data.blocs.length} secteurs · ${rm.ouv}/${rm.tot} remontées`
        : "domaine non publié par la source") +
      ` · source du ${data.maj}`
  );
  if (!data.domaine.publie)
    console.log("::notice::Remontées et pistes absentes de la source : l'écran affiche météo, neige et avalanche.");
  if (inconnus.size) console.warn("Codes d'icône non répertoriés :", [...inconnus].join(", "));
}

main();
