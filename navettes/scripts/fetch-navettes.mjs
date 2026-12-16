#!/usr/bin/env node
/**
 * CSMART — horaires des navettes Arc 1600 ↔ Arc 1950/2000 et du funiculaire
 *
 * Produit navettes/horaires.json, lu par navettes/index.html (CSMART TV) et,
 * à terme, par CSMART Mobile.
 *
 *   node navettes/scripts/fetch-navettes.mjs
 *   node navettes/scripts/fetch-navettes.mjs navettes.html funiculaire.html   (mise au point)
 *
 * Ce sont des horaires de saison, publiés par la station sur lesarcs.com :
 * ils ne changent pas chaque jour. Le job tourne une fois par semaine pour
 * repérer une modification, et ne commite que si le contenu a changé.
 *
 * Structure de la page navettes, relevée le 16/12/2026 :
 *   .NodeLine-title                    sens : « Arc 1600 > Arc 1950/2000 »
 *   .NodeLine-schedules                les périodes de ce sens
 *     .ParagraphLineSchedule           une période
 *       .ParagraphLineSchedule-title   « Du 19 décembre 2026 au 27 mars 2027 - Tous les jours »
 *       table thead th                 les arrêts, dans l'ordre du trajet
 *       table tbody tr td              un départ par ligne ; cellule vide = arrêt non desservi
 *
 * Page funiculaire : bloc « Les horaires et tarifs » — <p><strong>période</strong></p>
 * suivi d'une liste <ul><li>plage horaire</li></ul>.
 *
 * Les horaires sont repris tels que publiés, sans correction : si la source
 * comporte une coquille, elle apparaîtra ici, avec le lien vers la source.
 */

import { writeFileSync, readFileSync, existsSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import * as cheerio from "cheerio";

const ICI = dirname(fileURLToPath(import.meta.url));
const SORTIE = join(ICI, "..", "horaires.json");
const BASE = "https://www.lesarcs.com/fr/guide-pratique-les-arcs/se-deplacer-et-se-stationner/";
/* Une ligne = deux sens, pris sur la page de la station qui la publie.
   La page « Arc 1600 » publie plusieurs lignes ; on n'y garde que les sens
   dont le nom désigne la ligne voulue. */
const LIGNES = [
  { ligne: "1950", nom: "Arc 1600 ↔ Arc 1950/2000", url: BASE + "navettes-arc-19502000",
    garde: (sens) => /1950/.test(sens) },
  { ligne: "1800", nom: "Arc 1600 ↔ Arc 1800", url: BASE + "navettes-arc-1600",
    garde: (sens) => /1800/.test(sens) && /1600/.test(sens) && !/1950/.test(sens) },
];
const SOURCE_FUNI =
  "https://www.lesarcs.com/fr/guide-pratique-les-arcs/le-funiculaire-des-arcs";
const DELAI_MS = 20000;
const SCHEMA = 1;

const propre = (s) => (s || "").replace(/\s+/g, " ").trim();

async function telecharger(url) {
  const ctrl = new AbortController();
  const t = setTimeout(() => ctrl.abort(), DELAI_MS);
  try {
    const r = await fetch(url, {
      signal: ctrl.signal,
      headers: { "User-Agent": "CSMART-Hospitality/1.0 (horaires affiches en residence)" },
    });
    if (!r.ok) throw new Error(`HTTP ${r.status} sur ${url}`);
    return await r.text();
  } finally {
    clearTimeout(t);
  }
}

/* ------------------------------------------------------------------ */
/* Dates en toutes lettres                                            */

const MOIS = {
  janvier: 1, fevrier: 2, février: 2, mars: 3, avril: 4, mai: 5, juin: 6,
  juillet: 7, aout: 8, août: 8, septembre: 9, octobre: 10, novembre: 11,
  decembre: 12, décembre: 12,
};

/* « Du 12 au 18 décembre 2026 », « Du 19 décembre 2026 au 27 mars 2027 »,
   « Du 28 mars au 24 avril 2027 », « Vendredi 11 décembre 2026 ».
   Chaque date incomplète emprunte son mois et son année à la suivante. */
export function periode(libelle) {
  /* le mois n'est capturé que s'il en est un : « 12 au 18 » ne doit pas
     lire « au » comme un mois et perdre le 12 */
  const noms = Object.keys(MOIS).join("|");
  const re = new RegExp(`\\b(\\d{1,2})(?:er)?(?:\\s+(${noms}))?(?:\\s+(\\d{4}))?\\b`, "gi");
  const morceaux = [];
  let m;
  while ((m = re.exec(libelle))) {
    if (m[1].length && +m[1] > 31) continue;
    const mois = m[2] ? MOIS[m[2].toLowerCase()] : undefined;
    morceaux.push({ j: +m[1], m: mois, a: m[3] ? +m[3] : undefined });
  }
  if (!morceaux.length) return null;
  for (let i = morceaux.length - 2; i >= 0; i--) {
    morceaux[i].m ??= morceaux[i + 1].m;
    morceaux[i].a ??= morceaux[i + 1].a;
  }
  if (morceaux.some((x) => !x.m || !x.a)) return null;
  const iso = (x) => `${x.a}-${String(x.m).padStart(2, "0")}-${String(x.j).padStart(2, "0")}`;
  const du = iso(morceaux[0]);
  const au = iso(morceaux[morceaux.length - 1]);
  return du <= au ? { du, au } : null;
}

/* ------------------------------------------------------------------ */

function lireNavettes(html) {
  const $ = cheerio.load(html);
  const sens = [];

  $(".NodeLine-title").each((_, h) => {
    const nom = propre($(h).text());
    let $sched = $(h).nextAll(".NodeLine-schedules").first();
    if (!$sched.length) $sched = $(h).parent().find(".NodeLine-schedules").first();

    const periodes = [];
    $sched.find(".ParagraphLineSchedule").each((__, p) => {
      const libelle = propre($(p).find(".ParagraphLineSchedule-title").first().text());
      const $t = $(p).find("table").first();
      const arrets = $t.find("thead th").map((___, th) => propre($(th).text())).get();
      const departs = [];
      $t.find("tbody tr").each((___, tr) => {
        const cel = $(tr).find("td").map((____, td) => propre($(td).text())).get();
        if (cel.some((c) => c)) departs.push(cel.map((c) => (/^\d{1,2}:\d{2}$/.test(c) ? c.padStart(5, "0") : "")));
      });
      periodes.push({ libelle, ...(periode(libelle) || { du: null, au: null }), arrets, departs });
    });

    if (periodes.length) sens.push({ nom, periodes });
  });

  return sens;
}

function lireFuniculaire(html) {
  const $ = cheerio.load(html);
  const $h = $("h3").filter((_, e) => /horaires/i.test($(e).text())).first();
  if (!$h.length) return [];
  const blocs = [];
  let courant = null;
  for (let el = $h.next(); el.length && !el.is("h2, h3"); el = el.next()) {
    if (el.is("p") && el.find("strong").length) {
      const libelle = propre(el.find("strong").first().text());
      courant = { libelle, ...(periode(libelle) || { du: null, au: null }), plages: [] };
      blocs.push(courant);
    } else if (el.is("ul") && courant) {
      el.find("li").each((_, li) => courant.plages.push(propre($(li).text())));
    }
  }
  return blocs.filter((b) => b.plages.length);
}

/* ------------------------------------------------------------------ */

function verifier(d) {
  const e = [];
  if (!d.navettes.length) e.push("aucune ligne de navette");
  for (const l of d.lignes) {
    const n = d.navettes.filter((x) => x.ligne === l.ligne).length;
    if (n !== 2) e.push(`ligne ${l.nom} : ${n} sens trouvés au lieu de 2`);
  }
  for (const s of d.navettes) {
    for (const p of s.periodes) {
      if (!p.du) e.push(`période illisible : « ${p.libelle} »`);
      if (p.arrets.length < 3) e.push(`${s.nom} / ${p.libelle} : moins de 3 arrêts`);
      if (!p.departs.length) e.push(`${s.nom} / ${p.libelle} : aucun départ`);
      if (p.departs.some((r) => r.length !== p.arrets.length))
        e.push(`${s.nom} / ${p.libelle} : lignes de longueur inégale`);
    }
  }
  if (!d.funiculaire.length) e.push("horaires du funiculaire introuvables");
  for (const f of d.funiculaire) if (!f.du) e.push(`funiculaire : période illisible « ${f.libelle} »`);
  return e;
}

async function main() {
  /* mise au point : node fetch-navettes.mjs <page-1950> <page-funiculaire> [<page-1600>] */
  const [fNav, fFuni, f1600] = process.argv.slice(2);
  const locaux = { "1950": fNav, "1800": f1600 };
  const pages = {};
  let hFuni;
  try {
    for (const l of LIGNES) {
      if (locaux[l.ligne]) pages[l.ligne] = readFileSync(locaux[l.ligne], "utf8");
      else if (!fNav) pages[l.ligne] = await telecharger(l.url);
    }
    hFuni = fFuni ? readFileSync(fFuni, "utf8") : await telecharger(SOURCE_FUNI);
  } catch (err) {
    /* fetch ne dit que « fetch failed » : la vraie raison est dans err.cause */
    const c = err.cause;
    console.error("Récupération impossible :", err.message,
      c ? `— ${c.code || ""} ${c.message || c}` : "");
    process.exit(1);
  }

  const data = {
    schema: SCHEMA,
    sources: {
      navettes: Object.fromEntries(LIGNES.map((l) => [l.ligne, l.url])),
      funiculaire: SOURCE_FUNI,
    },
    lignes: LIGNES.filter((l) => pages[l.ligne]).map(({ ligne, nom }) => ({ ligne, nom })),
    navettes: LIGNES.filter((l) => pages[l.ligne]).flatMap((l) =>
      lireNavettes(pages[l.ligne]).filter((x) => l.garde(x.nom)).map((x) => ({ ligne: l.ligne, ...x }))),
    funiculaire: lireFuniculaire(hFuni),
  };

  const erreurs = verifier(data);
  if (erreurs.length) {
    console.error("Horaires rejetés —\n  " + erreurs.join("\n  "));
    console.error("Le fichier existant est conservé.");
    process.exit(1);
  }

  /* On ne réécrit que si le contenu a changé, et l'on date le changement :
     « en vigueur depuis le relevé du … », pas l'heure du dernier passage. */
  const ancien = existsSync(SORTIE) ? JSON.parse(readFileSync(SORTIE, "utf8")) : null;
  const corps = (d) => JSON.stringify({ ...d, releve: undefined });
  if (ancien && corps(ancien) === corps(data)) {
    console.log("Horaires inchangés.");
    return;
  }
  data.releve = new Date().toISOString();
  writeFileSync(SORTIE, JSON.stringify(data, null, 2) + "\n");

  for (const s of data.navettes)
    console.log(`${s.nom} : ` + s.periodes.map((p) => `${p.du}→${p.au} (${p.departs.length})`).join(" · "));
  console.log("Funiculaire : " + data.funiculaire.map((f) => `${f.du}→${f.au}`).join(" · "));
  console.log("horaires.json écrit.");
}

if (process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) main();
