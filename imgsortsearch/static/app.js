"use strict";
/* ImgSortSearch Oberfläche: ohne Frameworks, läuft komplett offline. */

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (t) => String(t ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const FARBEN = ["#2563eb", "#16a34a", "#f59e0b", "#db2777", "#0891b2", "#7c3aed", "#ea580c", "#65a30d"];

async function api(pfad, opt = {}) {
  // Kennung, ohne die der Server ändernde Anfragen ablehnt (Schutz vor fremden Webseiten)
  const o = { ...opt, headers: { "X-ImgSortSearch": "1", ...(opt.headers || {}) } };
  if (o.json !== undefined) { o.body = JSON.stringify(o.json); o.headers["Content-Type"] = "application/json"; o.method = o.method || "POST"; }
  let r;
  try { r = await fetch(pfad, o); }
  catch { throw new Error("Das Programm antwortet nicht. Läuft ImgSortSearch noch?"); }  // sonst „Failed to fetch“
  let daten = null;
  try { daten = await r.json(); } catch { /* leer */ }
  if (!r.ok) throw Object.assign(new Error((daten && daten.detail) || `Fehler ${r.status}`), { status: r.status });
  return daten;
}

// Bildadressen in Themen, Karte, Dubletten, Kaputte Dateien und Personen. Der Stand wechselt, wenn der Server ein
// Vorschaubild ersetzt hat; sonst zeigte der Browser bis zum Neuladen der Seite das alte Bild.
let vorschauStand = "";
function vorschauUrl(id) { return `/api/vorschau/${id}?s=${vorschauStand}`; }
function ansichtUrl(id, kante) { return `/api/ansicht/${id}?kante=${kante}&s=${vorschauStand}`; }
// Stand aus einer Antwort des Servers übernehmen und schon gezeigte Vorschaubilder nachführen
function vorschauStandSetzen(stand) {
  if (!stand || stand === vorschauStand) return;
  vorschauStand = stand;
  $$("#ansicht-themen img, #ansicht-karte img, #ansicht-dubletten img, #ansicht-kaputt img").forEach((img) => {
    const id = ((img.dataset.ohneVorschau || img.src).match(/\/api\/vorschau\/(\d+)\?s=/) || [])[1];
    if (!id) return;
    const adresse = vorschauUrl(id);
    if (!img.naturalWidth) { img.src = adresse; return; }  // noch nicht hingescrollt: lädt erst bei Bedarf
    // Erst tauschen, wenn das neue Bild da ist: eben aussortierte Bilder stehen noch kurz in der Liste, ihre Vorschau
    // gibt es aber nicht mehr
    const neu = new Image();
    neu.onload = () => {
      if (adresse !== vorschauUrl(id)) return;
      if (img.dataset.ohneVorschau) { delete img.dataset.ohneVorschau; if (/^Keine Vorschau/.test(img.title)) img.removeAttribute("title"); }
      img.src = adresse;
    };
    neu.src = adresse;
  });
}

function toast(text, fehler = false) {
  const t = $("#toast");
  t.textContent = text;
  t.classList.toggle("fehler", fehler);
  t.classList.add("zeigen");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => t.classList.remove("zeigen"), fehler ? 6000 : 2800);
}

// Liefert true (Ja), false (Abbrechen) oder "drittes", wenn ein dritter Knopf angegeben ist
// Ist schon ein Dialog offen (z. B. meldet sich ein fertiger Lauf, während eine Rückfrage steht), wartet der nächste:
// sonst wechselte der Text unter der Maus, und die erste Frage bekäme nie eine Antwort.
let dialogReihe = Promise.resolve(), dialogeOffen = 0;
function frage(...args) {
  // ohne Wartende sofort zeigen: manche Aufrufer greifen gleich auf ein Eingabefeld im Dialog zu
  const antwort = dialogeOffen++ ? dialogReihe.then(() => frageZeigen(...args)) : frageZeigen(...args);
  // der nächste erst einen Takt später: der Aufrufer liest nach der Antwort noch Eingaben aus dem Dialog
  dialogReihe = antwort.then(() => new Promise((r) => setTimeout(r))).then(() => { dialogeOffen--; });
  return antwort;
}
function frageZeigen(titel, html, jaText = "OK", drittesText = "", viertesText = "", nurOk = false) {
  return new Promise((ok) => {
    $("#dialog-titel").textContent = titel;
    $("#dialog-text").innerHTML = html;
    $("#dialog-ja").textContent = jaText;
    $("#dialog-drittes").textContent = drittesText;
    $("#dialog-drittes").hidden = !drittesText;
    $("#dialog-viertes").textContent = viertesText;
    $("#dialog-viertes").hidden = !viertesText;
    $("#dialog-nein").hidden = !!nurOk;
    $("#dialog").hidden = false;
    // Fokus in den Dialog: sonst drückte die Eingabetaste noch einmal den Knopf dahinter
    const vorher = document.activeElement;
    $("#dialog").tabIndex = -1;
    $("#dialog").focus();
    const fertig = (w) => {
      $("#dialog").hidden = true;
      if (vorher && vorher.isConnected && vorher !== document.body) vorher.focus({ preventScroll: true });
      $("#dialog-nein").hidden = false;
      $("#dialog-ja").onclick = $("#dialog-nein").onclick = $("#dialog-drittes").onclick = $("#dialog-viertes").onclick = null;
      ok(w);
    };
    // Doppelklick auf „OK“: der zweite Klick darf nicht schon den nächsten, noch ungelesenen Dialog beantworten
    const seit = Date.now(), knopf = (w) => (ev) => { if (ev.detail < 2 || Date.now() - seit > 500) fertig(w); };
    $("#dialog-ja").onclick = knopf(true);
    $$("#dialog-text input").forEach((i) => i.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); fertig(true); } }));
    $("#dialog-nein").onclick = knopf(false);
    $("#dialog-drittes").onclick = knopf("drittes");
    $("#dialog-viertes").onclick = knopf("viertes");
  });
}

/* Fehlt das Vorschaubild (Datei beim Einlesen nicht lesbar, z. B. kaputt), statt des kaputten
   Bild-Symbols des Browsers einen ruhigen Platzhalter zeigen */
const KEINE_VORSCHAU = "data:image/svg+xml," + encodeURIComponent(
  '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"><rect width="100" height="100" fill="#0b0d12"/>'
  + '<path d="M50 41 L60 59 H40 Z" fill="none" stroke="#6b7280" stroke-width="2" stroke-linejoin="round"/>'
  + '<path d="M50 48 V53 M50 56 V56.5" stroke="#6b7280" stroke-width="2" stroke-linecap="round"/></svg>');
document.addEventListener("error", (ev) => {
  const img = ev.target;
  if (img.tagName !== "IMG" || !/\/api\/(vorschau|gesicht)\//.test(img.src) || img.dataset.ohneVorschau) return;
  const adresse = img.src;
  img.dataset.ohneVorschau = adresse;
  img.src = KEINE_VORSCHAU;
  if (!img.title) img.title = /\/api\/gesicht\//.test(adresse) ? "Die Datei ist nicht mehr da oder nicht lesbar."
    : "Keine Vorschau: Die Datei ließ sich beim Einlesen nicht lesen (siehe „Kaputte Dateien“).";
}, true);

/* Nur eine Mitteilung: ohne „Abbrechen“, es gibt nichts abzubrechen */
function mitteilung(titel, html) { return frage(titel, html, "OK", "", "", true); }

// Meldungen für einen Dialog: die ersten, und wie viele es noch gibt (der Server schickt höchstens 100)
function meldungenHtml(liste, anzahl, zeigen = 15) {
  const n = Math.max(anzahl || 0, liste.length), rest = n - Math.min(liste.length, zeigen);
  return liste.slice(0, zeigen).map(esc).join("<br>") + (rest > 0 ? `<br>… und ${rest.toLocaleString("de")} weitere.` : "");
}
const anzahlText = (n, eins, viele) => `${n.toLocaleString("de")} ${n === 1 ? eins : viele}`;
const bilderText = (n) => anzahlText(n, "Bild", "Bilder");

// Datei gelöscht, umbenannt oder Laufwerk ab: im Vollbild die gespeicherte Vorschau statt eines kaputten Symbols
$("#vollbild-img").addEventListener("error", (ev) => {
  const img = ev.target, [, id, stand] = img.src.match(/\/api\/ansicht\/(\d+)\?kante=\d+&(.*)/) || [];
  if (!id) return;
  delete img.dataset.ohneVorschau;  // von einem früheren Bild
  img.src = `/api/vorschau/${id}?${stand}`;
  if (!$("#vollbild").hidden) toast("Die Datei ist nicht mehr da oder nicht lesbar. Zu sehen ist nur die gespeicherte Vorschau.", true);
});

// Inhalt nur ersetzen, wenn er sich geändert hat und dort gerade kein Text markiert ist. Die Statusabfrage läuft
// jede Sekunde: sonst verschwände die Markierung (Fehlermeldung kopieren), und Klicks gingen verloren.
function setzeInhalt(el, html) {
  if (el._inhalt === html) return false;
  const m = window.getSelection();
  if (m && !m.isCollapsed && m.containsNode(el, true)) return false;
  el._inhalt = html;
  el.innerHTML = html;
  return true;
}

const S = {
  einst: null, kategorien: [], zusatz: [], farben: {},
  bilder: [], gesamt: 0, gewaehlt: new Set(), letzter: null, spanne: [], fokus: null,
  modus: localStorage.getItem("modus") || "raster",
  person: null, personName: "", aehnlich: null, bildSuche: null, bereich: null,
  laedt: false, quellenFehlen: [], sortierNr: 0,
};

// Pfad aus einem Eingabefeld: „Als Pfad kopieren“ im Explorer setzt Anführungszeichen drumherum
function pfadAus(feld) { return $(feld).value.trim().replace(/^["“„](.*)["“”]$/, "$1").trim(); }

function farbe(kat) { return S.farben[kat] || "#475069"; }

/* ------------------------------------------------------------ Navigation */

let grundlagenFertig;
const grundlagenDa = new Promise((ok) => { grundlagenFertig = ok; });
// Personen inzwischen umbenannt, zusammengeführt oder korrigiert: Treffer und Bilddetails auffrischen
function personenAuffrischen() {
  S.personenGeaendert = false;
  if (!S.bildSuche && (S.person || $("#q").value.trim())) suchen(false, true);
  else if (S.modus === "liste" && S.fokus) zeigeDetail(S.fokus);
}
// Gespeichert, aber die Suche ist schon wieder offen (langsame Antwort): gleich auffrischen, sonst beim nächsten Öffnen
function personenGeaendert() {
  S.personenGeaendert = true;
  if ($("#ansicht-suche").classList.contains("aktiv")) personenAuffrischen();
}
function zeige(ansicht) {
  $$("nav button").forEach((b) => b.classList.toggle("aktiv", b.dataset.ansicht === ansicht));
  $$(".ansicht").forEach((a) => a.classList.toggle("aktiv", a.id === "ansicht-" + ansicht));
  const laden = { themen: ladeThemen, personen: ladePersonen, sortieren: ladeSortieren, dubletten: ladeDubletten, kaputt: ladeKaputt, einstellungen: einstellungenOeffnen, karte: window.ladeKarte }[ansicht];
  if (ansicht === "suche" && S.personenGeaendert) personenAuffrischen();
  else if (ansicht === "suche" && S.detailVeraltet && S.modus === "liste" && S.fokus) zeigeDetail(S.fokus);
  if (ansicht === "suche") S.detailVeraltet = false;
  if (ansicht === "suche" && S.nachOben) { S.nachOben = false; nachOben(); }
  // gleich nach dem Start sind die Einstellungen noch unterwegs: darauf warten, sonst blieb die Karte bis zum
  // Neuladen kaputt und das Formular der Einstellungen leer
  if (laden) (S.einst ? Promise.resolve() : grundlagenDa).then(() => {
    if ($("#ansicht-" + ansicht).classList.contains("aktiv")) return laden();
  }).catch((e) => toast(e.message, true));
}
$$("nav button").forEach((b) => b.addEventListener("click", () => zeige(b.dataset.ansicht)));

/* ------------------------------------------------------------ Status */

let letzteAktuell = null;
let statusTimer = null;
async function status() {
  clearTimeout(statusTimer);
  try {
    const sortierNr = S.sortierNr;
    const s = await api("/api/status");
    indexHinweis(s.hinweis);
    const i = s.index;
    const knopf = $("#index-knopf");
    if (!i.laeuft) S.wirdAngehalten = false;
    const offenLang = s.ausfuehrlich && s.ausfuehrlich.aktiv ? s.ausfuehrlich.offen : 0;
    const fortsetzen = i.phase === "angehalten" && (s.offen > 0 || offenLang > 0);
    knopf.textContent = i.laeuft ? (S.wirdAngehalten ? "Wird angehalten …" : "Anhalten")
      : (fortsetzen ? "Fortsetzen" : (s.gesamt ? "Index aktualisieren" : "Index erstellen"));
    knopf.disabled = i.laeuft && S.wirdAngehalten;
    knopf.classList.toggle("primaer", !i.laeuft);
    $("#index-phase").textContent = { suchen: "Suche Dateien", metadaten: "Metadaten", orte: "Ortsnamen", analyse: "Analyse", beschreibung_lang: "Beschreibungen", einordnen: "Einordnen", fertig: "Index", angehalten: "Angehalten", fehler: "Fehler", bereit: "Index" }[i.phase] || "Index";
    $("#index-zahl").textContent = i.laeuft && i.gesamt ? `${i.fertig.toLocaleString("de")} / ${i.gesamt.toLocaleString("de")}` : bilderText(s.gesamt);
    $("#index-balken").style.width = i.gesamt ? `${(100 * i.fertig) / i.gesamt}%` : (i.laeuft ? "5%" : "0");
    if (i.laeuft) S.nachholen = 0;
    // Lauf zwischen zwei Abfragen begonnen und schon fertig (wenige Bilder): Treffer trotzdem auffrischen
    if (S.indexStart !== undefined && i.start !== S.indexStart) S.indexLief = true;
    S.indexStart = i.start ?? null;
    const meldung = !i.laeuft && s.neu_einlesen ? "Bilder müssen neu eingelesen werden."
      : S.nachholen ? `${bilderText(S.nachholen)} noch ohne die neu eingeschaltete Analyse.`
      : i.phase === "angehalten" && s.offen ? `Angehalten. ${bilderText(s.offen)} noch nicht analysiert.`
      : (i.phase === "angehalten" && offenLang ? `Angehalten. ${bilderText(offenLang)} noch ohne ausführliche Beschreibung.`
        // seit dem letzten Lauf vorgemerkt (z. B. Bild im Metadaten-Fenster gedreht)
        : !i.laeuft && s.offen && i.meldung === "Index ist aktuell." ? "" : i.meldung);
    const fehlen = (s.quellen_fehlen || []).length ? ` ${s.quellen_fehlen.length} Bilder-Ordner nicht gefunden.` : "";
    $("#index-meldung").textContent = (meldung || (s.offen ? `${bilderText(s.offen)} noch nicht analysiert.` : (s.gesamt ? "Index ist aktuell." : "Noch kein Index erstellt."))) + fehlen;
    const fehlenNeu = s.quellen_fehlen || [];
    if (fehlenNeu.join("\n") !== (S.quellenFehlen || []).join("\n")) {
      S.quellenFehlen = fehlenNeu;
      // Ordner abgezogen oder wieder da: Markierung in den Einstellungen gleich nachführen
      if ($("#ansicht-einstellungen").classList.contains("aktiv")) zeichneQuellen();
    }
    const bild = $("#index-bild");
    bild.classList.toggle("laeuft", i.laeuft && (i.phase === "analyse" || i.phase === "beschreibung_lang"));
    // im Lauf werden laufend Bilder ersetzt: nicht jede Sekunde alles neu laden, erst am Ende
    if (!i.laeuft) vorschauStandSetzen(s.vorschau_stand);
    if (i.laeuft && i.aktuell && i.aktuell !== letzteAktuell) {
      letzteAktuell = i.aktuell;
      bild.style.backgroundImage = `url(/api/vorschau/${i.aktuell}?s=${s.vorschau_stand})`;
      bild.title = i.aktuell_pfad || "";
      bild.innerHTML = "";
    }
    bild.hidden = !i.laeuft && !letzteAktuell;
    if (!letzteAktuell) {  // noch kein Vorschaubild: nicht "Kein Lauf aktiv" zeigen, während der Lauf schon vorbereitet
      const t = i.laeuft ? "Wird vorbereitet …" : "Kein Lauf aktiv";
      if (bild.textContent !== t) bild.innerHTML = `<span>${t}</span>`;
    }
    S.katZahlen = s.kategorien;
    const kz = $("#kat-zahlen");
    const neu = setzeInhalt(kz, Object.entries(s.kategorien).sort((a, b) => b[1] - a[1]).map(([k, n]) =>
      `<div data-kat="${esc(k)}" title="${esc(k)}"><span><span class="punkt" style="background:${farbe(k)}"></span>${esc(k)}</span><b>${n.toLocaleString("de")}</b></div>`).join(""));
    // die Zahl daneben gilt für alle Bilder: andere Filter und alten Suchtext weg, sonst passt die Trefferzahl nicht
    if (neu) $$("div", kz).forEach((d) => d.onclick = () => { alleFilterLeeren(); $("#q").value = ""; $("#f-kategorie").value = d.dataset.kat; zeige("suche"); suchen(); });
    // Antwort von vor dem Start eines Sortierlaufs: hieße fälschlich „fertig“
    const sortLaeuft = !!(s.sortieren && s.sortieren.laeuft) || sortierNr !== S.sortierNr;
    // auch während eine Vorschau berechnet wird: ein zweiter Klick auf „Ausführen“ fragte sonst doppelt nach
    $("#s-ausfuehren").disabled = $("#s-vorschau").disabled = sortLaeuft || !!S.sortierVorschau;
    $("#s-anhalten").hidden = !sortLaeuft;
    if (sortLaeuft) {
      // auch nach Neuladen der Seite: am Ende Ergebnis und Läufe zeigen
      if (!S.sortiertLaeuft) { S.sortiertLaeuft = true; if ($("#ansicht-sortieren").classList.contains("aktiv")) ladeProtokolle(); }
      $("#s-balken-box").hidden = false;
      $("#s-balken").style.width = s.sortieren.laeuft && s.sortieren.gesamt ? `${(100 * s.sortieren.fertig) / s.sortieren.gesamt}%` : "3%";
    } else if (S.sortiertLaeuft) {
      S.sortiertLaeuft = false;
      $("#s-balken-box").hidden = true;
      $("#s-anhalten").disabled = false;
      $("#s-anhalten").textContent = "Anhalten";
      zeigeSortierErgebnis(s.sortieren.ergebnis, true);
      const e = s.sortieren.ergebnis || {};
      if (S.sortierAusAuswahl) {  // aus der Auswahlleiste gestartet: dort Bescheid geben
        S.sortierAusAuswahl = false;
        const z = e.zaehler || {};
        toast((e.fehler || []).length && !z.ok ? `Fehler: ${e.fehler[0]}`
          : `Beschreibung in ${(z.ok || 0).toLocaleString("de")} Datei(en) geschrieben`
            + (z.unveraendert ? `, ${z.unveraendert} unverändert (keine Beschreibung oder schon eine vorhanden)` : "")
            + ((e.fehler || []).length ? `, ${e.fehler.length} Fehler (siehe Sortieren)` : ""), !!(e.fehler || []).length);
      } else if (s.sortieren.ergebnis) {  // auch in einer anderen Ansicht: sonst blieb „Läuft …“ das letzte Wort
        const z = e.zaehler || {}, fehler = z.fehler || (e.fehler || []).length;
        toast(!e.zaehler ? `Sortieren abgebrochen: ${(e.fehler || [])[0] || "unbekannter Fehler"}`
          : `Sortieren ${e.angehalten ? "angehalten" : "fertig"}: ${anzahlText(z.ok || 0, "Datei", "Dateien")} erledigt`
            + (fehler ? `, ${fehler.toLocaleString("de")} Fehler (siehe Sortieren)` : ""), !e.zaehler || !!fehler);
      }
      ladeProtokolle();
      // umbenannt oder verschoben: Suchergebnis und Detailansicht zeigten sonst weiter die alten Namen und Pfade
      if (e.pfade_geaendert) ergebnisNeu();
      if (e.pfade_geaendert) aussortierAnsichtNeu();
    }
    // In einem zweiten Fenster aussortiert oder zurückgelegt: die Suche zeigte sonst weiter Bilder, die es nicht mehr gibt
    const andereZahl = s.gesamt !== S.gesamtStand;
    if (!i.laeuft && !S.indexLief && S.gesamtStand !== undefined && s.gesamt !== S.gesamtStand) trefferAuffrischen().catch(() => {});
    S.gesamtStand = s.gesamt;
    if (S.indexLief && !i.laeuft) {
      sortierVorschauVeraltet(1, "lief der Index");
      nachholenLaden().catch(() => {});  // während des Laufs etwas eingeschaltet oder angehalten: was ist noch offen?
      // Der Lauf gruppiert Gesichter neu und zählt Themen neu: offene Ansicht nicht mit alten Nummern stehen lassen
      if ($("#ansicht-personen").classList.contains("aktiv")) ladePersonen().catch(() => {});
      if ($("#ansicht-themen").classList.contains("aktiv")) (themenGeaendert ? themenZahlen() : ladeThemen()).catch(() => {});
      // neue Bilder sind noch nicht geprüft: sonst stand weiter da „Alle Bilder im Index sind geprüft“.
      // Gelöschte Bilder sind aus den Dublettengruppen gefallen
      aussortierAnsichtNeu();
      ladeFilter().catch(() => {}).then(() => {
        personNochDa().catch(() => {}).then(ergebnisNeu);
        // offene Karte: neue Fotos und Jahre zeigen (nach ladeFilter, von dort kommt die Jahresauswahl)
        if ($("#ansicht-karte").classList.contains("aktiv")) window.ladeKarte().catch(() => {});
      });
    }
    S.indexLief = i.laeuft;
    // Nach geänderten Einstellungen neu eingeordnet (dauert bei vielen Bildern): Kategorien in der Liste nachführen
    if (S.einordnungen !== undefined && s.einordnungen !== S.einordnungen) {
      sortierVorschauVeraltet(1, NEU_EINGEORDNET);
      trefferAuffrischen().then(() => {  // auch die offene Karte: ihr Kategoriefilter zeigte sonst die alte Einordnung
        if ($("#ansicht-karte").classList.contains("aktiv")) return window.ladeKarte();
      }).catch(() => {});
      if ($("#ansicht-themen").classList.contains("aktiv")) (themenGeaendert ? themenZahlen() : ladeThemen()).catch(() => {});
    }
    S.einordnungen = s.einordnungen;
    // Aussortiert, gerettet oder zurückgenommen, auch in einem zweiten Fenster: offene Ansicht nachführen
    if (S.laeufe !== undefined && s.laeufe !== S.laeufe) {
      if ($("#ansicht-sortieren").classList.contains("aktiv")) ladeProtokolle().catch(() => {});
      aussortierAnsichtNeu();
      // fertig: auch das Suchergebnis (umbenannt oder verschoben: gleiche Zahl, aber neue Pfade)
      if (!andereZahl && !sortLaeuft && !s.laeufe.split("-")[3]) ergebnisNeu();
    }
    S.laeufe = s.laeufe;
    if (sortierVorschauStand !== null && s.laeufe !== sortierVorschauLaeufe) {
      sortierVorschauVeraltet(1, "kam ein Lauf dazu oder wurde zurückgenommen");
    }
    // Einstellungen offen: Zeit und Zahlen der letzten Sicherung nachführen
    if (s.sicherungen !== S.sicherungen && $("#ansicht-einstellungen").classList.contains("aktiv")) sicherungZeigen();
    S.sicherungen = s.sicherungen;
    setzeInhalt($("#e-status"), statusText(s));
    zeigeAusfuehrlich(s.ausfuehrlich);
  } catch (e) {  // Server startet noch, oder der Index lässt sich nicht mehr lesen
    if (/^Die Index-Datei ist beschädigt/.test(e.message)) indexHinweis({ art: "beschaedigt", text: e.message });
  }
  // Fenster im Hintergrund oder minimiert: seltener fragen, beim Zurückkommen sofort
  statusTimer = setTimeout(status, S.indexLief ? 1000 : (document.hidden ? 15000 : 2500));
}
document.addEventListener("visibilitychange", () => { if (!document.hidden) status(); });

// Leiste über allen Ansichten: Index beschädigt oder nach einem Schaden aus der Sicherung wiederhergestellt
function indexHinweis(h) {
  const box = $("#index-hinweis");
  box.hidden = !h;
  if (!h) return;
  if ($("span", box).textContent !== h.text) $("span", box).textContent = h.text;
  box.classList.toggle("beschaedigt", h.art === "beschaedigt");
  $("button", box).hidden = h.art === "beschaedigt";  // bleibt stehen, bis neu gestartet wurde
}
$("#index-hinweis button").onclick = async () => {
  try { await api("/api/sicherung/gelesen", { method: "POST" }); indexHinweis(null); } catch (e) { toast(e.message, true); }
};
async function sicherungZeigen() {
  try {
    const { stand, fehler } = await api("/api/sicherung");
    $("#e-sicherung").textContent = (stand ? `Letzte Sicherung: ${new Date(stand.zeit).toLocaleString("de", { dateStyle: "short", timeStyle: "short" })} Uhr, `
      + `${anzahlText(stand.personen, "benannte Person", "benannte Personen")}, ${bilderText(stand.bilder)} mit Kategorien von Hand.` : "Noch keine Sicherung.")
      + (fehler ? ` Die letzte Sicherung ist fehlgeschlagen: ${fehler}` : "");
  } catch { /* Anzeige bleibt */ }
}

function statusText(s) {
  const f = Object.entries(s.modell_fehler || {});
  return [
    `Bilder im Index: <b>${s.gesamt.toLocaleString("de")}</b>`,
    `Noch zu analysieren: <b>${s.offen.toLocaleString("de")}</b>`,
    `exiftool: ${s.exiftool ? "gefunden" : "nicht gefunden (Lesen über Pillow, Einbetten nicht möglich)"}`,
    `Rechnet auf: ${esc(Object.entries(s.geraete || {}).filter(([n]) => n !== "gesichter").map(([, g]) => g)[0] || "wird beim ersten Indexlauf ermittelt")}`,
    ...((s.geraete || {}).gesichter ? [`Gesichter: ${esc(s.geraete.gesichter)}`] : []),
    ...f.map(([n, t]) => `<span style="color:var(--schlecht)">Modell ${esc(n)} nicht verfügbar: ${esc(t)}</span>`),
    ...(s.index.laeuft && s.index.zeiten ? [`<span style="color:var(--text-2, inherit);font-size:12px">Zeiten: ${esc(s.index.zeiten)}</span>`] : []),
    ...(s.index.fehler || []).slice(-5).map((t) => `<span style="color:var(--warn)">${esc(t)}</span>`),
  ].join("<br>");
}

$("#index-knopf").onclick = async () => {
  try {
    if (S.indexLief) {
      S.wirdAngehalten = true;
      $("#index-knopf").textContent = "Wird angehalten …";
      $("#index-knopf").disabled = true;
      await api("/api/index/stop", { method: "POST" });
      toast("Wird nach dem aktuellen Stapel angehalten …");
    } else {
      await api("/api/index/start", { method: "POST" });
      S.indexLief = true;
      toast("Index wird erstellt. Du kannst währenddessen schon suchen.");
    }
  } catch (e) { S.wirdAngehalten = false; toast(e.message, true); if (/Ordner/.test(e.message)) zeige("einstellungen"); }
  status();
};

/* ------------------------------------------------------------ Suche */

async function ladeFilter() {
  const f = await api("/api/filter");
  const fill = (sel, werte, leer) => {
    const alt = sel.value;
    sel.innerHTML = `<option value="">${leer}</option>` + werte.map((w) => `<option value="${esc(w)}">${esc(w)}</option>`).join("");
    behalte(sel, alt);
  };
  // gibt es den gewählten Wert nicht mehr (Thema oder Kategorie gelöscht), auf "Alle" zurück statt leerer Auswahl
  const behalte = (sel, alt) => { sel.value = alt; if (sel.selectedIndex < 0) sel.value = ""; return sel.value !== alt; };
  const altKat = $("#f-kategorie").value, altJahr = $("#f-jahr").value;
  fill($("#f-kategorie"), f.kategorien, "Alle Kategorien");
  fill($("#f-jahr"), f.jahre, "Alle Jahre");
  const th = $("#f-thema"), altThema = th.value;
  th.innerHTML = `<option value="">Alle Themen</option>` + (f.themen || []).map((t) =>
    `<option value="${esc(t.name)}">${esc(t.name)} (${t.anzahl.toLocaleString("de")})</option>`).join("");
  let geaendert = behalte(th, altThema);
  const altKamera = $("#f-kamera").value;
  fill($("#f-kamera"), f.kameras.filter(Boolean), "Alle Kameras");
  const o = $("#f-ort"), altOrt = o.value;
  const n = (x) => x.anzahl.toLocaleString("de");
  const orte = [];
  (f.orte || []).forEach((x) => { const da = orte.find((y) => y.name === x.name); if (da) da.anzahl += x.anzahl; else orte.push({ ...x }); });
  o.innerHTML = `<option value="">Alle Orte</option>`
    + ((f.laender || []).length ? `<optgroup label="Länder">${f.laender.map((l) => `<option value="land:${esc(l.name)}">${esc(l.name)} (${n(l)})</option>`).join("")}</optgroup>` : "")
    + (orte.length ? `<optgroup label="Orte">${orte.map((x) => `<option value="ort:${esc(x.name)}">${esc(x.name)} (${n(x)})</option>`).join("")}</optgroup>` : "");
  if (altOrt && altOrt === S.ortSelten) seltenerOrt(altOrt);
  geaendert = behalte(o, altOrt) || geaendert;
  o.hidden = !(f.laender || []).length;
  geaendert = geaendert || $("#f-kategorie").value !== altKat || $("#f-jahr").value !== altJahr || $("#f-kamera").value !== altKamera;
  return geaendert;  // true: ein Filter ist weggefallen, die Suche sollte neu laufen
}

function sortierungAnpassen(fotoSuche = false) {
  // "Beste Treffer zuerst" gibt es nur bei einer Suche (auch per Foto); beim Start einer Suche ist es die Vorgabe
  const s = $("#f-sort"), suche = !!($("#q").value.trim() || S.aehnlich || fotoSuche), opt = s.querySelector('[value="relevanz"]');
  if (suche && !opt.hidden) return;
  opt.hidden = !suche;
  if (suche && s.value === "datum_ab") s.value = "relevanz";
  else if (!suche && s.value === "relevanz") s.value = "datum_ab";
}

function suchParameter(offset, limit = 240) {
  sortierungAnpassen();
  const p = new URLSearchParams({
    q: $("#q").value, art: $("#art").value, kategorie: $("#f-kategorie").value, thema: $("#f-thema").value, jahr: $("#f-jahr").value,
    kamera: $("#f-kamera").value, ort: $("#f-ort").value, sortierung: $("#f-sort").value, offset, limit,
  });
  if (S.bereich) p.set("bereich", S.bereich);
  if (S.person) p.set("person", S.person);
  if (S.aehnlich) p.set("aehnlich_zu", S.aehnlich);
  return p;
}

let suchNr = 0;
let frischOffen = false;  // neue Suche (nicht nur aufgefrischt) unterwegs, Antwort steht noch aus
let mehrOffen = false, auffrischOffen = false;  // „Weitere laden“ bzw. Auffrischen unterwegs
let tipp = 0;  // Wartezeit nach dem Tippen im Suchfeld, 0: nichts steht aus
function tippAus() { const offen = !!tipp; clearTimeout(tipp); tipp = 0; return offen; }
function fotoSucheBeenden() {
  S.bildSuche = null;
  S.fotoAnfrage = S.fotoLaeuft = null;
  $("#f-foto-chip").hidden = true;
}

// Filter der Suchleiste, die auch für die Suche per Foto gelten
function filterParameter() {
  const p = new URLSearchParams({ kategorie: $("#f-kategorie").value, thema: $("#f-thema").value, jahr: $("#f-jahr").value,
    kamera: $("#f-kamera").value, ort: $("#f-ort").value });
  if (S.bereich) p.set("bereich", S.bereich);
  return p;
}

// Kategorien von Hand geändert, während eine Suche unterwegs war: deren Antwort kennt die Änderung noch nicht und
// zeigte wieder die alte Kategorie. Gemerkt wird je Bild, was seit dem Absenden gesetzt wurde.
let handNr = 0;
const handSeit = new Map();
// Bilder, die seit dem letzten vollständigen Abruf geändert wurden: sie stehen noch in der Liste, beim Server aber
// vielleicht an anderer Stelle oder (Filter) gar nicht mehr. „Weitere laden“ muss so viele Plätze früher ansetzen.
let umgeordnet = new Set();
function handMerken(id, werte) { umgeordnet.add(id); handSeit.set(id, { nr: ++handNr, werte: { ...(handSeit.get(id) || {}).werte, ...werte } }); }
// Schnell hintereinander geklickt (erst Arbeit, dann Privat): erst die eine Änderung fertig, dann die nächste. Sonst
// überholten sich die Antworten, und angezeigt blieb die erste Kategorie.
let handReihe = Promise.resolve();
function handNacheinander(senden) {
  const antwort = handReihe.then(senden);
  handReihe = antwort.catch(() => {});
  return antwort;
}
// seit: handNr beim Absenden der Suche. Spätere Suchen kennen den Stand schon, ältere Antworten zählen nicht mehr.
function handNachtragen(bilder, seit) {
  if (!handSeit.size) return;
  bilder.forEach((b) => { const h = handSeit.get(b.id); if (h && h.nr > seit) Object.assign(b, h.werte); });
  handSeit.clear();
}

// Suche per Foto (ähnliche Bilder oder Person): die Datei bleibt gemerkt, damit Filter die Treffer eingrenzen können
// behalten: nur auffrischen, Auswahl und Position bleiben
async function fotoSuche(anfrage, behalten = false) {
  tippAus();  // eben noch getippt: die verzögerte Textsuche würde die Fotosuche gleich wieder ersetzen
  const neu = anfrage !== S.fotoAnfrage;
  if (neu) sortierungAnpassen(true);
  const p = filterParameter();
  p.set("sortierung", $("#f-sort").value);
  const nr = ++suchNr, hand = handNr;
  S.fotoLaeuft = anfrage;
  let r;
  try {
    // Inhalt behalten statt nur der Datei: liegt das Foto in einem Bilder-Ordner und wird es verschoben, umbenannt oder
    // beschrieben (Sortieren, Beschreibung), kann der Browser es nicht noch einmal lesen, und Filter gingen nicht mehr
    if (!anfrage.gelesen) {
      const d = anfrage.datei, inhalt = await d.arrayBuffer().catch(() => { throw new Error("Das Foto lässt sich nicht lesen. Ist die Datei noch da?"); });
      anfrage.datei = new File([inhalt], d.name || "foto", { type: d.type });
      anfrage.gelesen = true;
      if (nr !== suchNr) return null;
    }
    const fd = new FormData();
    fd.append("datei", anfrage.datei);
    r = await api(`${anfrage.pfad}?${p}`, { method: "POST", body: fd });
  } catch (e) { if (nr !== suchNr) return null; S.fotoLaeuft = null; throw e; }
  if (nr !== suchNr) return null;  // inzwischen neu gesucht oder Filter erneut geändert: nur die letzte Antwort zählt
  S.fotoLaeuft = null;
  if (anfrage.pfad === "/api/personensuche" && !r.gesichter.length) return r;
  if (neu) {
    // Suchtext, Person und „Ähnlich wie“ gelten für die Suche per Foto nicht: nicht stehen lassen, als ob
    $("#q").value = "";
    S.person = S.aehnlich = null;
    $("#f-person-chip").hidden = $("#f-aehnlich-chip").hidden = true;
  }
  handNachtragen(r.bilder, hand);
  zeigeTreffer(r.gesamt, r.bilder, anfrage.text, behalten);
  S.fotoAnfrage = anfrage;
  return r;
}

// Foto nicht lesbar oder kein Gesicht: „Beste Treffer zuerst“ nicht stehen lassen, wenn keine Suche läuft, und
// einen eben eingetippten Text doch noch suchen (seine Suche hat die Fotosuche verdrängt)
function fotoSucheGescheitert() { if (!S.bildSuche) suchen(false, true); }

// Ein Filter hat sich geändert: eine laufende Suche per Foto bleibt bestehen und wird nur eingegrenzt
function filterGeaendert() {
  // eben noch getippt: der neue Text zählt, nicht das Foto oder „Ähnlich wie“ von vorher
  if (tippAus()) { aehnlichBeiText(); suchen(); return; }
  const foto = S.fotoLaeuft || (S.bildSuche && S.fotoAnfrage);
  if (foto) fotoSuche(foto).catch((e) => { fotoSucheGescheitert(); toast(e.message, true); });
  else suchen();
}

async function suchen(weiter = false, behalten = false) {
  if (S.bildSuche && weiter) return;  // Fotosuche liefert alle Treffer auf einmal
  // Suche per Foto noch unterwegs (das Bildmodell lädt beim ersten Mal lange): Auffrischen, etwa weil der Index
  // gerade fertig wurde, darf sie nicht verwerfen. Ihre Antwort ersetzt die Treffer ohnehin.
  if (S.fotoLaeuft && (weiter || behalten)) return;
  if (frischOffen) {
    if (weiter) return;  // „Weitere laden“ gehörte noch zu den alten Treffern
    behalten = false;  // die neue Suche wird nur neu gestellt: trotzdem oben anfangen, alte Auswahl weg
  }
  // Kommt „Weitere laden“ einem Auffrischen in die Quere (oder umgekehrt), verdrängte das eine das andere:
  // dann beides zusammen, also auffrischen und dabei 240 Bilder mehr holen
  const beides = (weiter ? auffrischOffen : behalten && mehrOffen) && S.bilder.length + 240 <= 5000;
  if (beides) { weiter = false; behalten = true; }
  mehrOffen = weiter || beides;
  auffrischOffen = behalten && !weiter;
  if (!weiter) frischOffen = !behalten;
  if (!weiter && !behalten) tippAus();  // diese Suche nimmt den eben getippten Text schon mit
  if (!weiter) fotoSucheBeenden();
  const nr = ++suchNr, hand = handNr;
  // von Hand eingeordnete Bilder sind beim Server nach hinten oder aus dem Filter gerutscht, andere nachgerückt: die
  // würden sonst übersprungen. Doppelte fallen unten heraus.
  const ueberlappt = weiter ? Math.min(umgeordnet.size, S.bilder.length) : 0;
  const offset = weiter ? S.bilder.length - ueberlappt : 0;
  // Auffrischen: so viele Bilder wie schon geladen, sonst fielen nachgeladene samt Auswahl und Position weg
  const limit = behalten && !weiter ? Math.min(5000, Math.max(240, S.bilder.length + (beides ? 240 : 0))) : 240 + ueberlappt;
  try {
    const r = await api("/api/bilder?" + suchParameter(offset, limit));
    if (nr !== suchNr) return;
    frischOffen = mehrOffen = auffrischOffen = false;
    if (weiter && handNr !== hand) return suchen(true);  // währenddessen noch mehr eingeordnet: Stelle neu bestimmen
    if (!weiter) umgeordnet = new Set([...handSeit].filter(([, h]) => h.nr > hand).map(([id]) => id));
    handNachtragen(r.bilder, hand);
    // in der Liste stehen gebliebene Bilder zählen weiter mit, sonst verschwände „Weitere laden“ zu früh
    S.gesamt = r.gesamt + (weiter ? S.bilder.filter((b) => umgeordnet.has(b.id) && !passtZumFilter(b)).length : 0);
    const vorher = S.bilder;
    if (weiter) {  // läuft der Index nebenher, verschiebt sich die Liste: keine Bilder doppelt anzeigen
      const schon = new Set(S.bilder.map((b) => b.id));
      S.bilder = S.bilder.concat(r.bilder.filter((b) => !schon.has(b.id)));
    } else S.bilder = r.bilder;
    if (!weiter) { if (behalten) trefferBehalten(vorher); else neueTreffer(); }
    zeichneErgebnis();
    if (!weiter && S.modus === "liste" && S.fokus) zeigeDetail(S.fokus);
  } catch (e) {
    if (nr !== suchNr) return;  // inzwischen läuft eine neuere Suche
    frischOffen = mehrOffen = auffrischOffen = false;
    toast(e.message, true);
    // „Ähnliche“ zu einem noch nicht analysierten Bild: Filter weg, sonst stünde er über den alten Treffern
    if (!weiter && S.aehnlich) { S.aehnlich = null; $("#f-aehnlich-chip").hidden = true; suchen(); }
  }
}

// Von Hand geändertes Bild: gehört es noch zu den gewählten Filtern (Kategorie, Jahr)?
function passtZumFilter(b) {
  const kat = $("#f-kategorie").value, jahr = $("#f-jahr").value;
  return (!kat || b.kategorie === kat || (b.zusatz || []).includes(kat)) && (!jahr || (b.datum || "").startsWith(jahr));
}

// Gezeigtes Bild ist herausgefallen: das nächste an seiner Stelle, sonst spränge man beim Durcharbeiten an den Anfang
function fokusNachbar(vorher) {
  const da = new Set(S.bilder.map((b) => b.id)), i = vorher.findIndex((b) => b.id === S.fokus);
  if (i < 0) return S.bilder[0]?.id ?? null;
  const b = vorher.slice(i + 1).find((x) => da.has(x.id)) || vorher.slice(0, i).reverse().find((x) => da.has(x.id)) || S.bilder[0];
  return b?.id ?? null;
}

// Aufgefrischt: Auswahl behalten, soweit die Bilder noch da sind
function trefferBehalten(vorher) {
  const da = new Set(S.bilder.map((b) => b.id));
  S.gewaehlt = new Set([...S.gewaehlt].filter((i) => da.has(i)));
  if (!da.has(S.fokus)) S.fokus = fokusNachbar(vorher);
}

// Andere Suche: Auswahl weg und oben anfangen, sonst stünde man mitten in den neuen Treffern und sähe die besten nicht
function neueTreffer() {
  S.gewaehlt.clear();
  S.letzter = null; S.spanne = [];  // Umschalt+Klick nicht ab einem Bild aus der vorigen Suche
  S.fokus = S.bilder[0]?.id ?? null;
  S.fokusRaster = null;
  // Treffer kamen, während eine andere Ansicht offen war: verborgen lässt sich nicht scrollen, zeige() holt es nach
  if ($("#ansicht-suche").classList.contains("aktiv")) nachOben(); else S.nachOben = true;
}
function nachOben() { $("#raster").scrollTop = $("#liste").scrollTop = $("#detail").scrollTop = 0; }

// Hinweis-Schild eines Filters mit ✕; lange Dateinamen werden gekürzt, damit das ✕ erreichbar bleibt
function chip(feld, text, titel, weg) {
  const c = $(feld);
  c.hidden = false;
  c.innerHTML = `<span title="${esc(text)}">${esc(text)}</span> <button title="${titel}">✕</button>`;
  $("button", c).onclick = weg;
}

function zeigeTreffer(gesamt, bilder, text, behalten = false) {
  ++suchNr;  // eine noch laufende normale Suche darf das Ergebnis nicht mehr überschreiben
  frischOffen = mehrOffen = auffrischOffen = false;
  S.bildSuche = text;
  chip("#f-foto-chip", text, "Zurück zur normalen Suche", () => suchen());
  const vorher = S.bilder;
  S.gesamt = gesamt; S.bilder = bilder;
  if (behalten) trefferBehalten(vorher); else neueTreffer();
  zeichneErgebnis();
  if (S.modus === "liste" && S.fokus) zeigeDetail(S.fokus);
}

function marke(b) {
  const zusatz = (b.zusatz || []).map((k) => `<span class="zusatz-punkt" style="background:${farbe(k)}" title="${esc(k)}"></span>`).join("");
  return `<span class="marke ${b.manuell ? "hand" : ""}" style="box-shadow: inset 3px 0 0 ${farbe(b.kategorie)}">${esc(b.kategorie)}${zusatz}</span>`;
}
function zusatzText(b) {
  return (b.zusatz || []).map((k) => ` · <span style="color:${farbe(k)}">${esc(k)}</span>`).join("");
}

function zeichneErgebnis() {
  $("#treffer").textContent = `${S.gesamt.toLocaleString("de")} Treffer`;
  const mehr = S.bilder.length < S.gesamt ? `<div class="mehr"><button class="knopf" id="mehr-laden">Weitere ${Math.min(240, S.gesamt - S.bilder.length)} laden</button></div>` : "";
  if (S.modus === "raster") {
    $("#raster").innerHTML = S.bilder.map((b) =>
      `<div class="kachel ${S.gewaehlt.has(b.id) ? "gewaehlt" : ""}" data-id="${b.id}" title="${esc(b.name)}${b.beschreibung ? "\n" + esc(b.beschreibung) : ""}">
        <img loading="lazy" src="/api/vorschau/${b.id}?v=${b.stand}" alt="">${marke(b)}</div>`).join("") + mehr;
  } else {
    $("#liste").innerHTML = S.bilder.map((b) =>
      `<div class="eintrag ${S.gewaehlt.has(b.id) ? "gewaehlt" : ""} ${S.fokus === b.id ? "fokus" : ""}" data-id="${b.id}">
        <img loading="lazy" src="/api/vorschau/${b.id}?v=${b.stand}" alt="">
        <div><div class="n">${esc(b.name)}</div><div class="m">${esc(datumText(b.datum))} · <span style="color:${farbe(b.kategorie)}">${esc(b.kategorie)}</span>${zusatzText(b)}${b.tags ? " · " + esc(b.tags) : ""}</div></div></div>`).join("") + mehr;
    if (!S.bilder.length) $("#detail").innerHTML = `<div class="leer">Keine Treffer</div>`;
  }
  // im gezeigten Teil suchen: Raster und Liste behalten ihren Inhalt, „Weitere laden“ gibt es dann zweimal
  const m = $(S.modus === "raster" ? "#raster #mehr-laden" : "#liste #mehr-laden");
  if (m) m.onclick = () => suchen(true);
  if (!S.bilder.length) {
    // Keine Treffer: zeigen, welche Filter die Suche einschränken, und sie mit einem Klick entfernen
    const filter = aktiveFilter();
    const text = filter.length
      ? `Keine Bilder gefunden. Aktive Filter: <b>${filter.map(esc).join(", ")}</b>. <button class="knopf leicht" id="filter-weg">Alle Filter entfernen</button>`
      : `Keine Bilder gefunden. ${S.gesamt === 0 && !$("#q").value.trim() && !S.bildSuche
        ? (S.einst && S.einst.quellen.length ? "Starte links unten den Index, damit die Bilder hier erscheinen."
          : "Lege unter Einstellungen einen Bilder-Ordner an und starte den Index.") : ""}`;
    if (S.modus === "raster") $("#raster").innerHTML = `<div class="mehr hinweis">${text}</div>`;
    else $("#detail").innerHTML = `<div class="leer">${text}</div>`;
    const weg = $(S.modus === "raster" ? "#raster #filter-weg" : "#detail #filter-weg");
    if (weg) weg.onclick = filterEntfernen;
  }
  auswahlLeiste();
}

const FILTER_FELDER = [["#f-kategorie", "Kategorie"], ["#f-thema", "Thema"], ["#f-jahr", "Jahr"], ["#f-kamera", "Kamera"], ["#f-ort", "Ort"]];
function aktiveFilter() {
  const erg = FILTER_FELDER.filter(([s]) => $(s) && $(s).value).map(([s, n]) => `${n}: ${$(s).selectedOptions[0]?.textContent || $(s).value}`);
  if (S.person) erg.push(`Person: ${S.personName || "gewählt"}`);
  if (S.aehnlich) erg.push("Ähnlich wie ein Bild");
  if (S.bereich) erg.push("Kartenbereich");
  if ($("#q").value.trim() && $("#art").value !== "beides") erg.push(`Suchart: ${$("#art").selectedOptions[0].textContent}`);
  return erg;
}
function alleFilterLeeren() {
  FILTER_FELDER.forEach(([s]) => { if ($(s)) $(s).value = ""; });
  $("#art").value = "beides";
  S.person = null; S.aehnlich = null;
  $("#f-person-chip").hidden = true; $("#f-aehnlich-chip").hidden = true;
  if (typeof bereichEntfernen === "function") bereichEntfernen();
}
function filterEntfernen() {
  alleFilterLeeren();
  filterGeaendert();
}

function groesseText(n) {
  n = n || 0;
  if (!n) return "0 KB";  // nichts (z. B. nichts angezeigt) nicht als „1 KB“ zeigen
  if (n < 1024 * 1024) return `${Math.max(1, Math.round(n / 1024)).toLocaleString("de")} KB`;
  if (n >= 1024 ** 3) return `${(n / 1024 ** 3).toLocaleString("de", { maximumFractionDigits: 1 })} GB`;
  return `${(n / 1048576).toLocaleString("de", { maximumFractionDigits: 1 })} MB`;
}

function datumText(d) {
  if (!d) return "ohne Datum";
  const x = new Date(d.replace(" ", "T"));
  return isNaN(x) ? d : x.toLocaleString("de-DE", { dateStyle: "medium", timeStyle: "short" });
}

// „Canon“ + „Canon EOS 80D“: der Hersteller steht bei vielen Kameras schon im Modell
function kameraText(b) {
  const h = (b.hersteller || "").trim(), m = (b.modell || "").trim();
  return h && m.toLowerCase().startsWith(h.split(/\s+/)[0].toLowerCase()) ? m : [h, m].filter(Boolean).join(" ") || "unbekannt";
}

function waehle(id, ev) {
  const ids = S.bilder.map((b) => b.id);
  // Umschalt ohne Markierung: in der Liste ist das gezeigte Bild der Anfang (wie im Explorer)
  if (ev.shiftKey && !S.gewaehlt.size && S.modus === "liste" && S.fokus != null) { S.letzter = S.fokus; S.spanne = []; }
  // Umschalt: Bereich ab dem zuletzt angeklickten Bild. Liegt das nicht mehr in der Liste (neue Suche),
  // wählte der Klick bisher gar nichts aus: dann wie ein normaler Klick behandeln
  const bereich = ev.shiftKey && S.letzter != null && ids.includes(S.letzter);
  if (bereich) {
    // Der Anfang bleibt fest, wie im Explorer: ein kürzerer Bereich nimmt die zu viel markierten wieder weg
    S.spanne.forEach((i) => S.gewaehlt.delete(i));
    const [a, b] = [ids.indexOf(S.letzter), ids.indexOf(id)].sort((x, y) => x - y);
    S.spanne = ids.slice(a, b + 1).filter((i) => !S.gewaehlt.has(i));
    S.spanne.forEach((i) => S.gewaehlt.add(i));
  } else if (ev.ctrlKey || ev.metaKey) {
    S.gewaehlt.has(id) ? S.gewaehlt.delete(id) : S.gewaehlt.add(id);
  } else {
    S.gewaehlt = new Set([id]);
  }
  if (!bereich) { S.letzter = id; S.spanne = []; }
  S.fokus = id;
  aktualisiereAuswahl();
  if (S.modus === "liste") zeigeDetail(id);
}

function aktualisiereAuswahl() {
  $$(".kachel, .eintrag").forEach((el) => {
    const id = +el.dataset.id;
    el.classList.toggle("gewaehlt", S.gewaehlt.has(id));
    el.classList.toggle("fokus", S.fokus === id);
  });
  auswahlLeiste();
}

function auswahlLeiste() {
  const n = S.gewaehlt.size;
  $("#auswahl-leiste").hidden = n === 0;
  $("#ergebnis").classList.toggle("mit-leiste", n > 0);  // Liste und Bilddetails nicht unter der Leiste verstecken
  $("#auswahl-zahl").textContent = `${n.toLocaleString("de")} ausgewählt`;
  $("#auswahl-kategorien").innerHTML = S.kategorien.map((k) =>
    `<button class="kat-knopf" data-kat="${esc(k)}" style="border-color:${farbe(k)}">${esc(k)}</button>`).join("");
  $$("#auswahl-kategorien button").forEach((b) => b.onclick = () => kategorieSetzen([...S.gewaehlt], b.dataset.kat));
  // Zusatzkategorien: Haben alle markierten Bilder sie schon, nimmt ein Klick sie wieder weg
  const gewaehlt = S.bilder.filter((b) => S.gewaehlt.has(b.id));
  $("#auswahl-zusatz").hidden = !S.zusatz.length;
  $("#auswahl-zusatz").innerHTML = S.zusatz.map((k) => {
    const alle = gewaehlt.length > 0 && gewaehlt.every((b) => (b.zusatz || []).includes(k));
    const einige = !alle && gewaehlt.some((b) => (b.zusatz || []).includes(k));
    return `<button class="kat-knopf zusatz ${alle ? "aktiv" : ""} ${einige ? "teils" : ""}" data-kat="${esc(k)}" data-an="${alle ? 0 : 1}"
      title="${alle ? "Bei allen markierten Bildern entfernen" : "Allen markierten Bildern hinzufügen"}"
      style="${alle ? `background:${farbe(k)}` : `border-color:${farbe(k)}`}">${alle ? "✓ " : "+ "}${esc(k)}</button>`;
  }).join("");
  $$("#auswahl-zusatz button").forEach((b) => b.onclick = () => zusatzSetzen([...S.gewaehlt], b.dataset.kat, b.dataset.an === "1"));
}

async function zusatzSetzen(ids, kat, an) {
  try {
    await handNacheinander(() => api("/api/bilder/zusatz", { json: { ids, kategorie: kat, an } }));
    sortierVorschauVeraltet(ids.length, NEU_EINGEORDNET);
    S.bilder.forEach((b) => {
      if (!ids.includes(b.id)) return;
      const z = new Set(b.zusatz || []);
      if (an) z.add(kat); else z.delete(kat);
      b.zusatz = S.zusatz.filter((k) => z.has(k));
      handMerken(b.id, { zusatz: b.zusatz });
    });
    zeichneErgebnis();
    if (S.modus === "liste" && S.fokus) zeigeDetail(S.fokus);
    status();
    toast(an ? `${ids.length} Bild(er) + ${kat}` : `${ids.length} Bild(er) ohne ${kat}`);
  } catch (e) { toast(e.message, true); }
}

// von Hand gesetzte oder entfernte Zusatzkategorien eines Bildes zurücknehmen
async function zusatzAutomatisch(id, namen) {
  try {
    for (const kategorie of namen) await handNacheinander(() => api("/api/bilder/zusatz", { json: { ids: [id], kategorie, an: null } }));
    sortierVorschauVeraltet(namen.length, NEU_EINGEORDNET);
    await bilderNachladen([id]);
    status();
    toast("Zusatzkategorien wieder automatisch");
  } catch (e) { toast(e.message, true); }
}

async function neuBewerten(ids) {
  const lang = !!(S.einst.beschreibung.ausfuehrlich && S.einst.beschreibung.ausfuehrlich.aktiv);
  const w = await frage("Neu bewerten",
    `<p>${ids.length.toLocaleString("de-DE")} Bild(er) neu bewerten.</p>
     <p><b>Neu einordnen</b> wendet Themen, Uhrzeit und Regeln erneut an, immer auf alle Bilder. Das geht in Sekunden.</p>
     ${lang ? `<p><b>Beschreibung neu</b> erzeugt nur die ausführliche Beschreibung noch einmal (z. B. nach einem Modellwechsel). Alles andere bleibt.</p>` : ""}
     <p><b>Komplett neu analysieren</b> erkennt Bildinhalt, Gesichter und Text noch einmal. Das dauert je Bild etwas.</p>
     <p>Kategorien, die du von Hand gesetzt hast, bleiben in allen Fällen erhalten.</p>`,
    "Komplett neu analysieren", "Neu einordnen", lang ? "Beschreibung neu" : "");
  if (w === false) return;
  try {
    if (w === true || w === "viertes") {
      const r = await api(w === true ? "/api/bilder/neu-analysieren" : "/api/bilder/neu-beschreiben", { json: { ids } });
      toast(r.gestartet ? `${r.vorgemerkt} Bild(er) werden neu bearbeitet …` : `${r.vorgemerkt} Bild(er) vorgemerkt. Sie kommen im nächsten Indexlauf dran.`);
    } else {
      await api("/api/einordnen", { method: "POST" });
      toast("Neu eingeordnet");
      if (S.bildSuche) await bilderNachladen(ids);  // Foto- oder Personensuche nicht verwerfen
      else suchen(false, true);
    }
    status();
  } catch (e) { toast(e.message, true); }
}
$("#auswahl-neu").onclick = () => neuBewerten([...S.gewaehlt]);

/* ------------------------------------------------------------ Ausführliche Beschreibungen */

// Grobe Schätzung je Bild (Sekunden) auf einer Mittelklasse-Grafikkarte wie der RX 5600 XT;
// der Prozessor braucht etwa 8-mal so lange. Nach den ersten Bildern zeigt das Programm den gemessenen Wert.
const LANG_SEK = { "microsoft/Florence-2-large": { sehr_detailliert: 3, detailliert: 2 },
                   "microsoft/Florence-2-base": { sehr_detailliert: 1.1, detailliert: 0.8 } };
function dauerText(sek) {
  if (sek < 90) return `${Math.round(sek)} Sekunden`;
  if (sek < 5400) return `${Math.round(sek / 60)} Minuten`;
  if (sek < 172800) return `${(sek / 3600).toLocaleString("de", { maximumFractionDigits: 1 })} Stunden`;
  return `${(sek / 86400).toLocaleString("de", { maximumFractionDigits: 1 })} Tage`;
}
function zeigeAusfuehrlich(a) {
  if (!a) return;
  const box = $("#e-lang-box");
  const d = a.download || {};
  // ein laufender Download bleibt sichtbar (und abbrechbar), auch wenn der Schalter aus ist
  box.hidden = !$("#e-lang").checked && !d.laeuft;
  // Download fertig oder abgebrochen: Modellliste (gebraucht/ungenutzt, Größen) neu zeigen
  if (S.langDlLief && !d.laeuft && $("#ansicht-einstellungen").classList.contains("aktiv")) modelleZeigen();
  S.langDlLief = !!d.laeuft;
  // eingeschaltet, aber das gewählte Modell fehlt: Fortschritt, Fehler oder ein Knopf zum Laden
  const fehlt = a.aktiv && !a.vorhanden;
  const zeigeDl = d.laeuft || fehlt;
  $("#e-lang-download").hidden = !zeigeDl;
  if (zeigeDl) {
    const mb = (x) => Math.round(x / 1048576).toLocaleString("de");
    const name = $(`#e-lang-modell option[value="${d.modell}"]`)?.textContent.split(":")[0] || "Modell";
    const eigenerFehler = d.fehler && d.modell === a.modell;
    $("#e-lang-download-text").textContent = d.laeuft
      ? `${name} wird heruntergeladen: ${mb(d.fertig)} von ${d.gesamt ? mb(d.gesamt) : "?"} MB`
      : eigenerFehler
        ? `Download ${d.fehler === "abgebrochen" ? "abgebrochen" : `fehlgeschlagen: ${d.fehler}`}. Bereits Geladenes bleibt und wird beim nächsten Versuch fortgesetzt.`
        : "Das gewählte Modell ist noch nicht geladen.";
    $("#e-lang-balken").style.width = d.laeuft && d.gesamt ? `${(100 * d.fertig) / d.gesamt}%` : (d.laeuft ? "3%" : "0");
    $("#e-lang-abbrechen").hidden = !d.laeuft;
    $("#e-lang-neu-laden").hidden = !!d.laeuft;
    $("#e-lang-neu-laden").textContent = eigenerFehler ? "Erneut versuchen" : "Jetzt laden";
  }
  const n = a.offen + a.fertig;
  const stufe = $("#e-lang-stufe").value;
  const geschaetzt = (LANG_SEK[a.modell] || {})[stufe] || 3;
  const je = a.sek_pro_bild || geschaetzt;
  const teile = [];
  if (!a.vorhanden && !d.laeuft) teile.push("Das Modell wird beim Einschalten einmalig in den Datenordner geladen, danach geht alles offline.");
  if (a.fertig) teile.push(`${bilderText(a.fertig)} ${a.fertig === 1 ? "hat" : "haben"} eine ausführliche Beschreibung.`);
  if (a.offen) teile.push(`Für ${a.offen === 1 ? "das übrige Bild" : `die übrigen ${bilderText(a.offen)}`} braucht es etwa ${dauerText(a.offen * je)}`
    + (a.sek_pro_bild ? ` (gemessen: ${je.toLocaleString("de", { maximumFractionDigits: 1 })} s je Bild).` : ` mit der Grafikkarte (Schätzung, ohne Grafikkarte etwa 8-mal so lange).`));
  else if (!n) teile.push(`Richtwert: 10.000 Bilder brauchen mit der Grafikkarte etwa ${dauerText(10000 * geschaetzt)}.`);
  teile.push("Läuft nach der normalen Analyse, lässt sich jederzeit anhalten und später fortsetzen.");
  $("#e-lang-info").textContent = teile.join(" ");
  $("#e-lang-alle").hidden = !a.vorhanden || !a.fertig;
}
async function langSpeichern() {
  try {
    grundlagenSetzen(await einstSenden({ beschreibung: { ausfuehrlich: {
      aktiv: $("#e-lang").checked, modell: $("#e-lang-modell").value, stufe: $("#e-lang-stufe").value } } }));
    $("#e-lang-box").hidden = !$("#e-lang").checked;
    status();
    modelleZeigen();
  } catch (e) { langFelder(); toast(e.message, true); }  // nicht gespeichert: Schalter zurück
}
// Rechner schonen: gleich speichern, damit es auch im laufenden Indexlauf sofort greift
async function drosselSpeichern() {
  $("#e-drossel-box").hidden = !$("#e-drossel").checked;
  try {
    grundlagenSetzen(await einstSenden({ drosselung: {
      aktiv: $("#e-drossel").checked, stufe: $("#e-drossel-stufe").value } }));
  } catch (e) { drosselFelder(); toast(e.message, true); }
}
$("#e-drossel").onchange = drosselSpeichern;
$("#e-drossel-stufe").onchange = drosselSpeichern;
// Gleich speichern: das Modell soll erst geladen werden, wenn man es hier auswählt
$("#e-lang").onchange = langSpeichern;
$("#e-lang-modell").onchange = langSpeichern;
$("#e-lang-stufe").onchange = langSpeichern;
$("#e-lang-abbrechen").onclick = async () => { try { await api("/api/ausfuehrlich/abbrechen", { method: "POST" }); status(); } catch (e) { toast(e.message, true); } };
$("#e-lang-neu-laden").onclick = async () => { try { await api("/api/ausfuehrlich/download", { method: "POST" }); status(); } catch (e) { toast(e.message, true); } };
$("#e-lang-alle").onclick = async () => {
  const w = await frage("Beschreibungen neu erzeugen",
    `<p>Alle ausführlichen Beschreibungen werden mit den aktuellen Einstellungen neu erzeugt. Das dauert wieder so lange wie beim ersten Mal.
     Bildinhalt, Gesichter, Text und Kategorien bleiben, wie sie sind.</p>`, "Neu erzeugen");
  if (w !== true) return;
  try {
    const r = await api("/api/bilder/neu-beschreiben", { json: { alle: true } });
    toast(r.gestartet ? "Beschreibungen werden neu erzeugt …" : "Vorgemerkt für den nächsten Indexlauf");
    status();
  } catch (e) { toast(e.message, true); }
};

// Umschalt+Klick markiert sonst zusätzlich den Text dazwischen, und Strg+C kopierte dann Text statt der Dateien
["#raster", "#liste"].forEach((s) => $(s).addEventListener("mousedown", (e) => { if (!e.shiftKey || !e.target.closest(".kachel, .eintrag")) return;
  e.preventDefault();
  document.activeElement?.blur();  // sonst bliebe der Cursor im Suchfeld, und Strg+C, Esc und Pfeile gälten ihm
}));
$("#raster").addEventListener("click", (e) => { const k = e.target.closest(".kachel"); if (k) waehle(+k.dataset.id, e); });
$("#raster").addEventListener("dblclick", (e) => { const k = e.target.closest(".kachel"); if (k) { setzeModus("liste"); S.fokus = +k.dataset.id; zeichneErgebnis(); zeigeDetail(S.fokus); scrolleZuFokus(); } });
$("#liste").addEventListener("click", (e) => { const k = e.target.closest(".eintrag"); if (k) waehle(+k.dataset.id, e); });

function scrolleZuFokus() { const el = $(`.eintrag[data-id="${S.fokus}"]`); if (el) el.scrollIntoView({ block: "nearest" }); }

async function kategorieSetzen(ids, kat) {
  try {
    await handNacheinander(() => api("/api/bilder/kategorie", { json: { ids, kategorie: kat } }));
    sortierVorschauVeraltet(ids.length, NEU_EINGEORDNET);
    S.bilder.forEach((b) => { if (ids.includes(b.id)) { b.kategorie = kat || b.kategorie; b.manuell = !!kat; } });
    ids.forEach((id) => (kat ? handMerken(id, { kategorie: kat, manuell: true }) : handSeit.delete(id)));
    zeichneErgebnis();
    if (S.modus === "liste" && S.fokus) zeigeDetail(S.fokus);
    toast(kat ? `${ids.length} Bild(er) → ${kat}` : `${ids.length} Bild(er) wieder automatisch`);
    status();  // Zahlen links gleich anpassen, nicht erst beim nächsten Abfragen
    if (!kat) {
      if (S.bildSuche || S.fotoLaeuft) await bilderNachladen(ids);  // Fotosuche nicht verwerfen, nur die betroffenen Bilder neu laden
      else suchen(false, true);
    }
  } catch (e) { toast(e.message, true); }
}

// Kategorie und Zusatzkategorien einzelner Bilder neu vom Server holen (Treffer der Foto- oder Personensuche
// lassen sich nicht neu abfragen, ohne die Suche zu verwerfen)
async function bilderNachladen(ids) {
  for (const id of ids) {
    if (!S.bilder.some((y) => y.id === id)) continue;
    const hand = handNr, b = await api(`/api/bild/${id}`);
    const werte = { kategorie: b.kategorie_manuell || b.kategorie_auto || "Unklar", manuell: !!b.kategorie_manuell,
      datum: b.datum, stand: b.stand, tags: b.tags || "", ...(b.zusatz ? { zusatz: b.zusatz } : {}) };
    const h = handSeit.get(id);
    if (h && h.nr > hand) Object.assign(werte, h.werte);  // während des Abrufs schon wieder von Hand geändert
    handMerken(id, werte);
    // erst jetzt nachsehen: während des Abrufs kann eine Suche die Liste ersetzt haben
    const x = S.bilder.find((y) => y.id === id);
    if (x) Object.assign(x, werte);
  }
  zeichneErgebnis();
  if (S.modus === "liste" && S.fokus) zeigeDetail(S.fokus);
}
// Mit vielen Kategorien wird die Auswahlleiste zweizeilig: so viel Platz unter Raster und Liste freihalten
new ResizeObserver(() => {
  const h = $("#auswahl-leiste").offsetHeight;
  if (h) document.documentElement.style.setProperty("--leiste", `${h + 26}px`);
}).observe($("#auswahl-leiste"));
$("#auswahl-auto").onclick = () => kategorieSetzen([...S.gewaehlt], null);
$("#auswahl-weg").onclick = () => { S.gewaehlt.clear(); aktualisiereAuswahl(); };
$("#auswahl-kopieren").onclick = () => kopieren();
$("#auswahl-beschreibung").onclick = () => beschreibungInDatei([...S.gewaehlt]);

/* Bildbeschreibungen der markierten Bilder in die Dateien schreiben (wie Sortieren „An Ort und Stelle“) */
async function beschreibungInDatei(ids) {
  if (!ids.length) return;
  try { if (await dateienGesperrt("sortieren")) return; } catch (e) { toast(e.message, true); return; }
  const w = await frage("Beschreibung in die Dateien schreiben",
    `<p>Die Bildbeschreibung von ${ids.length.toLocaleString("de-DE")} Bild(ern) wird in die Metadaten geschrieben
      (XMP, IPTC, EXIF). Windows-Explorer, Lightroom und Google Fotos zeigen sie dann an.</p>
     <div class="optionen">
       <label><input type="radio" name="bd-art" value="einbetten" checked><span><b>In die Bilddatei</b><small>Mit Sicherung (Datei_original), braucht exiftool</small></span></label>
       <label><input type="radio" name="bd-art" value="sidecar"><span><b>Als XMP-Datei daneben</b><small>Das Bild bleibt unverändert</small></span></label>
     </div>
     <select id="bd-text"><option value="beste">Ausführliche Beschreibung, sonst die kurze</option><option value="kurz">Nur die kurze Beschreibung</option></select>
     <label class="schalter"><input type="checkbox" id="bd-ueber"><span></span>Vorhandene Beschreibungen im Bild ersetzen</label>
     <p class="hinweis">Lässt sich unter „Sortieren → Bisherige Läufe“ rückgängig machen.</p>`, "Schreiben");
  if (w !== true) return;
  const einst = { modus: "nur_taggen", umbenennen: false, schlagwoerter: false,
    tags: $("input[name=bd-art]:checked").value, beschreibung: $("#bd-text").value,
    beschreibung_ueberschreiben: $("#bd-ueber").checked };
  try {
    await api("/api/sortieren/ausfuehren", { json: { einstellungen: einst, ids, merken: false } });
    S.sortierNr++;  // eine Statusantwort von vorher hieße „fertig“ und meldete das Ergebnis des vorigen Laufs
    S.sortiertLaeuft = true;
    S.sortierAusAuswahl = true;
    toast("Beschreibungen werden geschrieben …");
  } catch (e) { toast(e.message, true); }
}

/* ------------------------------------------------------------ Alle Metadaten eines Bildes */

const M = { id: null, felder: [], geaendert: new Map(), neu: [], bild: null, schreibbar: false };

async function metadatenZeigen(id, bild) {
  Object.assign(M, { id, felder: [], geaendert: new Map(), neu: [], bild, schreibbar: false, speichert: null, geladen: false });
  $("#meta-titel").textContent = `Metadaten: ${bild.name}`;
  $("#meta-liste").innerHTML = `<div class="hinweis">Wird gelesen …</div>`;
  $("#meta-hinweis").textContent = "";
  $("#meta-neu-name").value = $("#meta-neu-wert").value = "";  // angefangenes Feld gehört zum vorigen Bild
  $("#meta").hidden = false;
  // erst wenn die Felder da sind: vorher Eingetragenes stünde sonst doppelt in der Liste
  $("#meta-neu").hidden = $("#meta-beschreibung").hidden = true;
  metaStand();
  try {
    const r = await api(`/api/bild/${id}/metadaten`);
    if (M.id !== id) return;
    M.felder = r.felder;
    M.schreibbar = r.schreibbar;
    M.geladen = true;
    $("#meta-hinweis").textContent = r.schreibbar ? "" : r.grund;
    $("#meta-neu").hidden = $("#meta-beschreibung").hidden = !r.schreibbar;
    metaZeichnen();
  } catch (e) { if (M.id === id) $("#meta-liste").innerHTML = `<div class="hinweis">${esc(e.message)}</div>`; }
}

function metaWert(f) { return M.geaendert.has(f.schluessel) ? M.geaendert.get(f.schluessel) : f.wert; }

function metaZeichnen() {
  if (!M.geladen) return;  // „Wird gelesen …“ oder die Fehlermeldung stehen lassen
  const q = $("#meta-filter").value.trim().toLowerCase();
  const nur = $("#meta-nur-schreibbar").checked;
  const alle = [...M.neu, ...M.felder];
  const zeigen = alle.filter((f) => (!nur || f.schreibbar)
    && (!q || `${f.schluessel} ${f.gruppe} ${metaWert(f)}`.toLowerCase().includes(q)));
  const gruppen = new Map();
  // Wichtiges zuerst: Beschreibungen/Schlagwörter (XMP, IPTC), Aufnahmedaten (EXIF), Dateiangaben zuletzt
  const rang = (f) => (f.neu ? 0 : { XMP: 1, IPTC: 2, EXIF: 3, File: 8, Composite: 9 }[f.gruppe] ?? 5);
  zeigen.sort((a, b) => rang(a) - rang(b));
  zeigen.forEach((f) => { const g = f.neu ? "Neu" : `${f.gruppe}${f.bereich !== f.gruppe ? " · " + f.bereich : ""}`; if (!gruppen.has(g)) gruppen.set(g, []); gruppen.get(g).push(f); });
  $("#meta-liste").innerHTML = zeigen.length ? [...gruppen].map(([g, fs]) => `<h4>${esc(g)}</h4>` + fs.map((f) => {
    const i = alle.indexOf(f), wert = metaWert(f);
    // Mehrzeiliges immer im großen Feld: ein einzeiliges verschluckt die Umbrüche
    const zeilen = wert.split("\n").reduce((n, z) => n + Math.max(1, Math.ceil(z.length / 70)), 0), lang = zeilen > 1;
    const feld = f.schreibbar
      ? (lang ? `<textarea data-i="${i}" rows="${Math.min(6, zeilen)}">\n${esc(wert)}</textarea>` : `<input data-i="${i}" value="${esc(wert)}">`)
      : `<span class="meta-fest" title="${f.gruppe === "File" || f.gruppe === "Composite" ? "Dateiangabe bzw. berechnet" : "schreibgeschützt"}">${esc(wert)}</span>`;
    return `<div class="meta-zeile ${M.geaendert.has(f.schluessel) ? "geaendert" : ""}"><label title="${esc(f.schluessel)}${f.liste ? " (Liste, Einträge mit Komma trennen; Eintrag mit eigenem Komma in Anführungszeichen)" : ""}">${esc(f.name)}${f.liste ? " ≡" : ""}</label>${feld}</div>`;
  }).join("")).join("") : `<div class="hinweis">Keine passenden Felder.</div>`;
  $$("#meta-liste [data-i]").forEach((el) => el.addEventListener("input", () => {
    const f = alle[+el.dataset.i];
    // unverändert, oder ein neues Feld wieder geleert: nichts zu speichern
    if (f.neu ? !el.value.trim() : el.value === f.wert) M.geaendert.delete(f.schluessel); else M.geaendert.set(f.schluessel, el.value);
    el.closest(".meta-zeile").classList.toggle("geaendert", M.geaendert.has(f.schluessel));
    metaStand();
  }));
}

// Einträge einer Liste; "Berlin, Mitte" in Anführungszeichen ist einer (wie _liste_teile im Server)
function metaListe(text) {
  return [...text.matchAll(/\s*(?:"((?:[^"]|"")*)"\s*(?=,|$)|([^,]*))(?:,|$)/g)]
    .map((m) => (m[1] !== undefined ? m[1].replace(/""/g, '"') : m[2]).trim()).filter(Boolean);
}

// Unten eingetragenes Feld, das noch nicht mit „Hinzufügen“ übernommen ist
function metaAngefangen() { return !!($("#meta-neu-name").value.trim() && $("#meta-neu-wert").value.trim()); }

function metaStand() {
  const n = M.geaendert.size + (metaAngefangen() ? 1 : 0);
  $("#meta-speichern").disabled = !n;
  $("#meta-speichern").textContent = n ? `Speichern (${n})` : "Speichern";
}

// Schlagwort-Felder mit mehreren Einträgen (wie LISTEN_NAMEN im Server); in EXIF (XPKeywords) ist es ein einziger Text
function metaIstListe(bereich, name) {
  return /^(XMP|IPTC)/i.test(bereich) && !/^XMP-pdf$/i.test(bereich)
    && /^(Subject|Keywords|SupplementalCategories|HierarchicalSubject|WeightedFlatSubject|TagsList|LastKeyword(XMP|IPTC)|CatalogSets|PersonInImage)$/i.test(name);
}

function metaFeldSetzen(schluessel, wert) {
  let f = [...M.neu, ...M.felder].find((x) => x.schluessel.toLowerCase() === schluessel.toLowerCase());
  if (!f) {
    const [bereich, name] = schluessel.split(":");
    f = { schluessel, gruppe: "Neu", bereich, name: schluessel, wert: "", liste: metaIstListe(bereich, name), schreibbar: true, neu: true };
    M.neu.push(f);
  }
  M.geaendert.set(f.schluessel, wert);
}

$("#meta-beschreibung").onclick = () => {
  const b = M.bild || {};
  const text = b.beschreibung_lang || b.beschreibung;
  if (!text) { toast("Für dieses Bild gibt es noch keine Beschreibung.", true); return; }
  const endung = (b.name.match(/\.[^.]+$/) || [""])[0].toLowerCase();
  const felder = [".jpg", ".jpeg", ".jfif", ".jpe", ".tif", ".tiff"].includes(endung)
    ? ["XMP-dc:Description", "IPTC:Caption-Abstract", "IFD0:ImageDescription", "IFD0:XPComment"]
    : endung === ".gif" ? ["XMP-dc:Description"] : ["XMP-dc:Description", "IFD0:ImageDescription"];
  felder.forEach((s) => metaFeldSetzen(s, text));
  $("#meta-filter").value = "";
  metaZeichnen();
  metaStand();
  toast("Eingetragen. Mit „Speichern“ in die Datei schreiben.");
};

function metaNeuDazu() {
  const name = $("#meta-neu-name").value.trim(), wert = $("#meta-neu-wert").value;
  if (!/^[A-Za-z0-9-]+:[A-Za-z0-9_-]+$/.test(name)) { toast("Feldname bitte als Bereich:Name, z. B. XMP-dc:Title", true); return false; }
  const da = [...M.neu, ...M.felder].some((x) => x.schluessel.toLowerCase() === name.toLowerCase());
  if (!da && !wert.trim()) { toast("Bitte auch einen Wert eintragen.", true); return false; }
  $("#meta-filter").value = "";  // sonst bliebe das neue Feld ausgeblendet
  metaFeldSetzen(name, wert);
  $("#meta-neu-name").value = $("#meta-neu-wert").value = "";
  metaZeichnen();
  metaStand();
  return true;
}
$("#meta-neu-dazu").onclick = metaNeuDazu;

$("#meta-speichern").onclick = async () => {
  if (metaAngefangen() && !metaNeuDazu()) return;  // ausgefüllt, aber „Hinzufügen“ vergessen: mitspeichern
  const alle = [...M.neu, ...M.felder];
  const aenderungen = [...M.geaendert].map(([schluessel, wert]) => ({ schluessel, wert, liste: !!(alle.find((f) => f.schluessel === schluessel) || {}).liste }));
  const loeschen = aenderungen.filter((a) => !a.wert.trim()).length;
  if (loeschen && !(await frage("Felder löschen?", `${loeschen} Feld(er) sind leer und werden aus der Datei gelöscht.`, "Speichern"))) return;
  $("#meta-speichern").disabled = true;
  const id = M.id;
  M.speichert = new Map(M.geaendert);  // was gerade unterwegs ist; Eingaben währenddessen bleiben offen
  const fertig = (a) => { if (M.geaendert.get(a.schluessel) === a.wert) M.geaendert.delete(a.schluessel); };
  try {
    const r = await api(`/api/bild/${id}/metadaten`, { json: { aenderungen } });
    if (M.id !== id) {  // inzwischen geschlossen oder ein anderes Bild offen: dessen Felder nicht überschreiben
      toast(r.gespeichert && !r.warnungen.length ? "Metadaten gespeichert." : r.warnungen.join("; "), !!r.warnungen.length);
      if (r.gespeichert) { ladeFilter().catch(() => {}); await bilderNachladen([id]); }
      return;
    }
    M.speichert = null;
    M.felder = r.felder;
    if (r.gespeichert && !r.warnungen.length) aenderungen.forEach(fertig);
    else {
      // exiftool hat (einige) Werte abgelehnt, z. B. ein ungültiges Datum: diese Eingaben stehen lassen,
      // damit man sie korrigieren kann, statt dass sie still verschwinden
      const norm = (w, liste) => { const t = String(w ?? "").split(/\r?\n/).join(" ").trim();
        return liste ? JSON.stringify(metaListe(t)) : t; };
      const ist = new Map(r.felder.map((f) => [f.schluessel.toLowerCase(), f.wert]));
      aenderungen.forEach((a) => { if (norm(ist.get(a.schluessel.toLowerCase()), a.liste) === norm(a.wert, a.liste)) fertig(a); });
    }
    // Neues Feld ist jetzt in der Datei: nur noch dort zeigen. Eine Eingabe während des Speicherns wandert mit
    M.neu = M.neu.filter((f) => {
      if (!M.geaendert.has(f.schluessel)) return false;
      const da = M.felder.find((x) => x.schluessel.toLowerCase() === f.schluessel.toLowerCase());
      if (!da) return true;
      const wert = M.geaendert.get(f.schluessel);
      M.geaendert.delete(f.schluessel);
      if (wert !== da.wert) M.geaendert.set(da.schluessel, wert);
      return false;
    });
    metaZeichnen();
    metaStand();
    toast(r.gespeichert ? "Gespeichert. Rückgängig unter „Sortieren → Bisherige Läufe“." + (r.warnungen.length ? ` Hinweis: ${r.warnungen.join("; ")}` : "")
      : r.warnungen.join("; "), !!r.warnungen.length);
    if (r.gespeichert) {  // Datum, Kamera, Ort oder Kategorie können jetzt anders sein: Liste, Filter und Details nachführen
      ladeFilter().catch(() => {});
      await bilderNachladen([id]);
    }
  } catch (e) { if (M.id === id) M.speichert = null; toast(e.message, true); metaStand(); }
};

async function metaSchliessen() {
  // was gerade gespeichert wird, geht beim Schließen nicht verloren: danach nicht fragen
  const offen = metaAngefangen() || [...M.geaendert].some(([k, w]) => !M.speichert || M.speichert.get(k) !== w);
  if (offen && !(await frage("Änderungen verwerfen?", "Die geänderten Felder sind noch nicht gespeichert.", "Verwerfen"))) return;
  M.id = null;
  $("#meta").hidden = true;
}
["#meta-neu-name", "#meta-neu-wert"].forEach((s) => $(s).addEventListener("keydown", (e) => { if (e.key === "Enter") $("#meta-neu-dazu").click(); }));
["#meta-neu-name", "#meta-neu-wert"].forEach((s) => $(s).addEventListener("input", metaStand));
$("#meta-zu").onclick = metaSchliessen;
$("#meta-verwerfen").onclick = () => { M.geaendert.clear(); M.neu = []; $("#meta-neu-name").value = $("#meta-neu-wert").value = ""; metaZeichnen(); metaStand(); };
$("#meta-filter").addEventListener("input", metaZeichnen);
$("#meta-nur-schreibbar").addEventListener("change", metaZeichnen);

async function kopieren(nur) {
  // ohne Auswahl das Bild, dessen Details zu sehen sind; im Raster ist dann keins erkennbar gemeint
  const ids = nur || (S.gewaehlt.size ? [...S.gewaehlt] : (S.modus === "liste" && S.fokus ? [S.fokus] : []));
  if (!ids.length) { if (S.bilder.length) toast("Erst Bilder markieren, dann kopieren."); return; }
  try {
    const r = await api("/api/bilder/kopieren", { json: { ids } });
    toast(`${r.kopiert.toLocaleString("de")} Datei(en) kopiert. Im Explorer mit Strg+V einfügen.`
      + (r.fehlen ? ` ${anzahlText(r.fehlen, "Datei ist", "Dateien sind")} nicht mehr da.` : "")
      + (r.zuviel ? ` Mehr als ${(5000).toLocaleString("de")} auf einmal gehen nicht, ${r.zuviel.toLocaleString("de")} fehlen.` : ""), !!(r.fehlen || r.zuviel));
  } catch (e) { toast(e.message, true); }
}

let detailNr = 0;
async function zeigeDetail(id) {
  const d = $("#detail"), nr = ++detailNr;
  try {
    const b = await api(`/api/bild/${id}`);
    // auch beim selben Bild zählt nur die letzte Anfrage: schnell umgewählt, stand sonst wieder die alte Kategorie da
    if (S.fokus !== id || nr !== detailNr) return;
    // anderes Bild: oben anfangen, sonst sähe man nur dessen Text. Dasselbe Bild (z. B. neue Kategorie): Stelle halten
    if (d.dataset.bild !== String(id)) d.scrollTop = 0;
    d.dataset.bild = id;
    const kat = b.kategorie_manuell || b.kategorie_auto || "Unklar";
    const boxen = (b.gesichter || []).map((g) =>
      `<div class="box" data-g="${g.id}" style="left:${g.x * 100}%;top:${g.y * 100}%;width:${g.w * 100}%;height:${g.h * 100}%">${g.name ? `<span>${esc(g.name)}</span>` : ""}</div>`).join("");
    d.innerHTML = `
      <div class="detail-bild"><div style="position:relative;display:inline-block;max-width:100%" id="bildrahmen">
        <img id="detail-img" src="/api/ansicht/${id}?kante=1600&v=${b.stand}" alt="">${boxen}</div></div>
      <div class="detail-info">
        <div class="zeile zwischen"><h3>${esc(b.name)}</h3>
          <div class="zeile"><button class="knopf leicht" id="d-aehnlich">Ähnliche</button><button class="knopf leicht" id="d-explorer">Im Explorer</button><button class="knopf leicht" id="d-meta" title="Alle Metadaten der Datei anzeigen und bearbeiten">Metadaten</button><button class="knopf" id="d-kopieren">Kopieren</button></div></div>
        <div class="kat-knoepfe">${S.kategorien.map((k) => `<button class="kat-knopf ${k === kat ? "aktiv" : ""}" data-kat="${esc(k)}" style="${k === kat ? `background:${farbe(k)}` : `border-color:${farbe(k)}`}">${esc(k)}</button>`).join("")}
          ${b.kategorie_manuell ? `<button class="kat-knopf" data-kat="">↺ automatisch</button>` : ""}</div>
        ${S.zusatz.length ? `<div class="kat-knoepfe">${S.zusatz.map((k) => {
          const an = (b.zusatz || []).includes(k);
          return `<button class="kat-knopf zusatz ${an ? "aktiv" : ""}" data-zusatz="${esc(k)}" data-an="${an ? 0 : 1}"
            title="${k in (b.zusatz_hand || {}) ? "von Hand gesetzt" : "automatisch"}"
            style="${an ? `background:${farbe(k)}` : `border-color:${farbe(k)}`}">${an ? "✓ " : "+ "}${esc(k)}</button>`;
        }).join("")}${Object.keys(b.zusatz_hand || {}).some((k) => S.zusatz.includes(k)) ? `<button class="kat-knopf" id="d-zusatz-auto" title="Zusatzkategorien dieses Bildes wieder automatisch vergeben">↺ automatisch</button>` : ""}</div>` : ""}
        ${b.beschreibung ? `<div>${esc(b.beschreibung)}</div>` : ""}
        ${b.beschreibung_lang ? `<div class="lang-beschreibung" title="${esc(b.beschreibung_lang_en || "")}"><span class="hinweis">Ausführliche Beschreibung</span>${esc(b.beschreibung_lang)}</div>` : ""}
        ${b.tags ? `<div class="tags">${b.tags.split(",").map((t) => `<span class="tag">${esc(t.trim())}</span>`).join("")}</div>` : ""}
        <dl class="meta">
          <dt>Aufgenommen</dt><dd>${esc(datumText(b.datum))} <span class="hinweis">${datumQuelle(b.datum_quelle)}</span></dd>
          <dt>Kamera</dt><dd>${esc(kameraText(b))}</dd>
          ${b.gps_lat != null ? `<dt>Ort</dt><dd>${b.ort_stadt ? `<span class="ort-link" id="d-ort" title="Alle Fotos aus ${esc(b.ort_stadt)}">${esc(b.ort || b.ort_stadt)}</span><br>` : (b.ort ? esc(b.ort) + "<br>" : "")}<span class="hinweis">${b.gps_lat.toFixed(5)}, ${b.gps_lon.toFixed(5)}</span> · <span class="ort-link" id="d-karte">auf der Karte</span></dd>` : ""}
          <dt>Größe</dt><dd>${b.breite || "?"} × ${b.hoehe || "?"} · ${groesseText(b.groesse)}</dd>
          <dt>Personen</dt><dd>${(b.gesichter || []).length ? b.gesichter.map((g) => esc(g.name || "unbenannt")).join(", ") : "keine erkannt"}</dd>
          <dt>Einordnung</dt><dd>${esc(b.gruende || "–")}</dd>
          <dt>Pfad</dt><dd>${esc(b.pfad)}</dd>
        </dl>
        ${b.gps_lat != null && S.einst.karte && S.einst.karte.detail ? `<div class="mini-karte" id="mini-karte"></div>` : ""}
        ${b.ocr_text ? `<div><div class="hinweis">Erkannter Text</div><div class="ocr">${esc(b.ocr_text)}</div></div>` : ""}
      </div>`;
    if (window.miniKarteZeigen) window.miniKarteZeigen($("#mini-karte"), b.gps_lat, b.gps_lon, id);
    if ($("#d-karte")) $("#d-karte").onclick = () => window.karteZeigen(b.gps_lat, b.gps_lon, id);
    if ($("#d-ort")) $("#d-ort").onclick = () => ortFilter("ort:" + b.ort_stadt);
    $("#detail-img").onerror = (ev) => {  // Datei gelöscht, umbenannt oder Laufwerk ab: gespeicherte Vorschau zeigen
      const img = ev.target;
      img.onerror = img.onclick = null;
      img.style.cursor = "default";
      img.src = `/api/vorschau/${id}?v=${b.stand}`;
      $(".detail-info", d).insertAdjacentHTML("afterbegin", `<div class="detail-fehlt">Die Datei ist nicht mehr da oder nicht lesbar. Zu sehen ist nur die gespeicherte Vorschau.</div>`);
    };
    $("#detail-img").onclick = (ev) => {
      // das schon geladene Bild sofort zeigen, das scharfe folgt: bei großen Fotos und RAW blieb es sonst sekundenlang schwarz
      const gross = $("#vollbild-img"), scharf = new Image(), vorerst = ev.target.src;
      vollbildZeigen(vorerst);
      scharf.onload = () => { if (gross.src === vorerst) gross.src = scharf.src; };
      scharf.src = `/api/ansicht/${id}?kante=3000&v=${b.stand}`;
    };
    // noch nicht analysiert: nur Bescheid sagen, die Suche und Auswahl nicht verwerfen
    $("#d-aehnlich").onclick = () => (b.aehnlich_moeglich ? aehnlicheZeigen(id, b.name)
      : toast("Dieses Bild ist noch nicht analysiert. Ähnliche Bilder gibt es erst nach dem Indexlauf.", true));
    $("#d-meta").onclick = () => metadatenZeigen(id, b);
    $("#d-explorer").onclick = () => api(`/api/bilder/${id}/explorer`, { method: "POST" }).catch((e) => toast(e.message, true));
    $("#d-kopieren").onclick = () => kopieren([id]);  // nur dieses Bild, die Auswahl in der Liste bleibt
    $$(".detail-info .kat-knopf[data-kat]").forEach((k) => k.onclick = () => kategorieSetzen([id], k.dataset.kat || null));
    $$(".detail-info .kat-knopf[data-zusatz]").forEach((k) => k.onclick = () => zusatzSetzen([id], k.dataset.zusatz, k.dataset.an === "1"));
    if ($("#d-zusatz-auto")) $("#d-zusatz-auto").onclick = () => zusatzAutomatisch(id, Object.keys(b.zusatz_hand).filter((k) => S.zusatz.includes(k)));
  } catch (e) { if (S.fokus === id && nr === detailNr) d.innerHTML = `<div class="leer">${esc(e.message)}</div>`; }
}

function aehnlicheZeigen(id, name) {
  $("#q").value = "";  // „Ähnliche“ beachtet keinen Suchtext
  S.aehnlich = id;
  chip("#f-aehnlich-chip", `Ähnlich wie ${name}`, "Filter entfernen", () => { S.aehnlich = null; $("#f-aehnlich-chip").hidden = true; suchen(); });
  zeige("suche");
  suchen();
}

// Die Ortsauswahl enthält nur die häufigsten Orte: einen selteneren ergänzen, sonst tat der Klick auf den Ort nichts
function seltenerOrt(wert) {
  if ([...$("#f-ort").options].some((o) => o.value === wert)) return;
  $("#f-ort").add(new Option(wert.replace(/^ort:/, ""), wert));
  S.ortSelten = wert;
}

async function ortFilter(wert) {
  await ladeFilter().catch(() => {});
  seltenerOrt(wert);
  // „Alle Fotos aus …“: Person, „Ähnlich wie“, Kategorie, Jahr usw. gelten nicht, sonst fehlen Fotos des Orts
  alleFilterLeeren();
  $("#f-ort").value = wert;
  $("#q").value = "";
  zeige("suche");
  suchen();
}

function bereichEntfernen() { S.bereich = null; $("#f-bereich-chip").hidden = true; }

// Von der Karte: Fotos in einem Rechteck (süd,west,nord,ost) zeigen, mit den Filtern der Karte
window.bereichFilter = (bereich, text, filter = {}) => {
  S.bereich = bereich;
  chip("#f-bereich-chip", `⌖ ${text}`, "Filter entfernen", () => { bereichEntfernen(); suchen(); });
  $("#q").value = "";
  $("#f-thema").value = $("#f-kamera").value = $("#f-ort").value = "";
  $("#f-kategorie").value = filter.kategorie || "";
  $("#f-jahr").value = filter.jahr || "";
  S.person = S.aehnlich = null;
  $("#f-person-chip").hidden = $("#f-aehnlich-chip").hidden = true;
  zeige("suche");
  suchen();
};

function personFilter(id, name) {
  // „Alle Bilder dieser Person“ (Zahl in der Personen-Ansicht): ein alter Suchtext, Jahr, Kategorie, Ort usw.
  // ergäben sonst weniger Treffer als angezeigt, oft 0
  $("#q").value = "";
  alleFilterLeeren();
  S.person = id;
  personChip(name);
  zeige("suche");
  suchen().then(async () => {
    if (S.person !== id || S.gesamt || !$("#ansicht-suche").classList.contains("aktiv")) return;
    // keine Treffer: die Gruppe gibt es nicht mehr (in einem anderen Fenster zusammengeführt, neu gruppiert)
    await personNochDa();
    if (S.person === id) return;
    toast("Diese Gruppe gibt es nicht mehr, die Personen wurden inzwischen neu gruppiert.", true);
    zeige("personen");
    suchen();  // die Suche dahinter nicht leer stehen lassen
  }).catch(() => {});
}
// Der Indexlauf gruppiert Gesichter neu: gibt es die gefilterte (unbenannte) Gruppe nicht mehr, bliebe die Suche ohne Grund leer
async function personNochDa() {
  const id = S.person;
  if (!id) return;
  const { personen } = await api("/api/personen");
  if (S.person !== id || personen.some((x) => x.id === id)) return;
  S.person = null;
  $("#f-person-chip").hidden = true;
}
function personChip(name) {
  S.personName = name || "";
  chip("#f-person-chip", `Person: ${name || "unbenannt"}`, "Filter entfernen", () => { S.person = null; $("#f-person-chip").hidden = true; suchen(); });
}

function setzeModus(m) {
  if (m === "liste" && S.modus !== "liste") S.fokusRaster = S.fokus;  // beim Zurückwechseln: weitergeblättert?
  S.modus = m;
  localStorage.setItem("modus", m);
  $("#ergebnis").className = "ergebnis " + m;
  $$("#ansicht-umschalter button").forEach((b) => b.classList.toggle("aktiv", b.dataset.modus === m));
}
$$("#ansicht-umschalter button").forEach((b) => b.onclick = () => {
  if (S.modus === b.dataset.modus) return;
  setzeModus(b.dataset.modus);
  zeichneErgebnis();
  if (S.modus === "liste") {
    if (S.fokus) zeigeDetail(S.fokus);
    scrolleZuFokus();
  } else if (S.fokus !== S.fokusRaster) {  // in der Liste weitergeblättert: das Bild auch hier zeigen
    $(`.kachel[data-id="${S.fokus}"]`)?.scrollIntoView({ block: "nearest" });
  }
});

// Wer bei „Ähnlich wie …“ etwas eintippt, will danach suchen: der Ähnlich-Filter würde den Text sonst still übergehen
function aehnlichBeiText() { if (S.aehnlich && $("#q").value.trim()) { S.aehnlich = null; $("#f-aehnlich-chip").hidden = true; } }
$("#q").addEventListener("input", () => { tippAus(); tipp = setTimeout(() => { tipp = 0; aehnlichBeiText(); suchen(); }, 350); });
$("#q").addEventListener("keydown", (e) => { if (e.key === "Enter") { tippAus(); aehnlichBeiText(); suchen(); } });
["#art", "#f-kategorie", "#f-thema", "#f-jahr", "#f-kamera", "#f-ort", "#f-sort"].forEach((s) => $(s).addEventListener("change", () => filterGeaendert()));
function kachelGroesse() { document.documentElement.style.setProperty("--kachel", $("#groesse").value + "px"); }
$("#groesse").value = localStorage.getItem("kachel") || 180;  // gewählte Größe über den Neustart behalten
kachelGroesse();
$("#groesse").addEventListener("input", (e) => { localStorage.setItem("kachel", e.target.value); kachelGroesse(); });

$("#bild-suche").addEventListener("change", async (e) => {
  const f = e.target.files[0];
  if (!f) return;
  toast("Suche ähnliche Bilder …");
  try {
    const r = await fotoSuche({ pfad: "/api/suche-mit-bild", datei: f, text: `Ähnlich wie ${f.name}` });
    if (r) toast(`${anzahlText(r.gesamt, "ähnliches Bild", "ähnliche Bilder")} gefunden${aktiveFilter().length ? " (mit den gewählten Filtern)" : ""}`);
  } catch (err) { fotoSucheGescheitert(); toast(err.message, true); }
  e.target.value = "";
});

function pfeilZu(i, ev) {
  const id = S.bilder[i].id;
  waehle(id, ev);
  // im gezeigten Teil suchen: das Raster behält seinen Inhalt, in der Liste liefe das markierte Bild sonst aus dem Blick
  $(`${S.modus === "raster" ? ".kachel" : ".eintrag"}[data-id="${id}"]`)?.scrollIntoView({ block: "nearest" });
}


// Tab bleibt im offenen Fenster: sonst wanderte der Fokus zu den Knöpfen dahinter, und die Leertaste drückte sie
document.addEventListener("keydown", (e) => {
  if (e.key !== "Tab") return;
  const fenster = ["#vollbild", "#dialog", "#meta"].map((s) => $(s)).find((f) => !f.hidden);
  if (!fenster) return;
  const ziele = $$("button, input, select, textarea, a[href]", fenster).filter((x) => !x.disabled && x.offsetParent);
  if (!ziele.length) { e.preventDefault(); return; }
  const i = ziele.indexOf(document.activeElement);
  if (i > 0 && i < ziele.length - 1) return;
  if (i === 0 && !e.shiftKey && ziele.length > 1) return;
  if (i === ziele.length - 1 && i > 0 && e.shiftKey) return;
  e.preventDefault();
  ziele[e.shiftKey ? ziele.length - 1 : 0].focus();
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    if (!$("#vollbild").hidden) { $("#vollbild").hidden = true; return; }
    if (!$("#dialog").hidden) { $("#dialog-nein").click(); return; }
    if (!$("#meta").hidden) { metaSchliessen(); return; }
    if ($("#ansicht-karte").classList.contains("aktiv")) { window.karteAbbrechen?.(); return; }
  }
  // markierte Gesichter abwählen, wie in der Suche die Bilder. In einem Feld gehört Esc dem Feld.
  if (e.key === "Escape" && PD.wahl.size && !PD.laeuft && $("#ansicht-personen").classList.contains("aktiv")
    && !document.activeElement.matches("input:not([type=checkbox]), select")) { PD.wahl.clear(); PD.spanne = []; pdAuswahlZeigen(); return; }
  if (!$("#ansicht-suche").classList.contains("aktiv")) return;
  if (!$("#vollbild").hidden || !$("#dialog").hidden || !$("#meta").hidden) return;  // nichts darunter verändern
  const feld = document.activeElement;
  if (["INPUT", "SELECT", "TEXTAREA"].includes(feld.tagName)) {
    // Nach der Wahl eines Filters oder der Vorschaugröße bleibt der Fokus dort. Mit Strg+A, Strg+C sind trotzdem die
    // Bilder gemeint (sonst markierte Strg+A den Text der ganzen Seite). Pfeiltasten gehören weiter dem Feld.
    const regler = feld.type === "range", strg = (e.ctrlKey || e.metaKey) && ["a", "c"].includes(e.key.toLowerCase());
    if (!(strg && (regler || feld.tagName === "SELECT")) && !(regler && e.key === "Escape")) return;
    feld.blur();
  }
  if (e.key === "Escape" && S.gewaehlt.size) { S.gewaehlt.clear(); aktualisiereAuswahl(); return; }  // wie ✕ in der Auswahlleiste
  // markierten Text (Pfad, erkannter Text ...) normal kopieren statt der Bilddateien
  const textMarkiert = String(window.getSelection() || "").trim() !== "";
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "c" && !textMarkiert) { e.preventDefault(); kopieren(); }
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "a") {
    e.preventDefault();
    S.bilder.forEach((b) => S.gewaehlt.add(b.id));
    S.spanne = [];
    aktualisiereAuswahl();
    if (S.bilder.length < S.gesamt) toast(`Markiert sind die ${S.bilder.length.toLocaleString("de")} geladenen von ${S.gesamt.toLocaleString("de")} Treffern. Für mehr erst unten „Weitere laden“.`);
  }
  if (["ArrowDown", "ArrowUp", "ArrowLeft", "ArrowRight"].includes(e.key) && S.bilder.length) {
    e.preventDefault();
    const ids = S.bilder.map((b) => b.id);
    let i = Math.max(0, ids.indexOf(S.fokus));
    const spalten = S.modus === "raster" ? Math.max(1, Math.round($("#raster").clientWidth / ($(".kachel")?.offsetWidth + 8 || 190))) : 1;
    const schritt = { ArrowDown: spalten, ArrowUp: -spalten, ArrowRight: 1, ArrowLeft: -1 }[e.key];
    // im Raster ist ohne Auswahl kein Bild hervorgehoben: der erste Druck markiert es, statt es zu überspringen
    if (S.modus !== "raster" || S.gewaehlt.size) {
      // am Ende der geladenen Bilder: die nächsten holen und dort weitermachen
      if (i + schritt >= ids.length && ids.length < S.gesamt && !S.bildSuche) {
        if (S.laedt) return;  // Taste gedrückt gehalten
        S.laedt = true;
        const fokus = S.fokus;
        suchen(true).then(() => {
          S.laedt = false;
          if (S.fokus === fokus && S.bilder.length > ids.length) pfeilZu(Math.min(S.bilder.length - 1, i + schritt), e);
        });
        return;
      }
      // hoch in der ersten und runter in der letzten Reihe: stehen bleiben statt in eine andere Spalte zu springen
      const reihe = (x) => Math.floor(x / spalten);
      if (i + schritt >= 0 && (i + schritt < ids.length || reihe(i) < reihe(ids.length - 1))) i = Math.min(ids.length - 1, i + schritt);
    }
    pfeilZu(i, e);
  }
  // nicht, wenn die Eingabetaste gerade einen Knopf (z. B. „Kopieren“ in der Auswahlleiste) drückt
  if (e.key === "Enter" && S.fokus && S.modus === "raster" && !document.activeElement.closest("button, a, label")) { setzeModus("liste"); zeichneErgebnis(); zeigeDetail(S.fokus); scrolleZuFokus(); }
});
// Bild groß zeigen. Vom vorigen Bild darf nichts hängen bleiben, auch nicht der Platzhalter „Keine Vorschau“.
function vollbildZeigen(adresse) {
  const img = $("#vollbild-img");
  delete img.dataset.ohneVorschau;
  img.removeAttribute("title");
  img.src = adresse;
  $("#vollbild").hidden = false;
}
$("#vollbild").onclick = () => { $("#vollbild").hidden = true; };
// Eine Datei, die neben die Ablagefläche fällt, würde sonst das Programmfenster durch das Bild ersetzen
["dragover", "drop"].forEach((art) => window.addEventListener(art, (e) => {
  if (!(e.target instanceof Element) || !e.target.closest("#ablage")) e.preventDefault();
}));

/* ------------------------------------------------------------ Themen & Kategorien */

let themenDaten = null;
let themenBasis = null;  // gespeicherter Stand, von dem die Änderungen hier ausgehen
let themenGeaendert = false;  // ungespeicherte Änderungen bleiben beim Wechsel der Ansicht erhalten
const themenInhalt = (d) => JSON.stringify([d.kategorien.map((k) => [k.name, k.farbe || "", !!k.zusatz]),
  d.themen.map((t) => [t.name, t.prompt || "", t.kategorie || ""])]);
function themenUebernehmen(neu) { themenDaten = neu; themenBasis = structuredClone({ kategorien: neu.kategorien, themen: neu.themen }); }
// In einem zweiten Fenster wurde inzwischen etwas anderes gespeichert: übernehmen, was hier nicht geändert ist. Sonst
// machte „Speichern“ hier alles rückgängig, was dort neu angelegt, geändert oder gelöscht wurde.
function themenAbgleichen(jetzt) {
  const zusammen = (hier, vorher, dort, felder, neueVorn) => {
    const finde = (liste, x) => liste.find((y) => y.name === x.name);
    const gleich = (a, b, f) => (a[f] || "") === (b[f] || "");
    const erg = hier.filter((x) => {
      const v = finde(vorher, x);
      return !v || finde(dort, x) || !felder.every((f) => gleich(x, v, f));  // dort gelöscht und hier unverändert: weg
    });
    erg.forEach((x) => {
      const v = finde(vorher, x), d = finde(dort, x);
      if (v && d) felder.forEach((f) => { if (gleich(x, v, f)) x[f] = d[f]; });
    });
    const neu = dort.filter((d) => !finde(vorher, d) && !hier.some((x) => nameNorm(x.name) === nameNorm(d.name)));
    return neueVorn ? [...neu, ...erg] : [...erg, ...neu];
  };
  const dort = structuredClone(jetzt);
  dort.themen.forEach((t) => Object.assign(t, { anzahl: 0, beispiele: [], neu: true }));
  themenDaten.kategorien = zusammen(themenDaten.kategorien, themenBasis.kategorien, dort.kategorien, ["farbe", "zusatz"], false);
  themenDaten.themen = zusammen(themenDaten.themen, themenBasis.themen, dort.themen, ["prompt", "kategorie"], true);
  themenDaten.themen.forEach((t) => { if (!themenDaten.kategorien.some((k) => k.name === t.kategorie)) t.kategorie = ""; });
  themenBasis = structuredClone(jetzt);
}
async function ladeThemen() {
  if (!themenGeaendert || !themenDaten) {
    const stand = themenStand;
    const neu = await api("/api/themen");
    vorschauStandSetzen(neu.vorschau_stand);
    // Nur die Zahlen sind neu (Einordnen fertig): nicht neu zeichnen, sonst klappte ein gerade geöffnetes
    // Auswahlfeld oder die Farbauswahl wieder zu
    if (themenDaten && stand === themenStand && themenInhalt(neu) === themenInhalt(themenDaten)) { themenZahlenZeigen(neu); return; }
    await mausGedrueckt;  // sonst ginge ein Klick verloren, der gerade in ein Feld führt
    if (themenGeaendert && themenDaten) return;  // inzwischen etwas geändert: Eingabe nicht überschreiben
    // inzwischen geändert und schon gespeichert: die Antwort ist von davor, das nächste Speichern machte sonst alles rückgängig
    if (stand !== themenStand) return ladeThemen();
    themenUebernehmen(neu);
  }
  zeichneThemen();
  if (themenGeaendert) await themenZahlen();
}
// Nur Zahlen und Beispiele auffrischen, solange es ungespeicherte Änderungen gibt: sonst blieb ein gespeichertes neues
// Thema bei „0 Bilder“ stehen, wenn man gleich weitertippt. Ein Thema mit geänderter Beschreibung behält seine Zahl.
async function themenZahlen() {
  const neu = await api("/api/themen");
  vorschauStandSetzen(neu.vorschau_stand);
  themenZahlenZeigen(neu);
}
function themenZahlenZeigen(neu) {
  themenDaten.themen.forEach((t, i) => {
    const da = neu.themen.find((x) => x.name === t.name && (x.prompt || "") === (t.prompt || ""));
    if (!da) return;
    Object.assign(t, { anzahl: da.anzahl, beispiele: da.beispiele, offen: da.offen, neu: false });
    // nur die Felder selbst ändern: Fokus, Schreibmarke und offene Auswahl bleiben
    const el = $$("#themen-gitter .thema")[i];
    if (!el) return;
    Object.assign($(".anzahl", el), themaZahl(t));
    $(".bsp", el)?.remove();
    el.insertAdjacentHTML("beforeend", themaBeispiele(t));
  });
}
const themaZahl = (t) => t.neu ? { textContent: "noch nicht gezählt", title: "Wird nach dem Speichern gezählt" }
  : t.offen ? { textContent: "noch nicht gezählt", title: "Das Bildmodell wird noch geladen oder ist nicht verfügbar (siehe Einstellungen)" }
    : { textContent: bilderText(t.anzahl), title: "Bilder zu diesem Thema anzeigen" };
const themaBeispiele = (t) => t.beispiele.length
  ? `<div class="bsp">${t.beispiele.map((id) => `<img loading="lazy" src="${vorschauUrl(id)}" alt="">`).join("")}</div>` : "";
let themenStand = 0;  // zählt Änderungen, damit Eingaben während des Speicherns nicht als gespeichert gelten
function themenAenderung() {
  themenStand++;
  themenGeaendert = true;
  zeigeThemenStand();
}
function zeigeThemenStand() {
  const k = $("#themen-speichern");
  k.textContent = themenGeaendert ? "● Speichern & neu einordnen" : "Speichern & neu einordnen";
  k.title = themenGeaendert ? "Es gibt ungespeicherte Änderungen" : "";
  $("#themen-verwerfen").hidden = !themenGeaendert;
}

// Versehentlich gelöschtes Thema oder Kategorie zurückholen: zurück zum gespeicherten Stand
$("#themen-verwerfen").onclick = async () => {
  try {
    themenUebernehmen(await api("/api/themen"));
    vorschauStandSetzen(themenDaten.vorschau_stand);
    themenStand++;
    themenGeaendert = false;
    // auch halb Eingetipptes: das nächste „Speichern“ nähme es sonst doch noch mit
    $("#neue-kat").value = $("#neues-thema").value = $("#neues-thema-prompt").value = "";
    zeichneThemen();
    toast("Änderungen verworfen");
  } catch (e) { toast(e.message, true); }
};

function zeichneThemen() {
  const kats = themenDaten.kategorien;
  // Auswahlfeld oder Haken mit der Tastatur bedient: der Fokus bleibt dort, obwohl alles neu gezeichnet wird
  const f = document.activeElement, art = f?.closest("#themen-gitter, #kat-liste") && ["kat", "zusatz"].find((a) => a in f.dataset);
  // Ebenso in der Beschreibung eines Themas: nach dem Speichern ist das Einordnen erst fertig, wenn man schon weitertippt
  const beschr = !art && f?.matches("#themen-gitter [data-prompt]") && { nr: f.dataset.prompt, von: f.selectionStart, bis: f.selectionEnd };
  const fokus = art && `#ansicht-themen [data-${art}="${f.dataset[art]}"]`;
  $("#kat-liste").innerHTML = kats.map((k, i) =>
    `<div class="kat-eintrag ${k.zusatz ? "zusatz" : ""}"><input type="color" value="${esc(k.farbe || FARBEN[i % FARBEN.length])}" data-i="${i}"><span>${esc(k.name)}</span>
      <label class="kat-art" title="Zusatzkategorie: schließt andere Kategorien nicht aus, ein Bild kann mehrere davon haben"><input type="checkbox" data-zusatz="${i}" ${k.zusatz ? "checked" : ""}>zusätzlich</label>
      <button data-weg="${i}" title="Kategorie entfernen">✕</button></div>`).join("");
  $$("#kat-liste input[type=color]").forEach((c) => c.oninput = () => { kats[c.dataset.i].farbe = c.value; themenAenderung(); });
  // Farbränder der Themen unten. Nicht alles neu zeichnen: der Klick, der die Farbauswahl schließt, ginge sonst verloren
  $$("#kat-liste input[type=color]").forEach((c) => c.onchange = () => $$("#themen-gitter .thema").forEach((el, i) => {
    el.style.borderLeftColor = farbeAus(kats, themenDaten.themen[i].kategorie);
  }));
  $$("#kat-liste [data-zusatz]").forEach((c) => c.onchange = () => { kats[c.dataset.zusatz].zusatz = c.checked; themenAenderung(); zeichneThemen(); });
  $$("#kat-liste [data-weg]").forEach((b) => b.onclick = async () => {
    const k = kats[+b.dataset.weg], n = (S.katZahlen || {})[k.name] || 0;
    // es zählt der gespeicherte Stand: erst „zusätzlich“ angehakt und dann entfernt, gingen Zuordnungen von Hand ungefragt weg
    if (n && S.kategorien.includes(k.name)) {
      const ok = await frage("Kategorie entfernen?",
        `${n.toLocaleString("de")} Bilder sind gerade in <b>${esc(k.name)}</b>. Nach dem Speichern werden sie neu eingeordnet, `
        + `auch die, die du von Hand hierher gelegt hast.`, "Entfernen");
      if (ok !== true) return;
    }
    // während der Rückfrage können die Themen neu geladen worden sein: dann die Kategorie dort entfernen
    const nr = themenDaten.kategorien.findIndex((x) => x.name === k.name);
    if (nr < 0) return;
    const [weg] = themenDaten.kategorien.splice(nr, 1);
    // Themen, die auf die entfernte Kategorie zeigten, werden wieder reine Schlagwörter (sonst bliebe sie gespeichert)
    // und gemerkt, falls die Kategorie vor dem Speichern wieder angelegt wird
    themenDaten.themen.forEach((t) => { if (t.kategorie === weg.name) { t.kategorie = ""; t.warIn = weg.name; } });
    themenAenderung();
    zeichneThemen();
  });
  const opt = (k, wert) => `<option value="${esc(k.name)}" ${k.name === wert ? "selected" : ""}>${esc(k.name)}</option>`;
  const optionen = (wert) => `<option value="">nur Schlagwort</option>`
    + `<optgroup label="Kategorie">${kats.filter((k) => !k.zusatz).map((k) => opt(k, wert)).join("")}</optgroup>`
    + (kats.some((k) => k.zusatz) ? `<optgroup label="Zusätzlich">${kats.filter((k) => k.zusatz).map((k) => opt(k, wert)).join("")}</optgroup>` : "");
  $("#themen-gitter").innerHTML = themenDaten.themen.map((t, i) =>
    `<div class="thema" style="border-left-color:${farbeAus(kats, t.kategorie)}">
      <div class="kopf"><b>${esc(t.name)}</b><span class="anzahl" data-zeige="${i}" role="button" tabindex="0" title="${themaZahl(t).title}">${themaZahl(t).textContent}</span></div>
      <input value="${esc(t.prompt || "")}" data-prompt="${i}" placeholder="Beschreibung für das Bildmodell">
      <div class="zeile zwischen"><select data-kat="${i}">${optionen(t.kategorie)}</select><button class="loeschen" data-weg="${i}" title="Thema löschen">Löschen</button></div>
      ${themaBeispiele(t)}
    </div>`).join("");
  $$("[data-prompt]").forEach((el) => el.oninput = () => { themenDaten.themen[el.dataset.prompt].prompt = el.value; themenAenderung(); });
  $$("[data-kat]", $("#themen-gitter")).forEach((el) => el.onchange = () => { const t = themenDaten.themen[el.dataset.kat]; t.kategorie = el.value; delete t.warIn; themenAenderung(); zeichneThemen(); });
  $$(".thema [data-weg]").forEach((el) => el.onclick = () => { themenDaten.themen.splice(+el.dataset.weg, 1); themenAenderung(); zeichneThemen(); });
  zeigeThemenStand();
  if (fokus) $(fokus)?.focus({ preventScroll: true });
  const feld = beschr && $(`#themen-gitter [data-prompt="${beschr.nr}"]`);
  if (feld) { feld.focus({ preventScroll: true }); feld.setSelectionRange(beschr.von, beschr.bis); }
  $$("[data-zeige]").forEach((el) => el.onclick = async () => {
    const t = themenDaten.themen[el.dataset.zeige];
    await ladeFilter().catch(() => {});
    // die Zahl gilt für alle Bilder: Person, Jahr, Ort, Kartenbereich usw. weg, sonst passt die Trefferzahl nicht
    alleFilterLeeren();
    $("#q").value = "";
    $("#f-thema").value = t.name;
    if ($("#f-thema").value !== t.name) { $("#q").value = t.name; $("#art").value = "bedeutung"; }  // noch keinem Bild zugeordnet
    zeige("suche"); suchen();
  });
}
// Doppelklick: nach dem ersten Klick rückt der nächste Eintrag unter die Maus. Der zweite Klick löschte ein weiteres
// Thema oder führte Gruppen zusammen, die man noch gar nicht angesehen hat.
document.addEventListener("click", (e) => {
  if (e.detail > 1 && e.target.closest?.(".thema [data-weg], #kat-liste [data-weg], #pv-liste button")) {
    e.preventDefault();
    e.stopPropagation();
  }
}, true);
function farbeAus(kats, name) { const i = kats.findIndex((k) => k.name === name); return i < 0 ? "#2a3042" : (kats[i].farbe || FARBEN[i % FARBEN.length]); }

// Bei sehr vielen Bildern dauert das erste Laden einen Moment, die Eingabefelder stehen aber schon da
function themenDa() {
  if (!themenDaten) toast("Die Themen werden noch geladen. Bitte gleich noch einmal versuchen.", true);
  return !!themenDaten;
}
// Beide liefern false, wenn der eingetippte Name nicht geht
function kategorieHinzufuegen() {
  if (!themenDa()) return false;
  const n = ohneLuecken($("#neue-kat").value);
  if (!n) return true;
  if (n.includes(",")) { toast("Der Name darf kein Komma enthalten.", true); return false; }
  if (n.toLowerCase() === "unklar" || themenDaten.kategorien.some((k) => nameNorm(k.name) === nameNorm(n))) { toast(`Die Kategorie „${n}“ gibt es schon.`, true); return false; }
  // eine Farbe, die noch keine andere Kategorie hat (nach dem Entfernen einer Kategorie gab es sonst zwei gleiche)
  const belegt = themenDaten.kategorien.map((k, i) => k.farbe || FARBEN[i % FARBEN.length]);
  const neu = { name: n, farbe: FARBEN.find((f) => !belegt.includes(f)) || FARBEN[belegt.length % FARBEN.length] };
  if ($("#neue-kat-zusatz").checked) neu.zusatz = true;
  themenDaten.kategorien.push(neu);
  themenDaten.themen.forEach((t) => { if (!t.kategorie && t.warIn === n) t.kategorie = n; });
  $("#neue-kat").value = "";
  $("#neue-kat-zusatz").checked = $("#neue-kat-zusatz").defaultChecked;
  themenAenderung();
  zeichneThemen();
  return true;
}
function themaHinzufuegen() {
  if (!themenDa()) return false;
  const n = ohneLuecken($("#neues-thema").value);
  if (!n) {
    if (!$("#neues-thema-prompt").value.trim()) return true;
    toast("Dem neuen Thema fehlt noch der Name.", true);  // die Beschreibung ginge beim Speichern sonst still verloren
    $("#neues-thema").focus();
    return false;
  }
  // Themen stehen kommagetrennt in den Schlagwörtern eines Bildes: „Auto, Motorrad“ zerfiele in zwei Themen
  if (n.includes(",")) { toast("Der Name darf kein Komma enthalten. Für mehrere Begriffe die Beschreibung nutzen.", true); return false; }
  if (themenDaten.themen.some((t) => nameNorm(t.name) === nameNorm(n))) { toast(`Das Thema „${n}“ gibt es schon.`, true); return false; }
  themenDaten.themen.unshift({ name: n, prompt: $("#neues-thema-prompt").value.trim() || n, kategorie: "", anzahl: 0, beispiele: [], neu: true });
  $("#neues-thema").value = $("#neues-thema-prompt").value = "";
  themenAenderung();
  zeichneThemen();
  return true;
}
$("#kat-neu").onclick = kategorieHinzufuegen;
$("#neue-kat").addEventListener("keydown", (e) => { if (e.key === "Enter") kategorieHinzufuegen(); });
$("#thema-neu").onclick = themaHinzufuegen;
["#neues-thema", "#neues-thema-prompt"].forEach((s) => $(s).addEventListener("keydown", (e) => { if (e.key === "Enter") themaHinzufuegen(); }));
// Kategorien der Arbeitszeit-Regel (Einstellungen), die es nicht als Hauptkategorie gibt: die Regel zählt dann nicht
function arbeitszeitOhneKategorie() {
  const az = S.einst.arbeitszeit || {};
  return az.aktiv === false ? [] : [az.kategorie, az.kategorie_freizeit].filter((k) => k && !S.kategorien.includes(k));
}
$("#themen-speichern").onclick = async () => {
  // Eingetippt, aber „Hinzufügen“ nicht gedrückt: ging beim Speichern still verloren
  if (!kategorieHinzufuegen() || !themaHinzufuegen()) return;
  const vorherOhne = arbeitszeitOhneKategorie();
  const knopf = $("#themen-speichern");
  knopf.disabled = true;  // Doppelklick: nicht zweimal speichern und einordnen
  try {
    const { themen: t, kategorien: k } = await api("/api/einstellungen");
    const anderswo = themenInhalt({ themen: t, kategorien: k }) !== themenInhalt(themenBasis);
    if (anderswo) {
      await mausGedrueckt;  // wird neu gezeichnet: ein Klick, der gerade in ein Feld führt, ginge sonst verloren
      themenAbgleichen({ themen: t, kategorien: k });
      zeichneThemen();
    }
    const stand = themenStand;
    const themen = themenDaten.themen.map(({ name, prompt, kategorie }) => ({ name, prompt, kategorie }));
    const gespeichert = await api("/api/einstellungen", { json: { themen, kategorien: themenDaten.kategorien } });
    themenBasis = structuredClone({ themen: gespeichert.themen, kategorien: gespeichert.kategorien });
    if (themenStand === stand) themenGeaendert = false;
    zeigeThemenStand();
    await ladeGrundlagen();
    // entfernt oder auf „zusätzlich“ gestellt: sonst rutschten Bilder ohne erkennbaren Grund nach „Unklar“
    const ohne = arbeitszeitOhneKategorie().filter((k) => !vorherOhne.includes(k));
    if (ohne.length) toast(`Gespeichert. Achtung: Arbeitszeit und Freizeit zählen nicht mehr für ${ohne.map((k) => `„${k}“`).join(" und ")}. `
      + "In den Einstellungen kannst du dafür eine andere Kategorie wählen.", true);
    else toast(`Gespeichert${anderswo ? ", zusammen mit den Änderungen aus einem anderen Fenster" : ""}. Bilder werden neu eingeordnet …`);
    setTimeout(status, 800);  // status() frischt Zahlen und Treffer auf, sobald das Einordnen fertig ist
  } catch (e) { toast(e.message, true); } finally { knopf.disabled = false; }
};

/* ------------------------------------------------------------ Personen */

const personenWahl = new Set();
let personenDaten = [];
let personenNr = 0;
let personenZeichnen = false;  // beim Neuzeichnen meldet der Browser halb getippte Namen als „geändert“
// Person ist in einer anderen aufgegangen: ein Personenfilter in der Suche und die offenen Gesichter ziehen mit um
function personUmgezogen(quellen, ziel) {
  if (quellen.includes(S.person)) S.person = ziel;
  if (quellen.includes(PD.id)) PD.id = ziel;
}
// Nach dem Tippen eines Namens gleich woandershin geklickt: das Speichern zeichnet die Ansicht neu. Passierte das
// zwischen Drücken und Loslassen der Maus, ging der Klick verloren. Also mit dem Zeichnen bis zum Loslassen warten.
let mausGedrueckt = null;
document.addEventListener("pointerdown", () => {
  let los;
  const p = mausGedrueckt = new Promise((ok) => { los = ok; });
  const ende = () => setTimeout(() => { if (mausGedrueckt === p) mausGedrueckt = null; los(); });  // erst nach dem click
  ["pointerup", "pointercancel"].forEach((a) => document.addEventListener(a, ende, { once: true }));
  setTimeout(ende, 2000);  // außerhalb des Fensters losgelassen
}, true);
// Inzwischen neu gruppiert (409): die gezeigten Gruppen gibt es so nicht mehr, also gleich die neuen zeigen
function personenFehler(e) {
  // die Ansicht lädt sich gleich selbst neu, das muss niemand von Hand tun
  toast(e.status === 409 ? e.message.replace("Bitte die Ansicht neu laden und es noch einmal versuchen.",
    "Die Ansicht wird aktualisiert, bitte dann noch einmal versuchen.") : e.message, true);
  if (e.status === 409) ladePersonen().catch(() => {});
}
const ohneLuecken = (t) => (t || "").split(/\s+/).filter(Boolean).join(" ");
// wie casefold im Server: „Weiß“ und „WEISS“ gelten dort als derselbe Name, ebenso „ü“ als ein Zeichen oder als „u“ mit
// Punkten dahinter (aus Dateinamen vom Mac kopiert)
const nameNorm = (t) => ohneLuecken(t).normalize("NFC").toLocaleLowerCase("de").replaceAll("ß", "ss");
// „Auswahl zusammenführen“ bleibt beim Scrollen sichtbar, solange Personen angehakt sind
let personenVereint = false;  // Zusammenführen läuft (dauert bei vielen Bildern): kein zweites anstoßen
async function personenVereinen(ziel, quellen) {
  personenVereint = true;
  $("#personen-zusammen").disabled = $("#pd-gruppe").disabled = true;
  try { return await api("/api/personen/zusammenfuehren", { json: { ziel, quellen } }); }
  finally { personenVereint = $("#pd-gruppe").disabled = false; personenWahlZeigen(); }
}
function personenWahlZeigen() {
  $("#personen-zusammen").disabled = personenWahl.size < 2 || personenVereint;
  const kopf = $("#ansicht-personen > .titel");
  kopf.classList.toggle("haftet", personenWahl.size > 0);
  $("#ansicht-personen").style.setProperty("--kopf", kopf.offsetHeight + "px");  // je nach Breite zwei oder mehr Zeilen
}
window.addEventListener("resize", () => { if ($("#ansicht-personen").classList.contains("aktiv")) personenWahlZeigen(); });
async function ladePersonen() {
  const nr = ++personenNr;
  const r = await api("/api/personen");
  await mausGedrueckt;
  if (nr !== personenNr) return;
  personenDaten = r.personen;
  ladeVorschlaege().catch(() => {});
  const gefiltert = personenDaten.find((x) => x.id === S.person);
  if (gefiltert) personChip(gefiltert.name);
  else if (S.person) {
    // gefilterte Gruppe aufgelöst (alle Gesichter korrigiert, neu gruppiert): sonst bliebe die Suche ohne Grund leer
    S.person = null;
    $("#f-person-chip").hidden = true;
    suchen();
  }
  // Haken und ein Name, der gerade getippt wird, überstehen das Neuzeichnen
  [...personenWahl].forEach((id) => { if (!personenDaten.some((x) => x.id === id)) personenWahl.delete(id); });
  personenWahlZeigen();
  const aktiv = document.activeElement, karte = aktiv && aktiv.closest(".person");
  // Mit Tab weitergegangen: der Fokus bleibt auf Haken, Gesicht oder „Bilder“, sonst finge Tab wieder ganz oben an
  const fokus = karte && [".wahl", "img", ".bilder-link"].find((x) => aktiv.matches(x));
  const tippt = karte && aktiv.matches("input:not(.wahl)") && { id: +karte.dataset.id, wert: aktiv.value, von: aktiv.selectionStart, bis: aktiv.selectionEnd };
  const h = $("#personen-hinweis");
  h.hidden = !r.gesichter_offen;
  const offen = bilderText(r.gesichter_offen), knopf = S.indexLief ? "" : ` Zum Nachholen links unten „${esc($("#index-knopf").textContent)}“ starten`;
  h.innerHTML = r.modellwechsel ? `<strong>Gesichter werden mit dem verbesserten Modell neu erkannt.</strong> Noch ${offen} offen.
    ${knopf && `${knopf} (nur der Gesichtsschritt läuft, deine Namen bleiben).`} Bis dahin können Gruppen noch Fehler enthalten.`
    : `Noch ${offen} ohne Gesichtserkennung.${knopf && `${knopf}.`} Neue Personen erscheinen hier, sobald der Index fertig ist.`;
  personenZeichnen = true;
  $("#personen-gitter").innerHTML = r.personen.length ? r.personen.map((p) =>
    `<div class="person" data-id="${p.id}"><input type="checkbox" class="wahl" title="Zum Zusammenführen auswählen">
      <img src="/api/gesicht/${p.titel_gesicht}" alt="Gesichter ansehen" loading="lazy" role="button" tabindex="0" title="Gesichter ansehen und korrigieren">
      <input value="${esc(p.name || "")}" placeholder="Name eingeben">
      <small><a href="#" class="bilder-link" title="Alle Bilder dieser Person zeigen">${bilderText(p.bilder)}</a></small></div>`).join("")
    : `<div class="hinweis">${S.einst?.gesichter.aktiv === false
      ? "Die Gesichtserkennung ist ausgeschaltet. Du kannst sie in den Einstellungen einschalten, danach den Index aktualisieren."
      : "Noch keine Gesichter gefunden. Sie werden beim Erstellen des Index erkannt."}</div>`;
  personenZeichnen = false;
  $$(".person").forEach((el) => {
    const id = +el.dataset.id;
    const name = $("input:not(.wahl)", el);
    $("img", el).onclick = () => personOeffnen(id, name.value).catch(personenFehler);
    $(".bilder-link", el).onclick = (e) => { e.preventDefault(); personFilter(id, name.value); };
    let speichert = null;  // Eingabetaste bei wiederhergestelltem Entwurf: zusätzlich meldet der Browser die Änderung
    name.onchange = async () => {
      if (personenZeichnen) return;
      name.value = ohneLuecken(name.value);
      if (speichert === name.value) return;
      speichert = name.value;
      try { await nameSpeichern(); } finally { speichert = null; }
    };
    const nameSpeichern = async () => {
      delete name.dataset.entwurf;
      // Gleicher Name wie eine andere Person: der Server führt beide zusammen. Nicht still tun, erst fragen.
      const neu = nameNorm(name.value);
      const bisher = personenDaten.find((x) => x.id === id)?.name || "";
      if (name.value.trim() === bisher) { name.value = bisher; return; }  // nichts geändert
      const andere = neu && personenDaten.find((x) => x.id !== id && nameNorm(x.name) === neu);
      if (andere) {
        const ok = await frage("Personen zusammenführen?",
          `Es gibt schon eine Person <b>${esc(andere.name)}</b> (${bilderText(andere.bilder)}). `
          + `Mit diesem Namen werden beide Gruppen zu einer Person zusammengeführt.`, "Zusammenführen");
        if (ok !== true) { name.value = bisher; return; }
      }
      try {
        const r = await api(`/api/personen/${id}/name`, { json: { name: name.value } });
        if (r.id !== id) personUmgezogen([id], r.id);
        personenGeaendert();
        // Der Name einer Person ohne Gesichter wird wiederverwendet. Die war nirgends zu sehen: kein „zusammengeführt“ melden
        const mit = r.id !== id && (andere || personenDaten.find((x) => x.id === r.id));
        toast(mit ? `Mit ${mit.name} zusammengeführt` : name.value.trim() ? "Name gespeichert" : "Name entfernt");
        await ladePersonen();
      } catch (e) {
        // nicht gespeichert: der Name steht noch im Feld, Eingabetaste oder Verlassen versucht es noch einmal
        if (name.value.trim() !== bisher) name.dataset.entwurf = "1";
        personenFehler(e);
      }
    };
    // Wiederhergestellter Entwurf: der Browser kennt ihn nicht als Änderung, also beim Verlassen selbst speichern
    name.onblur = () => { if (name.dataset.entwurf && !personenZeichnen) name.onchange(); };
    name.onkeydown = (e) => {
      if (e.key === "Enter" && name.dataset.entwurf) name.onchange();
      if (e.key === "Escape") { name.value = personenDaten.find((x) => x.id === id)?.name || ""; delete name.dataset.entwurf; }
    };
    if (tippt && tippt.id === id) {
      if (name.value !== tippt.wert) { name.value = tippt.wert; name.dataset.entwurf = "1"; }
      name.focus({ preventScroll: true });
      name.setSelectionRange(tippt.von, tippt.bis);
    }
    if (fokus && +karte.dataset.id === id) $(fokus, el).focus({ preventScroll: true });
    $(".wahl", el).checked = personenWahl.has(id);
    el.classList.toggle("gewaehlt", personenWahl.has(id));
    $(".wahl", el).onchange = (e) => {
      e.target.checked ? personenWahl.add(id) : personenWahl.delete(id);
      el.classList.toggle("gewaehlt", e.target.checked);
      personenWahlZeigen();
    };
  });
  // offene Gesichter-Ansicht auf den neuen Stand bringen (Person kann zusammengeführt oder umbenannt sein)
  if (!$("#person-detail").hidden && PD.id != null) {
    const p = personenDaten.find((x) => x.id === PD.id);
    if (p) await personOeffnen(p.id, p.name || "", false);
    else $("#person-detail").hidden = true;
  }
}

/* Vorschläge: Gruppen, die zu einer Person gehören könnten (je Person auf einmal entscheiden) */
let vorschlaegeAus = false;
try { vorschlaegeAus = sessionStorage.getItem("vorschlaegeAus") === "1"; } catch { /* egal */ }
const pvAb = new Set();  // weggenommene Häkchen („Person:Gruppe“), überstehen das Neuzeichnen nach anderen Änderungen
const PV = { nr: 0, vergleichNr: 0, a: null, b: null };
async function ladeVorschlaege() {
  const nr = ++PV.nr;
  if (vorschlaegeAus) { $("#personen-vorschlaege").hidden = true; return; }
  const r = await api("/api/personen/vorschlaege");
  await mausGedrueckt;
  if (nr !== PV.nr || vorschlaegeAus) return;
  $("#personen-vorschlaege").hidden = !r.gruppen.length;
  $("#pv-anzahl").textContent = r.offen ? `noch ${anzahlText(r.offen, "Gruppe", "Gruppen")} offen` : "";
  const name = (p) => p.name ? esc(p.name) : "unbenannt";
  $("#pv-liste").innerHTML = r.gruppen.map((g, i) => `<div class="vorschlag" data-i="${i}">
    <div class="pv-person pv-anker"><img src="/api/gesicht/${g.person.titel_gesicht}" alt="" data-p="${g.person.id}">
      <span title="${name(g.person)}">${name(g.person)}</span><small>${bilderText(g.person.bilder)}</small></div>
    <div class="pv-kandidaten">${g.kandidaten.map((k) => `<label class="pv-person pv-kandidat" title="Ähnlichkeit ${Math.round(k.aehnlichkeit * 100)} %">
      <img src="/api/gesicht/${k.titel_gesicht}" alt="" data-p="${k.id}"><input type="checkbox" ${pvAb.has(`${g.person.id}:${k.id}`) ? "" : "checked"} data-k="${k.id}">
      <small>${bilderText(k.bilder)}</small></label>`).join("")}</div>
    <div class="pv-knoepfe"><button class="knopf" data-ok>Übernehmen</button><button class="knopf leicht" data-keine>Keine davon</button></div></div>`).join("");
  $$("#pv-liste .vorschlag").forEach((el) => {
    const g = r.gruppen[+el.dataset.i];
    $$("input[data-k]", el).forEach((c) => c.onchange = () => {
      const paar = `${g.person.id}:${c.dataset.k}`;
      if (c.checked) pvAb.delete(paar); else pvAb.add(paar);
    });
    // Mit Tab auf ein Häkchen gegangen: gleich den Vergleich dazu zeigen, sonst ginge das nur per Klick aufs Gesicht
    $$("input[data-k]", el).forEach((c) => c.onfocus = () => {
      const k = g.kandidaten.find((x) => x.id === +c.dataset.k);
      if (c.matches(":focus-visible") && k.id !== PV.b) vergleichZeigen(g.person, k).catch(() => {});
    });
    const senden = async (alleNein) => {
      const ja = [], nein = [];
      $$("input[data-k]", el).forEach((c) => ((c.checked && !alleNein) ? ja : nein).push(+c.dataset.k));
      $$("button", el).forEach((b) => { b.disabled = true; });  // dauert bei vielen Gesichtern: nicht zweimal senden
      try {
        const erg = await api("/api/personen/vorschlag", { json: { ziel: g.person.id, ja, nein } });
        if (ja.length) personUmgezogen([g.person.id, ...ja], erg.ziel);
        personenGeaendert();
        toast(ja.length ? `${anzahlText(ja.length, "Gruppe", "Gruppen")} zu ${g.person.name || "dieser Person"} hinzugefügt` : "Gemerkt: andere Personen");
        await ladePersonen();
      } catch (e) {
        $$("button", el).forEach((b) => { b.disabled = false; });
        personenFehler(e);
      }
    };
    $("[data-ok]", el).onclick = () => senden(false);
    $("[data-keine]", el).onclick = () => senden(true);
    // Klick aufs Gesicht: oben vergleichen (feste Höhe, die Liste springt nicht)
    $$("img[data-p]", el).forEach((img) => {
      img.onclick = (e) => {
        e.preventDefault();
        const k = g.kandidaten.find((x) => x.id === +img.dataset.p) || g.kandidaten[0];
        vergleichZeigen(g.person, k).catch((err) => toast(err.message, true));
      };
    });
  });
  if (r.gruppen.length) {  // der gerade gezeigte Vergleich bleibt stehen, solange es ihn noch gibt
    const g = r.gruppen.find((x) => x.person.id === PV.a && x.kandidaten.some((k) => k.id === PV.b)) || r.gruppen[0];
    vergleichZeigen(g.person, g.kandidaten.find((k) => k.id === PV.b) || g.kandidaten[0]).catch(() => {});
  }
}
async function vergleichZeigen(a, b) {
  const nr = ++PV.vergleichNr;
  PV.a = a.id;
  PV.b = b.id;
  const [ga, gb] = await Promise.all([api(`/api/personen/${a.id}/typisch`), api(`/api/personen/${b.id}/typisch`)]);
  if (nr !== PV.vergleichNr) return;  // inzwischen ein anderes Gesicht angeklickt
  const reihe = (liste) => liste.gesichter.map((id) => `<img src="/api/gesicht/${id}" alt="" loading="lazy">`).join("");
  $("#pv-v-a").textContent = `${a.name || "Gruppe"} (${bilderText(a.bilder)})`;
  $("#pv-v-a").title = a.name || "";  // sehr lange Namen sind in der Zeile gekürzt
  $("#pv-v-b").textContent = `Vorschlag (${bilderText(b.bilder)}, ${Math.round(b.aehnlichkeit * 100)} % ähnlich)`;
  $("#pv-v-a-bilder").innerHTML = reihe(ga);
  $("#pv-v-b-bilder").innerHTML = reihe(gb);
  $$("#pv-liste .pv-kandidat").forEach((l) => l.classList.toggle("im-vergleich", +$("input", l).dataset.k === b.id));
}
$("#pv-spaeter").onclick = () => {
  vorschlaegeAus = true;
  try { sessionStorage.setItem("vorschlaegeAus", "1"); } catch { /* egal */ }
  $("#personen-vorschlaege").hidden = true;
};

/* Gesichter einer Person: Fehler finden und korrigieren */
const PD = { id: null, name: "", gesichter: [], wahl: new Set(), letzter: null, spanne: [], laeuft: false };
let personNr = 0;
async function personOeffnen(id, name, scrollen = true) {
  const nr = ++personNr;
  const r = await api(`/api/personen/${id}/gesichter`);
  if (!scrollen) await mausGedrueckt;  // nur aufgefrischt: der Klick auf ein Gesicht ginge sonst verloren
  if (nr !== personNr) return;  // inzwischen eine andere Person geöffnet oder geschlossen
  // dieselbe Person nur aufgefrischt: markierte Gesichter, die noch da sind, bleiben markiert
  const dieselbe = PD.id === id && !$("#person-detail").hidden;
  const bleibt = dieselbe ? r.gesichter.filter((g) => PD.wahl.has(g.id)).map((g) => g.id) : [];
  Object.assign(PD, { id, name, gesichter: r.gesichter, gesamt: r.gesamt });
  if (!dieselbe) Object.assign(PD, { letzter: null, spanne: [] });
  PD.wahl.clear();
  bleibt.forEach((g) => PD.wahl.add(g));
  $("#pd-titel").textContent = `${name || "Unbenannte Person"} · ${anzahlText(r.gesamt, "Gesicht", "Gesichter")}`
    + (r.gesamt > r.gesichter.length ? ` (die ${r.gesichter.length} unsichersten)` : "");
  // Fokus auf einem Gesicht (Pfeiltasten): dort bleiben, oder an derselben Stelle, wenn es nicht mehr dabei ist
  const amPlatz = dieselbe ? document.activeElement.closest("#pd-gesichter .gesicht") : null;
  const platz = amPlatz ? { nr: +amPlatz.dataset.i, id: +amPlatz.dataset.id } : null;
  $("#pd-gesichter").innerHTML = r.gesichter.map((g, i) => {
    const s = g.aehnlichkeit;
    const klasse = g.fest ? "fest" : s == null ? "" : s < 0.45 ? "unsicher" : "";
    const titel = g.fest ? "von dir bestätigt" : s == null ? "noch nicht mit dem neuen Modell erkannt" : `Ähnlichkeit ${Math.round(s * 100)} %`;
    return `<div class="gesicht ${klasse}" data-i="${i}" data-id="${g.id}" title="${titel}" role="button" tabindex="-1"><img src="/api/gesicht/${g.id}" alt="" loading="lazy">
      <button class="lupe" tabindex="-1" title="Ganzes Bild ansehen">⤢</button></div>`;
  }).join("") || `<div class="hinweis">Keine Gesichter.</div>`;
  $$("#pd-gesichter .gesicht").forEach((el) => {
    const i = +el.dataset.i;
    el.onclick = (e) => {
      if (e.target.classList.contains("lupe")) {
        vollbildZeigen(ansichtUrl(PD.gesichter[i].bild_id, 2000));
        return;
      }
      const ids = PD.gesichter.map((g) => g.id), anfang = ids.indexOf(PD.letzter);
      if (e.shiftKey && anfang >= 0) {
        // wie in der Suche (waehle): der Anfang bleibt fest, ein kürzerer Bereich nimmt die zu viel markierten wieder weg
        PD.spanne.forEach((g) => PD.wahl.delete(g));
        PD.spanne = ids.slice(Math.min(anfang, i), Math.max(anfang, i) + 1).filter((g) => !PD.wahl.has(g));
        PD.spanne.forEach((g) => PD.wahl.add(g));
      } else {
        PD.wahl.has(ids[i]) ? PD.wahl.delete(ids[i]) : PD.wahl.add(ids[i]);
        PD.letzter = ids[i];
        PD.spanne = [];
      }
      pdFokus(i, false);  // mit der Maus begonnen: die Pfeiltasten machen hier weiter
      pdAuswahlZeigen();
    };
  });
  if (r.gesichter.length) {
    const nr = platz ? r.gesichter.findIndex((g) => g.id === platz.id) : 0;
    pdFokus(nr >= 0 ? nr : Math.min(platz.nr, r.gesichter.length - 1), !!platz, true);
  }
  const andere = personenDaten.filter((p) => p.id !== id)
    .sort((a, b) => (!a.name - !b.name) || (a.name || "").localeCompare(b.name || "") || b.bilder - a.bilder);
  $("#pd-gruppe").innerHTML = `<option value="">Ganze Gruppe zusammenführen mit …</option>` +
    andere.map((p) => `<option value="${p.id}">${p.name ? esc(p.name) : `unbenannte Gruppe (${bilderText(p.bilder)})`}</option>`).join("");
  $("#pd-ziel").innerHTML = `<option value="">Anderer Person zuweisen …</option>` +
    personenDaten.filter((p) => p.name && p.id !== id).map((p) => `<option value="${p.id}">${esc(p.name)}</option>`).join("") +
    `<option value="neu">Neue Person …</option>`;
  pdAuswahlZeigen();
  $("#person-detail").hidden = false;
  if (!dieselbe) $("#pd-gesichter").scrollTop = 0;  // die unsichersten stehen oben, die Scrollstelle galt der vorigen Person
  if (scrollen) $("#person-detail").scrollIntoView({ behavior: "smooth", block: "start" });
}
// Das Gitter ist mit Tab nur einmal zu erreichen (bis zu 600 Gesichter), darin geht es mit den Pfeiltasten weiter
function pdFokus(nr, hin = true, preventScroll = false) {
  $$("#pd-gesichter .gesicht").forEach((el, i) => { el.tabIndex = $(".lupe", el).tabIndex = i === nr ? 0 : -1; });
  if (hin) $$("#pd-gesichter .gesicht")[nr].focus({ preventScroll });
}
$("#pd-gesichter").addEventListener("keydown", (e) => {
  if (!e.target.matches(".gesicht")) return;  // die Lupe ist ein eigener Knopf
  const nr = +e.target.dataset.i;
  if (e.key === " " || e.key === "Enter") {
    e.preventDefault();
    if (!e.repeat) e.target.dispatchEvent(new MouseEvent("click", { bubbles: true, shiftKey: e.shiftKey }));
    return;
  }
  const alle = $$("#pd-gesichter .gesicht"), spalten = alle.filter((x) => x.offsetTop === alle[0].offsetTop).length;
  const schritt = { ArrowRight: 1, ArrowLeft: -1, ArrowDown: spalten, ArrowUp: -spalten }[e.key];
  if (!schritt) return;
  e.preventDefault();
  if (alle[nr + schritt]) pdFokus(nr + schritt);
});
// Gesicht einer Person und Zahl an einem Thema: mit Tab erreichbar, Leertaste oder Eingabe wirkt wie ein Klick
document.addEventListener("keydown", (e) => {
  if ((e.key !== " " && e.key !== "Enter") || !e.target.matches?.(".person img, .thema .anzahl")) return;
  e.preventDefault();
  if (!e.repeat) e.target.click();
});
function pdAuswahlZeigen() {
  $$("#pd-gesichter .gesicht").forEach((el) => {
    const an = PD.wahl.has(PD.gesichter[+el.dataset.i].id);
    el.classList.toggle("gewaehlt", an);
    el.setAttribute("aria-pressed", an);
  });
  const n = PD.wahl.size;
  $("#pd-anzahl").textContent = n ? `${n} ausgewählt` : "Nichts ausgewählt";
  ["#pd-nicht", "#pd-kein", "#pd-ziel"].forEach((s) => { $(s).disabled = !n || PD.laeuft; });
}
async function pdAktion(pfad, daten, meldung) {
  if (PD.laeuft) return;
  const ids = [...PD.wahl];
  PD.laeuft = true;  // dauert bei vielen Bildern: nicht zweimal senden
  pdAuswahlZeigen();
  try {
    await api(pfad, { json: { gesichter: ids, ...daten } });
    personenGeaendert();
    ids.forEach((g) => PD.wahl.delete(g));  // was inzwischen angeklickt wurde, bleibt markiert
    toast(meldung);
    await ladePersonen();  // aktualisiert auch die offene Gesichter-Ansicht
  } catch (e) { personenFehler(e); } finally { PD.laeuft = false; pdAuswahlZeigen(); }
}
$("#pd-nicht").onclick = () => pdAktion("/api/gesichter/nicht-diese-person", { person: PD.id }, "Entfernt. Ähnliche Gesichter werden dieser Person nicht mehr zugeordnet.");
$("#pd-kein").onclick = () => pdAktion("/api/gesichter/kein-gesicht", {}, "Als „kein Gesicht“ markiert");
$("#pd-ziel").onchange = async (e) => {
  const wert = e.target.value;
  e.target.value = "";
  if (!wert) return;
  if (wert === "neu") {
    const ok = frage("Neue Person", `<input id="pd-neuer-name" placeholder="Name" style="width:100%">`, "Anlegen");
    setTimeout(() => $("#pd-neuer-name")?.focus(), 50);
    const ja = await ok;  // das Eingabefeld bleibt nach dem Schließen im Dialog stehen
    const name = ohneLuecken($("#pd-neuer-name")?.value);
    if (ja !== true) return;
    if (!name) { toast("Kein Name eingegeben, es wurde nichts geändert.", true); return; }
    const da = personenDaten.find((x) => nameNorm(x.name) === nameNorm(name));  // gibt es schon: kommt dort dazu
    return pdAktion("/api/gesichter/zuweisen", { name }, `${anzahlText(PD.wahl.size, "Gesicht", "Gesichter")} zu ${da ? da.name : name}`);
  }
  const p = personenDaten.find((x) => x.id === +wert);
  return pdAktion("/api/gesichter/zuweisen", { person: +wert }, `${anzahlText(PD.wahl.size, "Gesicht", "Gesichter")} zu ${p ? p.name : "Person"} verschoben`);
};
$("#pd-schliessen").onclick = () => {
  personNr++;
  $("#person-detail").hidden = true;
  // zurück zur angeklickten Person: bei vielen Gruppen fing man sonst wieder ganz oben an
  $(`.person[data-id="${PD.id}"]`)?.scrollIntoView({ block: "nearest" });
};
$("#pd-bilder").onclick = () => personFilter(PD.id, PD.name);
$("#pd-gruppe").onchange = async (e) => {
  const ziel = +e.target.value;
  e.target.value = "";
  if (!ziel) return;
  const p = personenDaten.find((x) => x.id === ziel);
  const zielName = p && p.name ? p.name : "die andere Gruppe";
  const ok = await frage("Gruppen zusammenführen",
    `${PD.gesamt === 1 ? "Das Gesicht" : `Alle ${PD.gesamt.toLocaleString("de")} Gesichter`} von <b>${esc(PD.name || "dieser Gruppe")}</b> ${PD.gesamt === 1 ? "kommt" : "kommen"} zu <b>${esc(zielName)}</b>.`
    + (PD.name && p && p.name ? `<br><br>Achtung: Der Name <b>${esc(PD.name)}</b> geht dabei verloren. Sind das wirklich dieselben Personen?`
      : PD.name ? ` Der Name <b>${esc(PD.name)}</b> bleibt.` : ""),
    "Zusammenführen");
  if (ok !== true) return;
  try {
    const r = await personenVereinen(ziel, [PD.id]);
    personUmgezogen([PD.id, ziel], r.ziel);
    personenGeaendert();
    toast(`Zusammengeführt mit ${zielName}`);
    await ladePersonen();
    const neu = personenDaten.find((x) => x.id === r.ziel);
    if (neu) await personOeffnen(neu.id, neu.name || "");
    else $("#person-detail").hidden = true;
  } catch (err) { personenFehler(err); }
};
$("#personen-gruppieren").onclick = async () => {
  const knopf = $("#personen-gruppieren");
  knopf.disabled = true;  // bei sehr vielen Gesichtern dauert es Minuten: nicht noch einmal anstoßen
  knopf.textContent = "Wird gruppiert …";
  try {
    const r = await api("/api/personen/neu-gruppieren", { method: "POST" });
    personenGeaendert();
    toast(`${anzahlText(r.personen, "Person", "Personen")}, ${anzahlText(r.zugeordnet, "Gesicht", "Gesichter")} zugeordnet`);
    await ladePersonen();
  } catch (e) { personenFehler(e); } finally { knopf.disabled = false; knopf.textContent = "Neu gruppieren"; }
};
$("#personen-zusammen").onclick = async () => {
  // Ziel: benannte Person vor unbenannter, dann die größte. Ihr Name bleibt.
  const wahl = [...personenWahl].map((id) => personenDaten.find((p) => p.id === id)).filter(Boolean)
    .sort((a, b) => (!a.name - !b.name) || b.bilder - a.bilder);
  if (wahl.length < 2) return;
  const [ziel, ...uebrige] = wahl;
  const namen = uebrige.filter((p) => p.name && p.name !== ziel.name).map((p) => p.name);
  const ok = await frage("Personen zusammenführen",
    `${wahl.length} Gruppen werden zu <b>${esc(ziel.name || "einer Gruppe")}</b> zusammengeführt `
    + `(zusammen ${wahl.reduce((n, p) => n + p.bilder, 0).toLocaleString("de")} Bilder).`
    + (namen.length ? `<br><br>Achtung: ${namen.length === 1 ? "Der Name" : "Die Namen"} <b>${namen.map(esc).join(", ")}</b> `
      + `${namen.length === 1 ? "geht" : "gehen"} dabei verloren. Sind das wirklich dieselben Personen?` : ""),
    "Zusammenführen");
  if (ok !== true) return;
  try {
    const r = await personenVereinen(ziel.id, uebrige.map((p) => p.id));
    personUmgezogen(wahl.map((p) => p.id), r.ziel);
    personenGeaendert();
    personenWahl.clear();
    toast(`Zusammengeführt${ziel.name ? ` zu ${ziel.name}` : ""}`);
    await ladePersonen();
  } catch (e) { personenFehler(e); }
};
async function personSuchen(datei) {
  toast("Suche nach dieser Person …");
  try {
    const r = await fotoSuche({ pfad: "/api/personensuche", datei, text: `Person aus ${datei.name || "Foto"}` });
    if (!r) return;  // inzwischen etwas anderes gesucht
    if (!r.gesichter.length) { fotoSucheGescheitert(); toast("Auf dem Foto wurde kein Gesicht gefunden.", true); return; }
    zeige("suche");
    toast(`${bilderText(r.gesamt)} mit dieser Person gefunden${r.gesichter.length > 1 ? " (größtes Gesicht auf dem Foto verwendet)" : ""}${aktiveFilter().length ? " (mit den gewählten Filtern)" : ""}`);
  } catch (e) { fotoSucheGescheitert(); toast(e.message, true); }
}
$("#person-foto").onchange = (e) => { if (e.target.files[0]) personSuchen(e.target.files[0]); e.target.value = ""; };
const ablage = $("#ablage");
ablage.addEventListener("dragover", (e) => { e.preventDefault(); ablage.classList.add("drueber"); });
ablage.addEventListener("dragleave", () => ablage.classList.remove("drueber"));
ablage.addEventListener("drop", (e) => { e.preventDefault(); ablage.classList.remove("drueber"); const f = e.dataTransfer.files[0]; if (f) personSuchen(f); });

// Läuft gerade etwas, weswegen der Server ablehnen würde (Dateiprüfung, Indexlauf …)? Gleich sagen statt erst nach
// der Rückfrage und, beim Sortieren, nach einer langen Vorschau.
let sperreFrage = false;
async function dateienGesperrt(fuer) {
  if (sperreFrage) return true;  // Doppelklick: sonst käme dieselbe Rückfrage zweimal
  sperreFrage = true;
  try {
    const { grund } = await api(`/api/dateien-sperre?fuer=${fuer}`);
    if (grund) toast(grund, true);
    return !!grund;
  } finally { sperreFrage = false; }
}

/* ------------------------------------------------------------ Sortieren */

function sortierEinstellungen() {
  return {
    modus: $("input[name=modus]:checked").value, ziel: pfadAus("#s-ziel"), ordner: $("#s-ordner").value,
    umbenennen: $("#s-umbenennen").checked, name: $("#s-name").value, tags: $("#s-tags").value,
    schlagwoerter: $("#s-schlagwoerter").checked, beschreibung: $("#s-beschreibung").value,
    beschreibung_ueberschreiben: $("#s-beschr-ueber").checked,
  };
}
function sortierNur() {
  const nur = $$("#s-nur input:checked").map((i) => i.value);
  // nichts angehakt: der Server würde sonst alle Bilder nehmen
  if (!nur.length) throw new Error("Bitte unter „Nur diese Kategorien“ mindestens eine Kategorie anhaken.");
  return nur;
}

function sortierFelder() {
  const modus = $("input[name=modus]:checked").value;
  $("#s-ziel-feld").hidden = $("#s-ordner-feld").hidden = modus === "nur_taggen";
  $("#s-name-feld").hidden = !$("#s-umbenennen").checked;
  $("#s-inhalt-feld").hidden = $("#s-tags").value === "keine";
  $("#s-ueber-feld").hidden = $("#s-beschreibung").value === "keine";
}
$$("input[name=modus]").forEach((r) => r.onchange = sortierFelder);
["#s-umbenennen", "#s-tags", "#s-beschreibung"].forEach((s) => $(s).addEventListener("change", sortierFelder));

let sortierFormular = false;  // schon ausgefüllt: Eingaben beim Wechsel der Ansicht behalten
async function ladeSortieren() {
  if (sortierFormular) { sortierNurZeichnen(); sortierVorschauPruefen(); ladeProtokolle(); return; }
  sortierFormular = true;
  const s = S.einst.sortieren;
  $(`input[name=modus][value=${s.modus}]`).checked = true;
  $("#s-ziel").value = s.ziel || "";
  $("#s-ordner").value = s.ordner;
  $("#s-umbenennen").checked = !!s.umbenennen;
  $("#s-name").value = s.name;
  $("#s-tags").value = s.tags;
  $("#s-schlagwoerter").checked = s.schlagwoerter !== false;
  $("#s-beschreibung").value = s.beschreibung || "beste";
  $("#s-beschr-ueber").checked = !!s.beschreibung_ueberschreiben;
  sortierNurZeichnen();
  sortierFelder();
  ladeProtokolle();
}
// Kategorien können sich inzwischen geändert haben; die Haken bleiben, neue Hauptkategorien sind angehakt
function sortierNurZeichnen() {
  const alt = new Map($$("#s-nur input").map((i) => [i.value, i.checked]));
  const an = (k, standard) => (alt.has(k) ? alt.get(k) : standard) ? "checked" : "";
  $("#s-nur").innerHTML = [...S.kategorien, "Unklar"].map((k) => `<label><input type="checkbox" value="${esc(k)}" ${an(k, k !== "Unklar")}>${esc(k)}</label>`).join("")
    + S.zusatz.map((k) => `<label title="Zusatzkategorie: Bilder damit zusätzlich mitnehmen"><input type="checkbox" value="${esc(k)}" ${an(k, false)}>+ ${esc(k)}</label>`).join("");
}

// liefert den gewählten Pfad (null bei Abbrechen)
async function ordnerWaehlen(feld) {
  try {
    const r = await api("/api/ordner-waehlen", { method: "POST" });
    if (r.pfad) { $(feld).value = r.pfad; $(feld).dispatchEvent(new Event("input")); return r.pfad; }
  } catch (e) { toast(e.message, true); }
  return null;
}
$("#s-ziel-waehlen").onclick = () => ordnerWaehlen("#s-ziel");

// Einstellungen, zu denen die gezeigte Vorschau gehört. Danach geändert: dazusagen, sonst sieht es so aus,
// als gälte sie auch für die neuen
let sortierVorschauStand = null;
let sortierVorschauLaeufe = null;  // Stand der Läufe (status.laeufe), mit dem sie berechnet wurde
let sortierVorschauGrund = "";     // wurde schon während der Berechnung überholt
function sortierStand() { return JSON.stringify([sortierEinstellungen(), $$("#s-nur input:checked").map((i) => i.value)]); }
function sortierVorschauPruefen() {
  if (sortierVorschauStand === null) return;
  $("#s-ergebnis-titel").textContent = sortierStand() === sortierVorschauStand ? "Vorschau" : "Vorschau (Einstellungen seitdem geändert)";
}
// Bilder der gezeigten Vorschau wurden inzwischen aussortiert, neu eingelesen oder anders eingeordnet
function sortierVorschauVeraltet(anzahl, grund = "wurden Bilder aussortiert") {
  if (!anzahl) return;
  if (S.sortierVorschau) sortierVorschauGrund = grund;  // wird gerade berechnet: danach dazusagen
  if (sortierVorschauStand === null) return;
  sortierVorschauStand = null;
  $("#s-ergebnis-titel").textContent = `Vorschau (seitdem ${grund})`;
}
const NEU_EINGEORDNET = "wurden Bilder anders eingeordnet";
// capture: „Wählen …“ löst ein input-Ereignis aus, das nicht nach oben steigt
["input", "change"].forEach((art) => $("#ansicht-sortieren").addEventListener(art, sortierVorschauPruefen, true));

function zeigeSortierErgebnis(r, echt) {
  if (!r) return;
  const z = r.zaehler || {};
  if (echt) sortierVorschauStand = null;
  $("#s-ergebnis-titel").textContent = echt ? "Ergebnis" : "Vorschau";
  const zeigen = (r.vorschau || []).slice(0, 300);
  // Vorschau und Fehler sind begrenzt: sagen, dass es mehr gibt
  const dateien = (z.ok || 0) + (z.duplikat || 0), fehlerMehr = (z.fehler || 0) - (r.fehler || []).length;
  const namen = { ok: echt ? "erledigt" : "geplant", duplikat: "schon vorhanden", fehlt: "fehlen", fehler: "Fehler", unveraendert: "unverändert" };
  $("#s-ergebnis").innerHTML = `
    ${echt && r.angehalten ? "<div>Angehalten, bevor alle Bilder an der Reihe waren. Der Rest ist unverändert.</div>" : ""}
    <div class="zaehler">${!r.zaehler ? "<div>Abgebrochen</div>" : Object.entries(z).filter(([, v]) => v).map(([k, v]) => `<div><b>${v.toLocaleString("de")}</b>${namen[k] || k}</div>`).join("") || "<div>Nichts zu tun</div>"}</div>
    ${(r.fehler || []).length ? `<div class="vorschau-liste" style="color:var(--schlecht)">${r.fehler.map((f) => `<div>${esc(f)}</div>`).join("")}${fehlerMehr > 0 ? `<div>… und ${fehlerMehr.toLocaleString("de")} weitere Fehler.</div>` : ""}</div>` : ""}
    ${(r.vorschau || []).length ? `<div class="vorschau-liste">${zeigen.map((v) => `<div>${esc(v.von)}${v.von === v.nach ? "" : `<br><span class="pfeil">→</span> ${esc(v.nach)}`}${v.art === "duplikat" ? " <i>(schon vorhanden)</i>" : ""}</div>`).join("")}${dateien > zeigen.length ? `<div>… und ${anzahlText(dateien - zeigen.length, "weitere Datei", "weitere Dateien")}.</div>` : ""}</div>` : ""}`;
}

// Vorschau holen und zeigen. Bei vielen Bildern dauert das: währenddessen Bescheid geben und die Knöpfe sperren.
// Bei einem Fehler nicht die alte Vorschau stehen lassen, sie gehörte zu anderen Einstellungen.
async function sortierVorschau(einstellungen, nur) {
  const knoepfe = ["#s-vorschau", "#s-ausfuehren"].map((s) => $(s));
  const stand = sortierStand();
  sortierVorschauStand = null;
  $("#s-ergebnis-titel").textContent = "Vorschau";
  $("#s-ergebnis").innerHTML = "Vorschau wird berechnet …";
  knoepfe.forEach((k) => k.disabled = true);
  S.sortierVorschau = true;
  sortierVorschauGrund = "";
  try {
    const r = await api("/api/sortieren/vorschau", { json: { einstellungen, nur } });
    zeigeSortierErgebnis(r, false);
    sortierVorschauStand = stand;
    sortierVorschauLaeufe = r.laeufe;
    sortierVorschauPruefen();  // während der Berechnung schon weitergetippt
    if (sortierVorschauGrund) sortierVorschauVeraltet(1, sortierVorschauGrund);
    return r;
  } catch (e) {
    $("#s-ergebnis").innerHTML = `<span style="color:var(--schlecht)">${esc(e.message)}</span>`;
    throw e;
  } finally {
    S.sortierVorschau = false;
    knoepfe.forEach((k) => k.disabled = !!S.sortiertLaeuft);
  }
}
$("#s-vorschau").onclick = async () => {
  try { await sortierVorschau(sortierEinstellungen(), sortierNur()); } catch (e) { toast(e.message, true); }
};
$("#s-ausfuehren").onclick = async () => {
  try {
    // einmal lesen: ausgeführt wird genau das, was die Vorschau gezeigt hat
    const s = sortierEinstellungen(), nur = sortierNur();
    if (await dateienGesperrt("sortieren")) return;
    const v = await sortierVorschau(s, nur);
    if (sortierVorschauGrund) {
      toast(`Während der Berechnung ${sortierVorschauGrund}. Bitte noch einmal auf „Ausführen“ klicken.`, true);
      return;
    }
    const vz = v.zaehler;
    if (!vz.ok) {
      toast(vz.fehler ? "Keines der Bilder lässt sich so verarbeiten. Die Gründe stehen in der Vorschau."
        : Object.values(vz).some(Boolean) ? "Nichts zu tun: alle gewählten Bilder sind schon dort oder fehlen."
        : "In den gewählten Kategorien gibt es keine Bilder.", !!vz.fehler);
      return;
    }
    const wort = { kopieren: "kopiert", verschieben: "verschoben", nur_taggen: s.umbenennen ? "umbenannt/getaggt" : "getaggt" }[s.modus];
    const dateien = (n, tun) => `<b>${n.toLocaleString("de")}</b> ${n === 1 ? "Datei wird" : "Dateien werden"} ${tun}.`;
    // „Verschieben“ ein zweites Mal: was schon am richtigen Platz liegt, bekommt nur Tags
    const hier = s.modus === "verschieben" ? v.am_platz || 0 : 0;
    const was = [vz.ok > hier ? dateien(vz.ok - hier, wort) : "", hier ? `${dateien(hier, "nur getaggt")} Sie ${hier === 1 ? "liegt" : "liegen"} schon am richtigen Platz.` : ""].filter(Boolean).join("<br>");
    const ok = await frage("Wirklich ausführen?", `${was}${vz.fehler ? `<br>${anzahlText(vz.fehler, "Bild geht", "Bilder gehen")} nicht (siehe Vorschau) und ${vz.fehler === 1 ? "bleibt" : "bleiben"} unverändert.` : ""}<br>Der Lauf kann anschließend unter „Bisherige Läufe“ rückgängig gemacht werden.`, "Ausführen");
    if (!ok) return;
    await api("/api/sortieren/ausfuehren", { json: { einstellungen: s, nur } });
    S.sortierNr++;
    S.einst.sortieren = { ...S.einst.sortieren, ...s };  // der Server merkt sich die Einstellungen ebenfalls
    S.sortiertLaeuft = true;
    $("#s-balken-box").hidden = false;
    $("#s-ausfuehren").disabled = $("#s-vorschau").disabled = true;
    $("#s-anhalten").hidden = false;
    toast("Läuft …");
    ladeProtokolle();
  } catch (e) { toast(e.message, true); }
};

$("#s-anhalten").onclick = async () => {
  // vor der Antwort: kam sie erst nach dem Ende des Laufs, war „Anhalten“ beim nächsten Lauf gesperrt
  $("#s-anhalten").disabled = true;
  $("#s-anhalten").textContent = "Wird angehalten …";
  try {
    await api("/api/sortieren/stop", { method: "POST" });
  } catch (e) {
    $("#s-anhalten").disabled = false;
    $("#s-anhalten").textContent = "Anhalten";
    toast(e.message, true);
  }
};

let protokollNr = 0, protokollTimer = null, protokollHtml = null;
async function ladeProtokolle() {
  const nr = ++protokollNr;
  clearTimeout(protokollTimer);
  const r = await api("/api/protokolle");
  if (nr !== protokollNr) return;  // inzwischen neu abgefragt
  // Aussortieren, Retten oder Rückgängig läuft: weiterfragen, bis das Ergebnis dasteht (Sortieren meldet status())
  if (r.protokolle.some((p) => p.aussortieren || p.zurueck_laeuft)) {
    protokollTimer = setTimeout(() => { if ($("#ansicht-sortieren").classList.contains("aktiv")) ladeProtokolle().catch(() => {}); }, 1000);
  }
  const html = r.protokolle.length ? r.protokolle.map((p) =>
    `<div class="protokoll ${p.rueckgaengig ? "zurueck" : ""}"><div><b>${esc(datumText(p.zeit))}</b><br><span class="hinweis">${esc(p.beschreibung.replace(/\b1 Dateien$/, "1 Datei"))}</span></div>
      ${p.rueckgaengig ? "<span class='hinweis'>rückgängig gemacht</span>" : p.laeuft ? "<span class='hinweis'>läuft gerade</span>" : p.zurueck_laeuft || S.zurueckLaeuft === p.id ? "<span class='hinweis'>Wird zurückgenommen …</span>" : `<button class="knopf leicht" data-p="${p.id}" data-art="${esc(p.beschreibung)}">Rückgängig</button>`}</div>`).join("")
    : `<div class="hinweis">Noch keine Läufe.</div>`;
  if (html === protokollHtml) return;  // unverändert: Fokus und Klicks nicht verlieren
  protokollHtml = html;
  $("#protokolle").innerHTML = html;
  $$("#protokolle [data-p]").forEach((b) => b.onclick = async () => {
    // Doppelklick: sonst kam dieselbe Rückfrage zweimal hintereinander. Bei großen Läufen dauert das Nachsehen.
    if (S.zurueckFrage) return;
    S.zurueckFrage = true;
    b.textContent = "Wird geprüft …";
    try {
      const v = await api(`/api/protokolle/${b.dataset.p}/rueckgaengig`, { method: "POST" })
        .finally(() => { b.textContent = "Rückgängig"; });
      const probleme = v.probleme || [], nProbleme = Math.max(v.probleme_anzahl || 0, probleme.length);
      // ein früherer Versuch hat alles, was noch da ist, schon zurückgelegt: nur noch abschließen
      const nurAbschliessen = !v.anzahl && v.schon_zurueck && !v.fehlgeschlagen;
      if (!v.anzahl && !nurAbschliessen) {
        // nichts lässt sich zurücknehmen: nicht so tun als ob, der Lauf bleibt offen
        await mitteilung("Nichts zurückzunehmen", (probleme.length ? "Von diesem Lauf lässt sich gerade nichts zurücknehmen:<br>"
          + meldungenHtml(probleme, nProbleme, 10)
          : "Dieser Lauf hat keine Dateien verändert."));
        return;
      }
      if (await dateienGesperrt("rueckgaengig")) return;
      const ok = nurAbschliessen || await frage("Lauf rückgängig machen?", `${v.anzahl.toLocaleString("de")} ${v.anzahl === 1 ? "Schritt wird" : "Schritte werden"} zurückgenommen.${probleme.length ? `<br><br>${nProbleme === 1 ? "1 Eintrag wird" : `${nProbleme.toLocaleString("de")} Einträge werden`} übersprungen:<br>${meldungenHtml(probleme, nProbleme, 10)}` : ""}`, "Rückgängig machen");
      S.zurueckFrage = false;
      if (!ok) return;
      if (S.zurueckLaeuft) { toast("Es wird gerade schon ein Lauf zurückgenommen."); return; }
      // kein doppelter Klick während des Laufs, auch nicht nach einem Wechsel der Ansicht (dann neu gezeichnet)
      S.zurueckLaeuft = +b.dataset.p;
      // danach immer neu zeichnen: blieb der Lauf offen, sah die Liste unverändert aus, und der Knopf stand für immer
      // gesperrt auf „Wird zurückgenommen …“
      protokollHtml = null;
      b.disabled = true;
      b.textContent = "Wird zurückgenommen …";
      const erg = await api(`/api/protokolle/${b.dataset.p}/rueckgaengig?echt=true`, { method: "POST" })
        .finally(() => { S.zurueckLaeuft = null; });
      const teils = erg.fehlgeschlagen || erg.verloren;
      // Übersprungenes (z. B. von Hand weggelegte Dateien) nennen: „Rückgängig gemacht“ klang, als wäre alles zurück
      const ausgelassen = erg.probleme_anzahl ? `, ${anzahlText(erg.probleme_anzahl, "Eintrag", "Einträge")} übersprungen` : "";
      toast(!erg.anzahl && !(erg.schon_zurueck && !teils) ? "Nichts zurückgeholt" : teils ? "Nur teilweise rückgängig gemacht" : `Rückgängig gemacht${ausgelassen}`, !!teils);
      if (erg.fehlgeschlagen) {
        // z. B. Datei in einem anderen Programm offen oder Laufwerk abgezogen: der Lauf bleibt offen
        const fehler = (erg.probleme || []).filter((t) => /^Fehler[ :]/.test(t));
        mitteilung("Nicht alles ließ sich zurücklegen",
          `${erg.fehlgeschlagen.toLocaleString("de")} ${erg.fehlgeschlagen === 1 ? "Schritt ist" : "Schritte sind"} gescheitert:<br>`
          + fehler.slice(0, 10).map(esc).join("<br>")
          + "<br><br>Der Lauf bleibt in der Liste. Ist das Problem behoben (Programm geschlossen, Laufwerk wieder da), "
          + "holt ein zweiter Klick auf „Rückgängig“ den Rest zurück.");
      }
      if (erg.verloren) {
        mitteilung("Nicht alles ließ sich zurückholen", `${erg.verloren.toLocaleString("de")} ${erg.verloren === 1 ? "Datei liegt" : "Dateien liegen"} nicht mehr im Papierkorb (geleert?):<br>`
          + (erg.probleme || []).filter((t) => t.startsWith("Nicht mehr im Papierkorb")).slice(0, 10).map((t) => esc(t.replace(/^[^:]*: /, ""))).join("<br>"));
      }
      if (/^(Dubletten|Kaputte Dateien) aussortiert/.test(b.dataset.art || "") || erg.nicht_im_index) {
        // aussortierte Bilder wurden aus dem Index genommen: zurückgelegt nimmt der Index sie wieder auf
        await api("/api/index/start", { method: "POST" }).catch(() => {});
        if (!teils && erg.anzahl) toast(`Rückgängig gemacht${ausgelassen}. Die Bilder werden wieder in den Index aufgenommen …`);
        status();
      }
      if (!S.sortiertLaeuft) {  // das alte Ergebnis gilt nicht mehr
        sortierVorschauStand = null;
        $("#s-ergebnis-titel").textContent = "Vorschau";
        $("#s-ergebnis").textContent = "Noch keine Vorschau.";
      }
      ladeProtokolle();
      ergebnisNeu();
    } catch (e) { b.disabled = false; b.textContent = "Rückgängig"; toast(e.message, true); ladeProtokolle().catch(() => {}); }
    finally { S.zurueckFrage = false; }
  });
}

/* ------------------------------------------------------------ Dubletten */

// Dateien wurden verschoben, umbenannt oder zurückgelegt: Suchergebnis neu holen, Auswahl behalten.
// Eine Suche per Foto nicht verwerfen, sondern neu stellen.
function ergebnisNeu() {
  if (S.fotoLaeuft) return;  // gleich kommen ohnehin neue Treffer
  if (S.bildSuche && S.fotoAnfrage) fotoSuche(S.fotoAnfrage, true).catch(() => suchen());
  else suchen(false, true);
}

// Bestand oder Einordnung hat sich geändert: Filterauswahl und Suchergebnis nachführen
async function trefferAuffrischen() {
  if (await ladeFilter().catch(() => false)) filterGeaendert(); else ergebnisNeu();
}

// Indexlauf oder Sortieren fertig, während Dubletten oder Kaputte Dateien offen sind: Liste mit neuen Pfaden holen.
// Mit den alten Ordnern traf „Gewählte Ordner bereinigen“ nur noch einen Teil der angekündigten Dateien
function aussortierAnsichtNeu() {
  if ($("#ansicht-dubletten").classList.contains("aktiv")) ladeDubletten().catch(() => {});
  if ($("#ansicht-kaputt").classList.contains("aktiv")) ladeKaputt().catch(() => {});
}

// aussortierte Bilder sind nicht mehr im Index: Suchergebnis und Zähler sonst veraltet.
// Eine Suche per Foto bleibt bestehen, die aussortierten Bilder fallen nur heraus.
function ergebnisOhne(ids) {
  if (S.bildSuche) {
    const weg = new Set(ids), vorher = S.bilder;
    S.bilder = S.bilder.filter((b) => !weg.has(b.id));
    S.gesamt = S.bilder.length;
    weg.forEach((i) => S.gewaehlt.delete(i));
    const fokusWeg = weg.has(S.fokus);  // seine Details nicht stehen lassen
    if (fokusWeg) S.fokus = fokusNachbar(vorher);
    zeichneErgebnis();
    if (fokusWeg && S.modus === "liste" && S.fokus) zeigeDetail(S.fokus);
  } else suchen(false, true);
}

// anzeigen: Gruppen erst nach Klick auf „Ergebnis anzeigen“ laden (bei zehntausenden Gruppen dauert das)
const D = { gruppen: [], wahl: new Map(), timer: null, abruf: 0, ordnerWeg: new Set(), anzeigen: false, stand: null };

function gbText(n) {
  return n >= 1073741824 ? `${(n / 1073741824).toLocaleString("de", { maximumFractionDigits: 1 })} GB` : groesseText(n);
}

// Ziel und Quarantäne-Ordner gelten für Dubletten und Kaputte Dateien gemeinsam: nur einmal vom Server übernehmen,
// sonst verwarf das erste Öffnen der zweiten Ansicht, was in der ersten gerade eingestellt wurde
let aussortierZielGeladen = false;
function aussortierZielLaden(d) {
  if (!aussortierZielGeladen) {
    const ziel = d.ziel === "papierkorb" && d.papierkorb ? "papierkorb" : "quarantaene";
    ["d", "k"].forEach((a) => {
      $(`input[name=${a}-ziel][value=${ziel}]`).checked = true;
      $(`#${a}-quarantaene`).value = d.quarantaene;
    });
    aussortierZielGeladen = true;
  }
  ["d", "k"].forEach((a) => {
    // leer gelassen: der Server nimmt den Standardordner, dann auch hier zeigen
    if (!$(`#${a}-quarantaene`).value.trim()) $(`#${a}-quarantaene`).value = d.quarantaene;
    $(`#${a}-papierkorb-wahl`).hidden = !d.papierkorb;
  });
  dublettenFelder();
  kaputtFelder();
}

// Abfrage während der Suche gescheitert (Server kurz überlastet): später weiterfragen. Sonst blieb der Fortschritt
// stehen, „Anhalten“ stand weiter da, und das Ergebnis erschien nie.
function dubSpaeter() {
  clearTimeout(D.timer);
  D.timer = setTimeout(() => ladeDubletten().catch(dubSpaeter), 3000);
}

async function ladeDubletten() {
  const nr = ++D.abruf;
  let d = await api("/api/dubletten");
  if (D.anzeigen && !d.status.laeuft && !d.arbeitet && d.ergebnis) d = await api("/api/dubletten?gruppen=true");
  if (!d.status.laeuft) vorschauStandSetzen(d.vorschau_stand);
  if (nr !== D.abruf) return;  // inzwischen neu abgefragt: diese Antwort zeigte wieder den alten Stand
  aussortierZielLaden(d);
  zeigeDublettenStatus(d);
}

function dublettenFelder() { $("#d-quarantaene-feld").hidden = $("input[name=d-ziel]:checked").value !== "quarantaene"; }
$$("input[name=d-ziel]").forEach((r) => r.onchange = () => {
  dublettenFelder();
  $(`input[name=k-ziel][value=${r.value}]`).checked = true;
  kaputtFelder();
});
$("#d-quarantaene-waehlen").onclick = () => ordnerWaehlen("#d-quarantaene");
// Dubletten und Kaputte Dateien teilen sich Ziel und Quarantäne-Ordner: beide Ansichten gleich halten,
// sonst schriebe die andere Ansicht beim nächsten Aussortieren ihren alten Wert zurück
function quarantaeneAbgleichen(von, nach) {
  $(nach).value = $(von).value;
}
$("#d-quarantaene").addEventListener("input", () => quarantaeneAbgleichen("#d-quarantaene", "#k-quarantaene"));

// Woher das Aufnahmedatum stammt, in Worten
function datumQuelle(q) {
  if (!q) return "";
  return `(${esc({ exif: "Kamera", dateiname: "aus dem Dateinamen", dateidatum: "Dateidatum", metadaten: "Metadaten", manuell: "von Hand" }[q] || q)})`;
}

function zeigeDublettenStatus(d) {
  const st = d.status;
  clearTimeout(D.timer);
  if (!st.laeuft) D.haelt = false;
  $("#d-suchen").disabled = !!D.haelt;
  $("#d-suchen").textContent = st.laeuft ? (D.haelt ? "Wird angehalten …" : "Anhalten") : (d.ergebnis ? "Erneut suchen" : "Dubletten suchen");
  $("#d-balken-box").hidden = !st.laeuft;
  $("#d-balken").style.width = st.gesamt ? `${(100 * st.fertig) / st.gesamt}%` : "4%";
  D.sucht = st.laeuft;
  const lief = D.fremd;
  D.fremd = (!st.laeuft && d.arbeitet) || "";
  if (D.arbeitet || D.fremd) {
    // Es wird aussortiert, gerettet oder zurückgenommen, auch nach dem Neuladen der Seite oder in einem zweiten
    // Fenster: sonst stand hier das Ergebnis von vorher mit freien Knöpfen, und nichts änderte sich mehr
    $("#d-suchen").disabled = true;
    $("#d-anzeigen").hidden = true;
    dubSperren();
    D.timer = setTimeout(() => ladeDubletten().catch(dubSpaeter), 1000);
    return;
  }
  if (lief) ergebnisNeu();
  if (st.laeuft) {
    dubSperren();
    $("#d-anzeigen").hidden = true;  // erst nach der Suche wieder, dann mit dem neuen Ergebnis
    $("#d-meldung").textContent = `${st.meldung} ${st.gesamt ? `${st.fertig.toLocaleString("de")} / ${st.gesamt.toLocaleString("de")}` : ""}`;
    D.timer = setTimeout(() => ladeDubletten().catch(dubSpaeter), 800);
    return;
  }
  if (st.phase === "fehler") $("#d-meldung").textContent = st.meldung;
  $("#d-anzeigen").hidden = !d.ergebnis || d.mit_gruppen || d.ergebnis.anzahl === 0;
  if (!d.ergebnis) {
    // Index zurückgesetzt (z. B. in einem zweiten Fenster): alte Gruppen nicht stehen lassen
    if (st.phase !== "fehler") $("#d-meldung").textContent = "Noch nicht gesucht. Die Suche nutzt den vorhandenen Index, es wird nichts neu analysiert.";
    $("#d-zaehler").innerHTML = $("#d-gruppen").innerHTML = "";
    $("#d-sammel").hidden = $("#d-ordner-karte").hidden = true;
    D.gruppen = [];
    return;
  }
  if (!d.mit_gruppen) {
    // nur die Zahlen: Gruppen und Vorschaubilder erst auf Knopfdruck
    const e = d.ergebnis;
    if (st.phase !== "fehler") $("#d-meldung").textContent = (e.abgebrochen
      ? `Die Suche vom ${datumText(e.zeit)} wurde vor dem Ende angehalten, das Ergebnis ist unvollständig`
        + (e.anzahl ? ` (${e.anzahl.toLocaleString("de")} ${e.anzahl === 1 ? "Gruppe" : "Gruppen"} bis dahin).` : ".")
        + " Für alle Dubletten „Erneut suchen“."
      : `Letztes Ergebnis vom ${datumText(e.zeit)}`
        + (e.anzahl === 0 ? ": keine Dubletten." : e.anzahl != null ? `: ${e.anzahl.toLocaleString("de")} ${e.anzahl === 1 ? "Gruppe" : "Gruppen"}.` : ".")
        + (st.phase === "angehalten" ? " Die letzte Suche wurde angehalten." : "")
        + (e.anzahl === 0 ? " Neue Dubletten findet „Erneut suchen“." : " Zum Durchsehen „Ergebnis anzeigen“ klicken."))
      + (e.zurueckgelegt ? " Seitdem wurden aussortierte Dateien zurückgelegt: „Erneut suchen“ bezieht sie wieder ein." : "");
    $("#d-zaehler").innerHTML = e.anzahl != null ? `
      <div><b>${e.anzahl.toLocaleString("de")}</b>${e.anzahl === 1 ? "Gruppe" : "Gruppen"}</div>
      <div><b>${e.exakt.toLocaleString("de")}</b>exakt gleich</div>
      <div><b>${(e.anzahl - e.exakt).toLocaleString("de")}</b>ähnlich</div>` : "";
    $("#d-anzeigen").disabled = false;
    $("#d-anzeigen").textContent = "Ergebnis anzeigen";
    $("#d-sammel").hidden = true;
    $("#d-ordner-karte").hidden = true;
    $("#d-gruppen").innerHTML = "";
    D.gruppen = [];
    return;
  }
  if (d.ergebnis) {
    if (st.phase !== "fehler") $("#d-meldung").textContent = `Stand ${datumText(d.ergebnis.zeit)}.${st.phase === "angehalten" || d.ergebnis.abgebrochen ? " Die Suche wurde vor dem Ende angehalten, das Ergebnis ist unvollständig." : ""}`
      + (d.ergebnis.gespeichert ? " Gespeichertes Ergebnis, bereits aussortierte oder verschobene Bilder sind herausgenommen. Neue Dubletten findet „Erneut suchen“." : "")
      + (d.ergebnis.zurueckgelegt ? " Seitdem wurden aussortierte Dateien zurückgelegt: „Erneut suchen“ bezieht sie wieder ein." : "");
    D.gruppen = d.ergebnis.gruppen;
    D.zurueckgelegt = !!d.ergebnis.zurueckgelegt;
    // Auswahl merken, solange die Gruppe noch da ist. Ein neues Suchergebnis vergibt die Nummern neu: dann von
    // vorn. Erst hier leeren, nicht beim Start der Suche: bis dahin sind die alten Gruppen noch bedienbar.
    if (D.stand !== d.ergebnis.zeit) { D.wahl = new Map(); D.stand = d.ergebnis.zeit; }
    const neu = new Map();
    const ohneWahl = [];
    D.gruppen.forEach((g) => {
      const alt = D.wahl.get(g.nr);
      if (!alt) ohneWahl.push(g);
      const ids = new Set(g.bilder.map((b) => b.id));
      const k = alt ? new Set([...alt].filter((i) => ids.has(i))) : null;
      const vorschlag = g.bilder.filter((b) => b.behalten).map((b) => b.id);
      // nie eine Gruppe ganz zum Aussortieren vorschlagen, auch wenn der Vorschlag fehlt
      neu.set(g.nr, k && k.size ? k : new Set(vorschlag.length ? vorschlag : [g.bilder[0].id]));
    });
    D.wahl = neu;
    if (D.gruppen.length) D.hatte = D.stand;
    // gewählte Ordner, in denen keine Dubletten mehr liegen, vergessen
    const ordnerDa = new Set(D.gruppen.flatMap((g) => g.bilder.map((b) => b.ordner)));
    D.ordnerWeg = new Set([...D.ordnerWeg].filter((o) => ordnerDa.has(o)));
    // neue Gruppen (z. B. nach „Erneut suchen“): Ordnerwahl anwenden, sonst gälte für sie der Vorschlag
    // und „Gewählte Ordner bereinigen“ träfe auch Dateien in nicht gewählten Ordnern
    if (D.ordnerWeg.size) dubOrdnerAnwenden(ohneWahl.filter(dubImOrdner));
    zeichneDubletten();
  }
}

function dubAngezeigt() {
  const f = $("#d-filter").value;
  if (f === "ordner") return D.gruppen.filter(dubImOrdner);
  return D.gruppen.filter((g) => !f || g.art === f);
}

function dubImOrdner(g) { return g.bilder.some((b) => D.ordnerWeg.has(b.ordner)); }

/* Auswahl nach Ordnern: Bilder in gewählten Ordnern aussortieren, alle anderen behalten.
   Liegt die ganze Gruppe in gewählten Ordnern, bleibt das vorgeschlagene Bild (sonst das erste)
   erhalten: von jeder Gruppe bleibt immer mindestens ein Exemplar. Gruppen ohne gewählten Ordner
   gehen auf den Vorschlag zurück. */
function dubOrdnerAnwenden(gruppen) {
  gruppen.forEach((g) => {
    let k;
    if (!dubImOrdner(g)) k = g.bilder.filter((b) => b.behalten).map((b) => b.id);
    else {
      k = g.bilder.filter((b) => !D.ordnerWeg.has(b.ordner)).map((b) => b.id);
      if (!k.length) k = [(g.bilder.find((b) => b.behalten) || g.bilder[0]).id];
    }
    if (!k.length) k = [g.bilder[0].id];
    D.wahl.set(g.nr, new Set(k));
  });
}

/* Übersicht: je Ordner, wie viele Dubletten dort liegen und wie viele davon aussortiert würden */
function dubOrdnerListe() {
  const m = new Map();
  // bei „Nur gewählte Ordner“ trotzdem alle Ordner zeigen, sonst ließe sich nichts dazuwählen
  const basis = $("#d-filter").value === "ordner" ? D.gruppen : dubAngezeigt();
  basis.forEach((g) => {
    const k = D.wahl.get(g.nr);
    const hier = new Map();
    g.bilder.forEach((b) => {
      let o = m.get(b.ordner);
      if (!o) { o = { ordner: b.ordner, id: b.id, dateien: 0, gruppen: 0, weg: 0, wegBytes: 0, bytes: 0, allein: 0 }; m.set(b.ordner, o); }
      o.dateien++;
      o.bytes += b.groesse;
      if (!k.has(b.id)) { o.weg++; o.wegBytes += b.groesse; }
      hier.set(b.ordner, (hier.get(b.ordner) || 0) + 1);
    });
    hier.forEach((n, ordner) => {
      const o = m.get(ordner);
      o.gruppen++;
      if (n === g.bilder.length) o.allein++;  // alle Kopien der Gruppe liegen in diesem Ordner
    });
  });
  return [...m.values()].sort((a, b) => b.dateien - a.dateien || a.ordner.localeCompare(b.ordner));
}

function zeichneOrdner() {
  $("#d-ordner-karte").hidden = !D.gruppen.length;
  if (!D.gruppen.length) return;
  const alle = dubOrdnerListe();
  const such = $("#d-ordner-suche").value.trim().toLowerCase();
  const liste = such ? alle.filter((o) => o.ordner.toLowerCase().includes(such)) : alle;
  // gewählte Ordner immer oben zeigen, auch wenn sie nicht zum Filter passen
  const gewaehlt = alle.filter((o) => D.ordnerWeg.has(o.ordner) && !liste.includes(o));
  const zeigen = [...gewaehlt, ...liste.slice(0, 300)];
  $("#d-ordner").innerHTML = `<div class="d-ordner-zeile kopf"><span></span><span>Ordner</span><span>Dubletten</span><span>Gruppen</span><span>Aussortieren</span><span></span></div>`
    + zeigen.map((o) => `<label class="d-ordner-zeile ${D.ordnerWeg.has(o.ordner) ? "gewaehlt" : ""}" title="${esc(o.ordner)}">
      <input type="checkbox" data-ordner="${esc(o.ordner)}" ${D.ordnerWeg.has(o.ordner) ? "checked" : ""}>
      <span class="d-ordner-pfad">${esc(o.ordner)}${o.allein ? `<small class="hinweis"> · ${o.allein} ${o.allein === 1 ? "Gruppe liegt" : "Gruppen liegen"} nur hier</small>` : ""}</span>
      <span><b>${o.dateien.toLocaleString("de")}</b> <small class="hinweis">${gbText(o.bytes)}</small></span>
      <span>${o.gruppen.toLocaleString("de")}</span>
      <span class="${o.weg ? "d-ordner-weg" : "hinweis"}">${o.weg ? `${o.weg.toLocaleString("de")} · ${gbText(o.wegBytes)}` : "–"}</span>
      <button class="knopf leicht klein" data-ordner-explorer="${o.id}" title="Im Explorer zeigen">Öffnen</button>
    </label>`).join("")
    + (liste.length > 300 ? `<div class="hinweis">… und ${(liste.length - 300).toLocaleString("de")} weitere Ordner. Zum Eingrenzen oben filtern.</div>` : "")
    + (!zeigen.length ? `<div class="hinweis">Kein Ordner passt zum Filter.</div>` : "");
  const gr = dubOrdnerGruppen();
  const weg = gr.flatMap(dubWegOrdner);
  const nurHier = gr.filter((g) => g.bilder.every((b) => D.ordnerWeg.has(b.ordner))).length;
  $("#d-ordner-info").innerHTML = D.ordnerWeg.size
    ? `${D.ordnerWeg.size.toLocaleString("de")} Ordner gewählt, ${anzahlText(gr.length, "Gruppe", "Gruppen")} betroffen.`
      + (nurHier ? ` Bei ${nurHier.toLocaleString("de")} ${nurHier === 1 ? "Gruppe liegen" : "Gruppen liegen"} alle Kopien in gewählten Ordnern: dort bleibt je eine erhalten.` : "")
    : `${anzahlText(alle.length, "Ordner enthält", "Ordner enthalten")} Dubletten.`;
  $("#d-ordner-bereinigen").textContent = `Gewählte Ordner bereinigen (${anzahlText(weg.length, "Datei", "Dateien")})`;
  $("#d-ordner-bereinigen").disabled = !weg.length;
  $("#d-ordner-leeren").hidden = !D.ordnerWeg.size;
}

function dubOrdnerGruppen() {
  const f = $("#d-filter").value;
  return D.gruppen.filter((g) => dubImOrdner(g) && (f === "ordner" || !f || g.art === f));
}

// „Gewählte Ordner bereinigen“ fasst nur Dateien in diesen Ordnern an, auch wenn von Hand mehr markiert ist
function dubWegOrdner(g) { return dubWeg(g).filter((b) => D.ordnerWeg.has(b.ordner)); }

function dubWeg(g) { const k = D.wahl.get(g.nr); return g.bilder.filter((b) => !k.has(b.id)); }

function zeichneDubletten() {
  const gr = dubAngezeigt();
  const wegAlle = gr.flatMap($("#d-filter").value === "ordner" ? dubWegOrdner : dubWeg);
  const exakt = D.gruppen.filter((g) => g.art === "exakt").length;
  $("#d-zaehler").innerHTML = D.gruppen.length ? `
    <div><b>${D.gruppen.length.toLocaleString("de")}</b>${D.gruppen.length === 1 ? "Gruppe" : "Gruppen"}</div>
    <div><b>${exakt.toLocaleString("de")}</b>exakt gleich</div>
    <div><b>${(D.gruppen.length - exakt).toLocaleString("de")}</b>ähnlich</div>
    <div><b>${gbText(wegAlle.reduce((s, b) => s + b.groesse, 0))}</b>frei durch Aussortieren</div>` : "";
  $("#d-sammel").hidden = !D.gruppen.length;
  $("#d-alle").textContent = `Alle angezeigten bereinigen (${anzahlText(wegAlle.length, "Datei", "Dateien")})`;
  $("#d-alle").disabled = !wegAlle.length;
  zeichneOrdner();
  dubSperren();
  if (!D.gruppen.length) {
    // nach dem Bereinigen der letzten Gruppe hieß es, es seien keine gefunden worden
    $("#d-gruppen").innerHTML = `<div class="karte hinweis">${D.zurueckgelegt ? "Keine Gruppen mehr in der Liste. Die zurückgelegten Dateien findet „Erneut suchen“." : D.hatte === D.stand ? "Alle Gruppen sind erledigt. Neue Dubletten findet „Erneut suchen“." : "Keine Dubletten gefunden."}</div>`;
    return;
  }
  if (!gr.length) {
    const f = $("#d-filter").value;
    $("#d-gruppen").innerHTML = `<div class="karte hinweis">${f === "ordner" ? "Keine Gruppen in gewählten Ordnern. Oben unter „Ordner mit Dubletten“ Ordner anhaken." : `Keine ${f === "exakt" ? "exakt gleichen" : "ähnlichen"} Gruppen.`} `
      + `Unter „Alle Gruppen“ sind ${D.gruppen.length.toLocaleString("de")} zu sehen.</div>`;
    return;
  }
  // bei sehr vielen Gruppen nur die ersten zeichnen; „Alle angezeigten“ gilt trotzdem für alle
  const zeigen = gr.slice(0, 150);
  $("#d-gruppen").innerHTML = zeigen.map((g) => {
    const k = D.wahl.get(g.nr);
    const maxPx = Math.max(...g.bilder.map((b) => (b.breite || 0) * (b.hoehe || 0)));
    const weg = dubWeg(g);
    return `<div class="d-gruppe" data-nr="${g.nr}">
      <div class="d-kopf"><div><span class="d-art ${g.art}">${g.art === "exakt" ? "Exakt gleich" : "Ähnlich"}</span>
        <span class="hinweis">Vorschlag behalten: ${esc(g.gruende.join(", "))}</span></div>
        <div class="zeile"><span class="hinweis">${weg.length} aussortieren · ${gbText(weg.reduce((s, b) => s + b.groesse, 0))}</span>
          <button class="knopf" data-bereinigen="${g.nr}" ${weg.length && k.size && !D.arbeitet && !D.fremd && !D.sucht ? "" : "disabled"}>Gruppe bereinigen</button></div></div>
      <div class="d-bilder">${g.bilder.map((b) => {
        const beh = k.has(b.id);
        const px = (b.breite || 0) * (b.hoehe || 0);
        return `<div class="d-bild ${beh ? "behalten" : "weg"}" data-id="${b.id}" tabindex="0" role="button" aria-pressed="${beh}" title="Klick: behalten / aussortieren · Doppelklick: groß ansehen">
          <img src="${vorschauUrl(b.id)}" loading="lazy" alt="">
          <div class="d-info"><b>${esc(b.name)}</b><span class="hinweis">${esc(b.ordner)}</span>
            <span class="${px === maxPx && px ? "d-besser" : ""}">${b.breite && b.hoehe ? `${b.breite} × ${b.hoehe}` : "Größe unbekannt"} · ${groesseText(b.groesse)}</span>
            <span>${esc(datumText(b.datum))} <span class="hinweis">${datumQuelle(b.datum_quelle)}</span></span>
            ${b.beschaedigt ? `<span class="d-beschaedigt" title="Diese Datei ist beschädigt (siehe Kaputte Dateien). Besser eine andere Fassung behalten.">⚠ beschädigt</span>` : ""}
            ${b.kamera ? `<span class="hinweis">${esc(b.kamera)}</span>` : ""}</div>
          <div class="d-status"><span>${beh ? "✓ Behalten" : "✕ Aussortieren"}</span><button data-explorer="${b.id}" title="Im Explorer zeigen">Ordner öffnen</button></div>
        </div>`;
      }).join("")}</div></div>`;
  }).join("") + (gr.length > zeigen.length ? `<div class="hinweis">… und ${anzahlText(gr.length - zeigen.length, "weitere Gruppe", "weitere Gruppen")}. „Alle angezeigten bereinigen“ gilt auch dafür.</div>` : "");
}

// während des Aussortierens (dauert bei vielen Dateien oder auf ein anderes Laufwerk): Knöpfe sperren
// Ebenso während einer neuen Suche: der Server lehnt es dann ab, und danach gelten andere Gruppen.
function dubSperren() {
  if (!D.arbeitet && !D.fremd && !D.sucht) return;
  $$("#d-alle, #d-ordner-bereinigen, #d-gruppen [data-bereinigen]").forEach((b) => b.disabled = true);
  if (D.arbeitet || D.fremd) $("#d-meldung").textContent = D.fremd || "Dateien werden aussortiert …";
}

// „Ist in Ordnung“: der Server schlägt für Gruppen mit diesen Bildern neu vor, was bleibt. Die alte Auswahl beruhte
// noch auf „beschädigt“
function dubOhneWarnung(ids) {
  D.gruppen.filter((g) => g.bilder.some((b) => b.beschaedigt && ids.includes(b.id))).forEach((g) => D.wahl.delete(g.nr));
}

$("#d-filter").onchange = zeichneDubletten;
$("#d-ordner-suche").oninput = () => { zeichneOrdner(); dubSperren(); };
$("#d-ordner").addEventListener("click", (ev) => {
  const ex = ev.target.closest("[data-ordner-explorer]");
  if (!ex) return;
  ev.preventDefault();
  api(`/api/bilder/${ex.dataset.ordnerExplorer}/explorer`, { method: "POST" }).catch((e) => toast(e.message, true));
});
$("#d-ordner").addEventListener("change", (ev) => {
  const cb = ev.target.closest("[data-ordner]");
  if (!cb) return;
  const o = cb.dataset.ordner;
  if (cb.checked) D.ordnerWeg.add(o); else D.ordnerWeg.delete(o);
  dubOrdnerAnwenden(D.gruppen.filter((g) => g.bilder.some((b) => b.ordner === o)));
  zeichneDubletten();
  // die Liste ist neu gezeichnet: Fokus zurück, sonst geht es mit Tab und Leertaste nicht weiter
  $$("#d-ordner [data-ordner]").find((x) => x.dataset.ordner === o)?.focus({ preventScroll: true });
});
$("#d-ordner-leeren").onclick = () => {
  const betroffen = D.gruppen.filter(dubImOrdner);
  D.ordnerWeg.clear();
  dubOrdnerAnwenden(betroffen);
  zeichneDubletten();
};
$("#d-ordner-bereinigen").onclick = () => dubBereinigen(dubOrdnerGruppen(), true);

$("#d-gruppen").addEventListener("click", (ev) => {
  const ex = ev.target.closest("[data-explorer]");
  if (ex) { ev.stopPropagation(); api(`/api/bilder/${ex.dataset.explorer}/explorer`, { method: "POST" }).catch((e) => toast(e.message, true)); return; }
  const knopf = ev.target.closest("[data-bereinigen]");
  if (knopf) { dubBereinigen(D.gruppen.filter((g) => g.nr === +knopf.dataset.bereinigen)); return; }
  const kachel = ev.target.closest(".d-bild");
  if (!kachel) return;
  const g = D.gruppen.find((x) => x.nr === +kachel.closest(".d-gruppe").dataset.nr);
  const k = D.wahl.get(g.nr), id = +kachel.dataset.id;
  // Doppelklick: groß ansehen. Nicht über „dblclick“: der erste Klick zeichnet die Kacheln neu, danach meldet der
  // Browser keinen Doppelklick mehr. Der zweite Klick stellt zugleich die Auswahl von vorher wieder her.
  if (ev.detail === 2 && D.klick === id) vollbildZeigen(ansichtUrl(id, 3000));
  D.klick = id;
  if (k.has(id)) {
    if (k.size === 1) { if (ev.detail < 2) toast("Mindestens ein Bild der Gruppe bleibt erhalten."); return; }
    k.delete(id);
  } else k.add(id);
  zeichneDubletten();
});
// mit Tab erreichbar, Leertaste oder Eingabe schaltet um wie ein Klick
$("#d-gruppen").addEventListener("keydown", (ev) => {
  if ((ev.key !== " " && ev.key !== "Enter") || !ev.target.matches(".d-bild")) return;
  ev.preventDefault();
  if (ev.repeat) return;
  const id = ev.target.dataset.id, nr = ev.target.closest(".d-gruppe").dataset.nr;
  ev.target.click();
  $(`#d-gruppen [data-nr="${nr}"] .d-bild[data-id="${id}"]`)?.focus({ preventScroll: true });  // neu gezeichnet
});

// teil: nur die Kopien in gewählten Ordnern aussortieren. Bleiben in einer Gruppe danach noch mehrere
// Kopien übrig (in anderen Ordnern), soll die Gruppe sichtbar bleiben, statt als erledigt zu verschwinden.
async function dubBereinigen(gruppen, teil = false) {
  const ordner = [...D.ordnerWeg];
  const wegVon = teil ? dubWegOrdner : dubWeg;
  const auftrag = gruppen.map((g) => ({ nr: g.nr, behalten: [...D.wahl.get(g.nr)], weg: wegVon(g).map((b) => b.id), ...(teil ? { teil: true, ordner } : {}) }))
    .filter((g) => g.weg.length && g.behalten.length);
  const n = auftrag.reduce((s, g) => s + g.weg.length, 0);
  if (!n) return;
  gruppen = gruppen.filter((g) => wegVon(g).length);  // Gruppen, in denen alles behalten wird, nicht mitzählen
  const stand = D.stand;
  const ziel = $("input[name=d-ziel]:checked").value;
  const quarantaene = pfadAus("#d-quarantaene");
  const bytes = gruppen.flatMap(wegVon).reduce((s, b) => s + b.groesse, 0);
  const ort = ziel === "papierkorb" ? "in den Windows-Papierkorb gelegt." : `in den Quarantäne-Ordner verschoben:<br><span class="hinweis">${esc(quarantaene || "Standardordner „dubletten-quarantaene“ im Datenordner")}</span>`;
  const aehnlich = gruppen.filter((g) => g.art === "aehnlich").length;
  try { if (await dateienGesperrt("dubletten")) return; } catch (e) { toast(e.message, true); return; }
  const ok = await frage(gruppen.length > 1 ? `${gruppen.length.toLocaleString("de")} Gruppen bereinigen?` : "Gruppe bereinigen?",
    `<b>${n.toLocaleString("de")}</b> ${n === 1 ? "Datei" : "Dateien"} (${gbText(bytes)}) ${n === 1 ? "wird" : "werden"} ${ort}<br><br>Je Gruppe bleibt das grün markierte Bild an seinem Platz.`
    + (aehnlich && gruppen.length > 1 ? `<br>${anzahlText(aehnlich, "Gruppe ist", "Gruppen sind")} nur ähnlich, nicht exakt gleich. Am besten vorher kurz durchsehen.` : "")
    + `<br>Rückgängig unter „Sortieren → Bisherige Läufe“.`, "Bereinigen");
  if (!ok || D.arbeitet) return;
  D.arbeitet = true;
  dubSperren();
  try {
    const r = await api("/api/dubletten/bereinigen", { json: { ziel, quarantaene, gruppen: auftrag, stand } });
    D.arbeitet = false;
    // übrig gebliebene Gruppen bekommen den neuen Vorschlag des Servers statt der alten Auswahl
    if (teil) auftrag.forEach((g) => D.wahl.delete(g.nr));
    const m = r.erledigt.length;
    if (m) toast(`${m.toLocaleString("de")} ${m === 1 ? "Datei" : "Dateien"} aussortiert (${gbText(r.bytes)})`);
    else if (r.fehlen) toast(`${r.fehlen === 1 ? "Die Datei gibt" : "Die Dateien gibt"} es nicht mehr, aus der Liste genommen.`);
    await ladeDubletten();  // vor der Mitteilung: dahinter stand sonst weiter „Dateien werden aussortiert …“
    if ($("#d-filter").value === "ordner" && !D.ordnerWeg.size) {
      // die gewählten Ordner sind jetzt sauber: sonst bliebe nur „Keine Gruppen in gewählten Ordnern“ stehen
      $("#d-filter").value = "";
      zeichneDubletten();
    }
    ergebnisOhne(r.erledigt);
    sortierVorschauVeraltet(m);
    status();
    if (r.fehler.length) await mitteilung("Nicht alles hat geklappt", meldungenHtml(r.fehler, r.fehler_anzahl));
  } catch (e) {
    D.arbeitet = false;
    toast(e.message, true);
    ladeDubletten().catch(() => {});  // Knöpfe wieder frei; der Server hat die Gruppen womöglich aktualisiert
  }
}
$("#d-alle").onclick = () => dubBereinigen(dubAngezeigt(), $("#d-filter").value === "ordner");

$("#d-anzeigen").onclick = async () => {
  D.anzeigen = true;
  $("#d-anzeigen").disabled = true;
  $("#d-anzeigen").textContent = "Wird geladen …";
  $("#d-meldung").textContent = "Ergebnis wird geladen und geprüft …";
  try { await ladeDubletten(); } catch (e) { toast(e.message, true); $("#d-anzeigen").disabled = false; $("#d-anzeigen").textContent = "Ergebnis anzeigen"; }
};

$("#d-suchen").onclick = async (ev) => {
  if (ev.detail > 1) return;  // Doppelklick: der zweite Klick hielte die Suche gleich wieder an
  const anhalten = D.sucht;  // was auf dem Knopf steht, gilt: eine gerade fertige Suche nicht von vorn beginnen
  if (D.arbeitet) { toast("Es wird gerade noch aussortiert."); return; }
  try {
    const d = await api("/api/dubletten");
    if (d.status.laeuft && anhalten) { await api("/api/dubletten/stop", { method: "POST" }); D.haelt = true; }
    else if (!d.status.laeuft && !anhalten) await api("/api/dubletten/suchen", { method: "POST" });
    ladeDubletten().catch(dubSpaeter);
  } catch (e) { toast(e.message, true); }
};

/* ------------------------------------------------------------ Kaputte Dateien */

const KD = { dateien: [], wahl: new Set(), timer: null, abruf: 0 };

function kaputtSpaeter() {  // siehe dubSpaeter
  clearTimeout(KD.timer);
  KD.timer = setTimeout(() => ladeKaputt().catch(kaputtSpaeter), 3000);
}

async function ladeKaputt() {
  const nr = ++KD.abruf;
  let d = await api("/api/dateipruefung");
  // Seite während einer Prüfung geöffnet oder neu geladen: die bisherigen Funde einmal holen, sonst blieb die Liste
  // bis zum Ende der Prüfung (Stunden) leer
  if (!KD.geladen && d.status.laeuft && !d.arbeitet) d = await api("/api/dateipruefung?liste=true");
  if (nr !== KD.abruf) return;  // siehe ladeDubletten
  if (!d.status.laeuft) vorschauStandSetzen(d.vorschau_stand);
  aussortierZielLaden(d);
  zeigeKaputtStatus(d);
}

function kaputtFelder() { $("#k-quarantaene-feld").hidden = $("input[name=k-ziel]:checked").value !== "quarantaene"; }
$$("input[name=k-ziel]").forEach((r) => r.onchange = () => {
  kaputtFelder();
  $(`input[name=d-ziel][value=${r.value}]`).checked = true;  // gemeinsame Einstellung, siehe oben
  dublettenFelder();
});
$("#k-quarantaene").addEventListener("input", () => quarantaeneAbgleichen("#k-quarantaene", "#d-quarantaene"));
$("#k-quarantaene-waehlen").onclick = () => ordnerWaehlen("#k-quarantaene");

const K_TEXT = { schnell: "schnell", gruendlich: "gründlich" };

function zeigeKaputtStatus(d) {
  const st = d.status;
  clearTimeout(KD.timer);
  KD.laeuft = st.laeuft;
  if (!st.laeuft) KD.haelt = false;
  $("#k-starten").disabled = !!KD.haelt;
  $("#k-balken-box").hidden = !st.laeuft;
  $("#k-balken").style.width = st.gesamt ? `${(100 * st.fertig) / st.gesamt}%` : "4%";
  const lief = KD.fremd;
  KD.fremd = (!st.laeuft && d.arbeitet) || "";
  if (KD.arbeitet || KD.fremd) {  // siehe zeigeDublettenStatus
    $("#k-starten").disabled = true;
    $("#k-meldung").textContent = KD.arbeitet || KD.fremd;
    kaputtAuswahlZeigen();
    KD.timer = setTimeout(() => ladeKaputt().catch(kaputtSpaeter), 1000);
    return;
  }
  if (lief) ergebnisNeu();
  if (st.laeuft) {
    $("#k-starten").textContent = KD.haelt ? "Wird angehalten …" : "Anhalten";
    $("#k-meldung").textContent = `${st.meldung} ${st.gesamt ? `${st.fertig.toLocaleString("de")} / ${st.gesamt.toLocaleString("de")}` : ""}`
      + (st.gefunden ? ` · ${st.gefunden.toLocaleString("de")} auffällig` : "");
    if (d.dateien) kaputtListe(d.dateien);
    else kaputtAuswahlZeigen();  // „Aussortieren“ sperren
    KD.timer = setTimeout(() => ladeKaputt().catch(kaputtSpaeter), 1000);
    return;
  }
  const u = d.ueberblick;
  const offen = u.gesamt - u.geprueft;
  $("#k-starten").textContent = !u.geprueft ? "Prüfung starten" : offen > 0 ? `Fortsetzen (${offen.toLocaleString("de")} offen)` : "Erneut prüfen";
  let text = st.phase === "fehler" ? st.meldung : st.phase === "angehalten" ? st.meldung : "";
  if (!text) text = !u.geprueft ? "Noch nicht geprüft." : `Zuletzt geprüft ${datumText(u.zeit)}.`
    + (offen > 0 ? ` ${anzahlText(offen, "Bild ist", "Bilder sind")} neu, geändert oder noch nicht dran.` : " Alle Bilder im Index sind geprüft.");
  $("#k-meldung").textContent = text;
  kaputtListe(d.dateien || []);
  const kaputt = KD.dateien.filter((f) => f.schwere === "kaputt").length;
  $("#k-zaehler").innerHTML = u.geprueft ? `
    <div><b>${u.geprueft.toLocaleString("de")}</b>geprüft${u.nur_schnell ? ` <small class="hinweis">(${u.gruendlich.toLocaleString("de")} gründlich)</small>` : ""}</div>
    <div><b>${kaputt.toLocaleString("de")}</b>kaputt</div>
    <div><b>${(KD.dateien.length - kaputt).toLocaleString("de")}</b>beschädigt</div>
    ${u.uebersprungen ? `<div title="Nur in der Cloud oder gesperrt, beim nächsten Lauf wieder dran"><b>${u.uebersprungen.toLocaleString("de")}</b>nicht prüfbar</div>` : ""}` : "";
}

function kaputtListe(dateien) {
  KD.geladen = true;
  KD.dateien = dateien;
  const ids = new Set(dateien.map((f) => f.id));
  KD.wahl = new Set([...KD.wahl].filter((i) => ids.has(i)));
  zeichneKaputt();
}

function kaputtAngezeigt() {
  const f = $("#k-filter").value;
  const such = $("#k-suche").value.trim().toLowerCase();
  return KD.dateien.filter((x) => (!f || x.schwere === f || (f === "ersatz" && x.ersatz) || (f === "rettbar" && kaputtRettbar(x)))
    && (!such || x.pfad.toLowerCase().includes(such)));
}

// schon gerettet (Kopie liegt noch daneben): nicht erneut anbieten
function kaputtRettbar(x) { return !x.gerettet && x.rettung && ["teilweise", "vorschau", "versuch"].includes(x.rettung.art); }

function rettungText(r) {
  if (!r) return "";
  if (r.art === "teilweise") return r.progressiv ? "Rettbar: ganzes Bild, aber unscharf (progressives JPEG)"
    : `Rettbar: etwa ${Math.round(r.anteil * 100)} % des Bildes von oben, der Rest grau`;
  if (r.art === "vorschau") return `Rettbar: nur die eingebettete Vorschau (${r.breite} × ${r.hoehe})`;
  if (r.art === "versuch") return "Retten lässt sich versuchen";
  return "Nicht rettbar";
}

function zeichneKaputt() {
  $("#k-liste-karte").hidden = !KD.dateien.length;
  if (!KD.dateien.length) return;
  const liste = kaputtAngezeigt();
  const zeigen = liste.slice(0, 300);
  $("#k-liste").innerHTML = zeigen.map((x) => {
    const e = x.ersatz;
    return `<div class="k-zeile ${KD.wahl.has(x.id) ? "gewaehlt" : ""}" data-id="${x.id}">
      <input type="checkbox" data-wahl="${x.id}" ${KD.wahl.has(x.id) ? "checked" : ""}>
      <div class="k-bild" data-vorschau="${x.id}" title="Vorschaubild aus dem Index, entstanden beim Einlesen. Die Datei selbst kann inzwischen schlechter aussehen."><img src="${vorschauUrl(x.id)}" loading="lazy" alt="" onerror="this.replaceWith('⚠')"></div>
      <div class="k-info"><b>${esc(x.name)}</b><span class="hinweis">${esc(x.ordner)}</span>
        <span class="k-art ${x.schwere}">${x.schwere === "kaputt" ? "Kaputt" : "Beschädigt"}: ${esc(x.text)}</span>
        <span class="hinweis">${groesseText(x.groesse)}${x.datum ? ` · ${esc(datumText(x.datum))}` : ""}${x.kamera ? ` · ${esc(x.kamera)}` : ""} · ${K_TEXT[x.modus] || ""} geprüft</span>
        ${x.detail ? `<span class="hinweis" title="${esc(x.detail)}">${esc(x.detail.slice(0, 140))}</span>` : ""}
        <span>${esc(x.schwere === "beschaedigt" ? "Lässt sich öffnen, zeigt aber vermutlich Fehler. Am besten selbst ansehen (Ordner öffnen) und entscheiden." : rettungText(x.rettung))}</span>
        ${x.gerettet ? `<span class="gut" title="${esc(x.gerettet)}">✓ Schon gerettet als ${esc(x.gerettet.split(/[\\/]/).pop())}</span>` : ""}
        <div class="k-knoepfe">${kaputtRettbar(x) ? `<button class="knopf leicht" data-retten="${x.id}">Retten (Kopie)</button>` : ""}
          <button class="knopf leicht" data-explorer="${x.id}">Ordner öffnen</button></div></div>
      <div class="k-ersatz">${e ? `<div class="k-bild" data-gross="${e.id}"><img src="${vorschauUrl(e.id)}" loading="lazy" alt=""></div>
        <div class="k-info"><span class="${e.sicher ? "gut" : ""}">${e.sicher ? "✓ Heile Fassung gefunden" : "Vermutlich dasselbe Foto"}</span>
          <b>${esc(e.name)}</b><span class="hinweis">${esc(e.ordner)}</span>
          <span class="hinweis">${e.breite && e.hoehe ? `${e.breite} × ${e.hoehe} · ` : ""}${groesseText(e.groesse)} · ${esc(e.grund)}${e.geprueft ? " · geprüft, in Ordnung" : ""}</span>
          <div class="k-knoepfe"><button class="knopf leicht" data-explorer="${e.id}">Ordner öffnen</button></div></div>`
        : `<span class="hinweis">Keine andere Fassung im Index gefunden.</span>`}</div>
    </div>`;
  }).join("") + (liste.length > zeigen.length ? `<div class="hinweis">… und ${(liste.length - zeigen.length).toLocaleString("de")} weitere. „Alle angezeigten wählen“ gilt auch für diese.</div>` : "")
    + (!liste.length ? `<div class="hinweis">Nichts passt zum Filter.</div>` : "");
  kaputtAuswahlZeigen();
}

// Haken, Rahmen und Knöpfe an die Auswahl anpassen, ohne die Liste neu zu zeichnen: sonst verlöre der Haken bei
// jedem Klick den Tastaturfokus, und alle Vorschaubilder würden neu geladen
function kaputtAuswahlZeigen() {
  const liste = kaputtAngezeigt(), gesperrt = !!(KD.arbeitet || KD.fremd);
  $$("#k-liste .k-zeile").forEach((z) => {
    const an = KD.wahl.has(+z.dataset.id);
    z.classList.toggle("gewaehlt", an);
    $("[data-wahl]", z).checked = an;
  });
  const n = liste.filter((x) => KD.wahl.has(x.id)).length;
  $("#k-alle-wahl").checked = liste.length > 0 && n === liste.length;
  $("#k-wahl-info").textContent = n ? `${n.toLocaleString("de")} gewählt` : "Nichts gewählt";
  $("#k-ok").disabled = !n || gesperrt;
  // während der Prüfung lehnt der Server das Aussortieren ab: nicht erst nach der Rückfrage sagen
  $("#k-aussortieren").disabled = !n || gesperrt || !!KD.laeuft;
  $("#k-aussortieren").title = KD.laeuft ? "Erst nach der Prüfung möglich. Sie lässt sich anhalten und später fortsetzen." : "";
  // Retten geht nur bei Dateien, von denen noch etwas lesbar ist
  const gewaehlt = liste.filter((x) => KD.wahl.has(x.id));
  const rettbar = gewaehlt.filter(kaputtRettbar).length;
  $("#k-retten").disabled = !rettbar || gesperrt;
  $$("#k-liste [data-retten]").forEach((b) => b.disabled = gesperrt);
  const gerettet = gewaehlt.some((x) => x.gerettet);
  $("#k-retten").title = n && !rettbar ? (gerettet ? "Die gewählten Dateien sind schon gerettet oder nicht mehr lesbar"
    : "Von den gewählten Dateien ist nichts mehr lesbar") : "";
}

// Aus der Liste nehmen. Während einer Prüfung (Stunden) kommt vom Server keine neue: die Dateien blieben sonst
// angehakt stehen, als wäre nichts passiert
function kaputtOhne(ids) {
  ids.forEach((i) => KD.wahl.delete(i));
  const weg = new Set(ids);
  KD.dateien = KD.dateien.filter((x) => !weg.has(x.id));
  zeichneKaputt();
}

function kaputtGewaehlt() { const ids = new Set(kaputtAngezeigt().map((x) => x.id)); return [...KD.wahl].filter((i) => ids.has(i)); }

$("#k-filter").onchange = zeichneKaputt;
$("#k-suche").oninput = zeichneKaputt;
$("#k-alle-wahl").onchange = (ev) => {
  kaputtAngezeigt().forEach((x) => ev.target.checked ? KD.wahl.add(x.id) : KD.wahl.delete(x.id));
  kaputtAuswahlZeigen();
};
$("#k-liste").addEventListener("click", (ev) => {
  const ex = ev.target.closest("[data-explorer]");
  if (ex) { api(`/api/bilder/${ex.dataset.explorer}/explorer`, { method: "POST" }).catch((e) => toast(e.message, true)); return; }
  const r = ev.target.closest("[data-retten]");
  if (r) { kaputtRetten([+r.dataset.retten]); return; }
  const v = ev.target.closest("[data-vorschau]");
  if (v && v.querySelector("img")) {
    vollbildZeigen(vorschauUrl(v.dataset.vorschau));
    return;
  }
  const g = ev.target.closest("[data-gross]");
  if (g) {
    vollbildZeigen(ansichtUrl(g.dataset.gross, 3000));
    return;
  }
  const cb = ev.target.closest("[data-wahl]");
  if (cb) { if (cb.checked) KD.wahl.add(+cb.dataset.wahl); else KD.wahl.delete(+cb.dataset.wahl); kaputtAuswahlZeigen(); }
});

// während Retten oder Aussortieren (viele oder große Dateien): Knöpfe sperren und sagen, was läuft
function kaputtArbeitet(text) {
  KD.arbeitet = text;
  if (text) $("#k-meldung").textContent = text;
  kaputtAuswahlZeigen();
}

async function kaputtRetten(ids) {
  if (KD.arbeitet || !ids.length) return;  // Doppelklick: sonst zwei Kopien
  kaputtArbeitet("Lesbares wird gerettet …");
  try {
    const r = await api("/api/dateipruefung/retten", { json: { ids } });
    kaputtArbeitet("");
    // während einer Prüfung kommt vom Server keine neue Liste: hier nachführen, sonst bot sie „Retten“ weiter an
    r.gerettet.forEach((g) => { const x = KD.dateien.find((y) => y.id === g.id); if (x) x.gerettet = g.ziel; });
    zeichneKaputt();
    const n = r.gerettet.length;
    if (n === 1 && !r.fehler.length) toast(`Gerettet als ${r.gerettet[0].ziel.split(/[\\/]/).pop()}`);
    else if (n) toast(`${n.toLocaleString("de")} Bilder als Kopie gerettet`);
    if (r.fehler.length) await mitteilung(n ? "Nicht alles ließ sich retten" : "Nichts zu retten", meldungenHtml(r.fehler, r.fehler_anzahl));
    else if (n) await mitteilung("Gerettet", `${n === 1 ? "Die Kopie liegt" : "Die Kopien liegen"} neben dem Original:<br>`
      + r.gerettet.slice(0, 10).map((g) => `<span class="hinweis">${esc(g.ziel)}</span>`).join("<br>")
      + `<br><br>Das kaputte Original ist unverändert. Wenn die Kopie gut aussieht, kann es aussortiert werden. Der nächste Indexlauf nimmt die Kopien auf.`);
  } catch (e) { toast(e.message, true); }
  finally { kaputtArbeitet(""); await ladeKaputt().catch(() => zeichneKaputt()); }
}

$("#k-retten").onclick = () => kaputtRetten(kaputtAngezeigt().filter((x) => KD.wahl.has(x.id) && kaputtRettbar(x)).map((x) => x.id))
  .then(() => {});
$("#k-ok").onclick = async () => {
  const ids = kaputtGewaehlt();
  const ok = await frage("Als in Ordnung markieren?", `${ids.length.toLocaleString("de")} ${ids.length === 1 ? "Datei wird nicht mehr gemeldet, solange sie sich nicht ändert" : "Dateien werden nicht mehr gemeldet, solange sie sich nicht ändern"}. Sinnvoll bei Fehlalarm, z. B. wenn das Bild in einem anderen Programm einwandfrei aussieht.`, "Ja, ist in Ordnung");
  if (!ok) return;
  try { await api("/api/dateipruefung/in-ordnung", { json: { ids } }); kaputtOhne(ids); dubOhneWarnung(ids); await ladeKaputt(); } catch (e) { toast(e.message, true); }
};
$("#k-aussortieren").onclick = async () => {
  const ids = kaputtGewaehlt();
  if (!ids.length) return;
  const ziel = $("input[name=k-ziel]:checked").value;
  const quarantaene = pfadAus("#k-quarantaene");
  const gewaehlt = kaputtAngezeigt().filter((x) => KD.wahl.has(x.id));
  const bytes = gewaehlt.reduce((s, x) => s + x.groesse, 0);
  const ohneErsatz = gewaehlt.filter((x) => !x.ersatz && kaputtRettbar(x)).length;  // gerettete zählen nicht
  const ort = ziel === "papierkorb" ? "in den Windows-Papierkorb gelegt." : `in den Quarantäne-Ordner verschoben:<br><span class="hinweis">${esc(quarantaene || "Standardordner „dubletten-quarantaene“ im Datenordner")}</span>`;
  try { if (await dateienGesperrt("kaputt")) return; } catch (e) { toast(e.message, true); return; }
  const ok = await frage(`${ids.length.toLocaleString("de")} ${ids.length === 1 ? "Datei" : "Dateien"} aussortieren?`,
    `<b>${ids.length.toLocaleString("de")}</b> ${ids.length === 1 ? "Datei" : "Dateien"} (${gbText(bytes)}) ${ids.length === 1 ? "wird" : "werden"} ${ort}`
    + (ohneErsatz ? `<br><br>${ohneErsatz.toLocaleString("de")} davon ${ohneErsatz === 1 ? "ist" : "sind"} noch teilweise rettbar und ${ohneErsatz === 1 ? "hat" : "haben"} keine heile Fassung woanders. Vielleicht vorher „Lesbares retten“.` : "")
    + `<br>Rückgängig unter „Sortieren → Bisherige Läufe“.`, "Aussortieren");
  if (!ok || KD.arbeitet) return;
  kaputtArbeitet("Dateien werden aussortiert …");
  try {
    const r = await api("/api/dateipruefung/aussortieren", { json: { ids, ziel, quarantaene } });
    kaputtArbeitet("");
    const m = r.erledigt.length;
    const heil = r.in_ordnung || 0;  // seit der Prüfung ersetzt oder repariert
    const heilText = heil ? ` ${heil.toLocaleString("de")} ${heil === 1 ? "ist inzwischen in Ordnung und bleibt" : "sind inzwischen in Ordnung und bleiben"} liegen.` : "";
    if (m) toast(`${m.toLocaleString("de")} ${m === 1 ? "Datei" : "Dateien"} aussortiert (${gbText(r.bytes)})${heil ? "." : ""}${heilText}`);
    else if (r.fehlen) toast(`${anzahlText(r.fehlen, "Datei gibt", "Dateien gibt")} es nicht mehr, aus der Liste genommen.${heilText}`);
    r.erledigt.forEach((i) => KD.wahl.delete(i));
    await ladeKaputt();
    ergebnisOhne(r.erledigt);
    sortierVorschauVeraltet(m);
    status();
    if (r.fehler.length) await mitteilung("Nicht alles hat geklappt", meldungenHtml(r.fehler, r.fehler_anzahl));
  } catch (e) {
    kaputtArbeitet("");
    toast(e.message, true);
    ladeKaputt().catch(() => {});  // z. B. inzwischen alle in Ordnung: Liste auffrischen
  }
};

$("#k-starten").onclick = async (ev) => {
  if (ev.detail > 1) return;  // siehe Dubletten
  const anhalten = KD.laeuft;
  if (KD.arbeitet) { toast("Es werden gerade noch Dateien bearbeitet."); return; }
  try {
    const d = await api("/api/dateipruefung");
    if (d.status.laeuft) {
      if (anhalten) { await api("/api/dateipruefung/stop", { method: "POST" }); KD.haelt = true; }
    } else if (!anhalten) {
      const alles = $("#k-alles").checked, modus = $("input[name=k-modus]:checked").value;
      const u = d.ueberblick;
      if (!alles && u.gesamt && !u.uebersprungen && u.geprueft >= u.gesamt && (modus === "schnell" || !u.nur_schnell)) {
        toast("Alle Bilder sind schon geprüft und unverändert. Zum Wiederholen „Alles neu prüfen“ einschalten.");
        return;
      }
      await api("/api/dateipruefung/starten", { json: { modus, alles } });
      $("#k-alles").checked = false;
    }
    ladeKaputt().catch(kaputtSpaeter);
  } catch (e) { toast(e.message, true); }
};

/* ------------------------------------------------------------ Einstellungen */

const TAGE = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"];
let quellen = [];
const quellenOffen = new Set();  // Ordner, die gerade gespeichert werden: stehen noch nicht in S.einst
let einstGeaendert = false;  // ungespeicherte Eingaben beim Wechsel der Ansicht nicht verwerfen
let einstNr = 0;             // zählt Änderungen: was während des Speicherns dazukommt, ist noch nicht gespeichert
function einstAenderung() { einstGeaendert = true; einstNr++; einstStand(); }
function einstStand() {
  $("#e-verwerfen").hidden = !einstGeaendert;
  $("#e-speichern").textContent = einstGeaendert ? "● Speichern" : "Speichern";
  $("#e-speichern").title = einstGeaendert ? "Es gibt ungespeicherte Änderungen" : "";
}
// Änderungen nacheinander speichern: zwei schnelle Klicks konnten sich sonst überholen, und die ältere Wahl galt.
// daten: Objekt oder Funktion, die es erst beim Senden liefert (Bilder-Ordner)
let einstKette = Promise.resolve();
let einstOffen = 0;           // so viele Änderungen sind noch unterwegs
let einstNachladen = false;  // das Formular wurde inzwischen mit dem alten Stand gefüllt (Verwerfen, Ansicht gewechselt)
function einstReihe(fn) {
  einstOffen++;
  const p = einstKette.then(fn);
  einstKette = p.catch(() => {}).then(() => {
    einstOffen--;
    // erst wenn der Aufrufer S.einst übernommen hat
    setTimeout(() => { if (!einstOffen && einstNachladen) { einstNachladen = false; ladeEinstellungen(); } });
  });
  return p;
}
function einstSenden(daten) {
  return einstReihe(() => api("/api/einstellungen", { json: typeof daten === "function" ? daten() : daten }));
}
// Bilder-Ordner, ausführliche Beschreibungen und „Rechner schonen“ werden sofort gespeichert, alles andere mit „Speichern“
["input", "change"].forEach((art) => $("#ansicht-einstellungen").addEventListener(art, (ev) => {
  if (ev.target.closest(".quellen, #e-quelle-neu, #e-lang, #e-lang-box, #e-modelle, #e-drossel, #e-drossel-box")) return;
  einstAenderung();
}));
function zeitKategorien(arbeit, freizeit) {
  // Entfernt oder auf „zusätzlich“ gestellt: trotzdem gewählt lassen. Mit „nichts“ im Feld löschte das nächste
  // „Speichern“ die Regel, auch wenn es die Kategorie inzwischen wieder gab
  const opt = (wert) => `<option value="">nichts</option>` + S.kategorien.map((k) => `<option ${k === wert ? "selected" : ""}>${esc(k)}</option>`).join("")
    + (wert && !S.kategorien.includes(wert) ? `<option value="${esc(wert)}" selected>${esc(wert)} (keine Hauptkategorie)</option>` : "");
  $("#e-az-kat").innerHTML = opt(arbeit);
  $("#e-fz-kat").innerHTML = opt(freizeit);
}
function langFelder() {
  const lang = S.einst.beschreibung.ausfuehrlich || {};
  $("#e-lang").checked = !!lang.aktiv;
  $("#e-lang-modell").value = lang.modell || "microsoft/Florence-2-large";
  $("#e-lang-stufe").value = lang.stufe || "sehr_detailliert";
  $("#e-lang-box").hidden = !lang.aktiv;
}
function drosselFelder() {
  const dr = S.einst.drosselung || { aktiv: true, stufe: "leicht" };
  $("#e-drossel").checked = dr.aktiv !== false;
  $("#e-drossel-stufe").value = dr.stufe || "leicht";
  $("#e-drossel-box").hidden = dr.aktiv === false;
}
// Angezeigte Liste: gespeicherte Ordner und die, die gerade noch gespeichert werden
function quellenStand() { quellen = [...new Set([...S.einst.quellen, ...quellenOffen])]; }
// Das Programm kann in zwei Fenstern offen sein (Programmfenster und Browser): beim Öffnen den gespeicherten Stand
// holen, sonst schriebe „Speichern“ hier die alten Werte über das, was im anderen Fenster geändert wurde
async function einstellungenOeffnen() {
  ladeEinstellungen();
  const alt = S.einst;
  let neu;
  try { neu = await api("/api/einstellungen"); } catch { return; }  // dann gilt der bekannte Stand
  if (S.einst !== alt || einstOffen || JSON.stringify(neu) === JSON.stringify(alt)) return;
  grundlagenSetzen(neu);
  S.detailVeraltet = true;  // kleine Karte beim Bild
  if ($("#ansicht-einstellungen").classList.contains("aktiv")) ladeEinstellungen();
}
// Was mit „Speichern“ gespeichert wird (der Rest wird sofort gespeichert)
function einstWerte() {
  return {
    arbeitszeit: {
      aktiv: $("#e-az-aktiv").checked, wochentage: $$("#e-tage button.an").map((b) => +b.dataset.t),
      von: $("#e-von").value, bis: $("#e-bis").value,
      kategorie: $("#e-az-kat").value, kategorie_freizeit: $("#e-fz-kat").value,
    },
    beschreibung: { aktiv: $("#e-beschreibung").checked },
    gesichter: { aktiv: $("#e-gesichter").checked },
    ocr: { modus: $("#e-ocr").value },
    beschleunigung: $("#e-beschl").value,
    schwelle: +$("#e-schwelle").value,
    karte: { detail: $("#e-karte-detail").checked, online: $("#e-karte-online").checked },
  };
}
// Nur das hier Geänderte speichern: was im anderen Fenster inzwischen gespeichert wurde, steht im Formular noch mit
// dem alten Wert und würde sonst zurückgestellt
let einstSpeichert = -1;  // einstNr des laufenden Speicherns
let einstBasis = null;  // Formular, wie es zuletzt gefüllt oder gespeichert wurde
function einstUnterschied(neu, alt) {
  const erg = {};
  for (const [k, v] of Object.entries(neu)) {
    if (v && typeof v === "object" && !Array.isArray(v)) {
      const teil = einstUnterschied(v, alt[k]);
      if (Object.keys(teil).length) erg[k] = teil;
    } else if (JSON.stringify(v) !== JSON.stringify(alt[k])) erg[k] = v;
  }
  return erg;
}
function ladeEinstellungen() {
  modelleZeigen();
  sicherungZeigen();
  if (einstOffen) einstNachladen = true;
  if (einstGeaendert) {
    if (!einstOffen) { langFelder(); drosselFelder(); }  // werden sofort gespeichert, sind also nie „ungespeichert“
    // Eingaben behalten; Kategorien (unter „Themen“) und Bilder-Ordner (im anderen Fenster) können sich geändert haben
    zeitKategorien($("#e-az-kat").value, $("#e-fz-kat").value);
    quellenStand();
    zeichneQuellen();
    kartenSpeicher();
    return;
  }
  const e = S.einst;
  quellenStand();
  zeichneQuellen();
  const az = e.arbeitszeit;
  $("#e-az-aktiv").checked = az.aktiv;
  $("#e-tage").innerHTML = TAGE.map((t, i) => `<button data-t="${i + 1}" class="${az.wochentage.includes(i + 1) ? "an" : ""}">${t}</button>`).join("");
  $$("#e-tage button").forEach((b) => b.onclick = () => { b.classList.toggle("an"); einstAenderung(); });
  $("#e-von").value = az.von;
  $("#e-bis").value = az.bis;
  zeitKategorien(az.kategorie, az.kategorie_freizeit);
  $("#e-beschreibung").checked = e.beschreibung.aktiv;
  langFelder();
  $("#e-gesichter").checked = e.gesichter.aktiv;
  $("#e-ocr").value = e.ocr.modus;
  $("#e-beschl").value = e.beschleunigung || "auto";
  drosselFelder();
  $("#e-schwelle").value = e.schwelle;
  $("#e-schwelle-wert").textContent = (+e.schwelle).toLocaleString("de");
  $("#e-karte-detail").checked = !!(e.karte && e.karte.detail);
  $("#e-karte-online").checked = !!(e.karte && e.karte.online);
  einstBasis = einstWerte();
  kartenSpeicher();
}
async function kartenSpeicher() {
  try {
    const i = await api("/api/karte/info");
    $("#e-karte-speicher").textContent = i.kacheln ? ` Gespeichert: ${anzahlText(i.kacheln, "Kartenbild", "Kartenbilder")}, ${groesseText(i.bytes)}.` : "";
    $("#e-karte-leeren").hidden = !i.kacheln;
  } catch { /* egal */ }
}
$("#e-karte-leeren").onclick = async () => {
  try {
    await api("/api/karte/leeren", { method: "POST" });
    S.detailVeraltet = true;   // ebenso die kleine Karte beim Bild
    window.kartenbilderNeu();  // die schon geöffnete Karte zeigte die gelöschten Bilder sonst weiter
    toast("Gespeicherte Kartenbilder gelöscht");
    kartenSpeicher();
  }
  catch (e) { toast(e.message, true); }
};
$("#e-index-zuruecksetzen").onclick = async () => {
  const ok = await frage("Index zurücksetzen?",
    "Der Suchindex wird komplett gelöscht: alle Bilder im Index, erkannte Gesichter, Personen mit ihren Namen, " +
    "von Hand gesetzte Kategorien und Vorschaubilder. Das lässt sich nicht rückgängig machen.<br><br>" +
    "Deine Bilddateien, die Einstellungen, heruntergeladene Modelle und die Protokolle für „Rückgängig“ bleiben. " +
    "Danach baust du den Index links unten mit „Index erstellen“ neu auf, das dauert je nach Anzahl der Bilder einige Zeit.<br><br>" +
    (einstGeaendert || themenGeaendert ? `<b>Achtung:</b> Deine ungespeicherten Änderungen ${[einstGeaendert && "in den Einstellungen",
      themenGeaendert && "unter „Themen &amp; Kategorien“"].filter(Boolean).join(" und ")} gehen dabei verloren. Vorher „Speichern“, wenn du sie behalten willst.<br><br>` : "") +
    "Zum Bestätigen bitte <b>LÖSCHEN</b> eintippen:<br><input id=\"zurueck-wort\" autocomplete=\"off\">",
    "Index löschen");
  if (!ok) return;
  if (($("#zurueck-wort")?.value || "").trim().toUpperCase() !== "LÖSCHEN") { toast("Nicht bestätigt, nichts gelöscht.", true); return; }
  try {
    const r = await api("/api/index/zuruecksetzen", { json: { bestaetigt: true } });
    // nach dem Neuladen zeigen, sonst ist die Meldung sofort weg
    try { sessionStorage.setItem("nachLaden", `Index zurückgesetzt (${bilderText(r.entfernt)} entfernt).`); } catch { /* egal */ }
    einstGeaendert = themenGeaendert = false;
    location.reload();
  } catch (e) { toast(e.message, true); }
};
// Heruntergeladene Modelle: Größe und ob sie gebraucht werden (nach den gespeicherten Einstellungen)
let modellListe = null;
const modelleBehalten = new Set();  // von Hand abgewählt: bleibt es auch, wenn die Liste neu gezeichnet wird
let modelleNr = 0;
async function modelleZeigen() {
  const nr = ++modelleNr;
  try {
    const liste = await api("/api/modelle");
    if (nr !== modelleNr) return;  // überholt: ein Modell stünde sonst als ungenutzt da, obwohl es gerade gewählt wurde
    modellListe = liste;
  } catch {
    if (nr !== modelleNr) return;
    $("#e-modelle").innerHTML = `<div class="hinweis">Die Liste der Modelle konnte nicht geladen werden.</div>`;
    $("#e-modelle-entfernen").hidden = true;
    return;
  }
  const m = [...modellListe.modelle].sort((a, b) => a.gebraucht - b.gebraucht);  // ungenutzte oben
  const frei = m.filter((x) => !x.gebraucht);
  const zeile = (x) => `<label class="modell ${x.gebraucht ? "" : "ungenutzt"}">
      ${x.gebraucht ? `<span class="modell-punkt" title="wird gebraucht">✓</span>` : `<input type="checkbox" data-id="${esc(x.id)}" ${modelleBehalten.has(x.id) ? "" : "checked"}>`}
      <span class="modell-name"><b>${esc(x.name)}</b><small>${esc(x.grund)}</small></span>
      <span class="modell-groesse">${groesseText(x.groesse)}</span></label>`;
  $("#e-modelle").innerHTML = !m.length ? `<div class="hinweis">Noch keine Modelle heruntergeladen.</div>` :
    m.map(zeile).join("") +
    `<div class="hinweis modelle-summe">Zusammen ${groesseText(modellListe.gesamt)}` +
    (frei.length ? `, davon <b>${groesseText(modellListe.frei)}</b> ungenutzt.` : `. Alle Modelle werden gebraucht.`) +
    (einstGeaendert ? ` Die Liste richtet sich nach den gespeicherten Einstellungen: bitte erst speichern.` : "") + `</div>`;
  $("#e-modelle-entfernen").hidden = !frei.length;
  $$("#e-modelle input").forEach((i) => i.onchange = () => {
    modelleBehalten[i.checked ? "delete" : "add"](i.dataset.id);
    modelleKnopf();
  });
  modelleKnopf();
}
function modelleAuswahl() {
  const ids = new Set($$("#e-modelle input:checked").map((i) => i.dataset.id));
  return (modellListe ? modellListe.modelle : []).filter((x) => !x.gebraucht && ids.has(x.id));
}
function modelleKnopf() {
  const w = modelleAuswahl();
  const summe = w.reduce((s, x) => s + x.groesse, 0);
  $("#e-modelle-entfernen").disabled = !w.length;
  $("#e-modelle-entfernen").textContent = w.length ? `Ungenutzte Modelle entfernen (${groesseText(summe)}) …` : "Ungenutzte Modelle entfernen …";
}
$("#e-modelle-entfernen").onclick = async () => {
  if (einstGeaendert) { toast("Bitte erst die Einstellungen speichern, danach wird angezeigt, welche Modelle ungenutzt sind.", true); return; }
  // Stand jetzt holen: seit dem Öffnen der Ansicht kann ein Indexlauf begonnen haben oder fertig geworden sein
  try { modellListe.gesperrt = (await api("/api/modelle")).gesperrt; } catch (e) { toast(e.message, true); return; }
  if (modellListe.gesperrt) { toast(modellListe.gesperrt, true); return; }
  const w = modelleAuswahl();
  if (!w.length) return;
  const summe = w.reduce((s, x) => s + x.groesse, 0);
  const ok = await frage("Ungenutzte Modelle löschen?",
    `<p>Diese Modelle werden aus dem Datenordner gelöscht:</p><ul>${w.map((x) => `<li>${esc(x.name)}: ${groesseText(x.groesse)}</li>`).join("")}</ul>
     <p>Dadurch werden <b>${groesseText(summe)}</b> frei. Deine Bilder und der Suchindex bleiben unverändert.</p>
     <p>Schaltest du eine dieser Funktionen später wieder ein, wird das Modell automatisch neu heruntergeladen (braucht Internet).</p>`,
    "Löschen");
  if (!ok) return;
  try {
    const r = await api("/api/modelle/entfernen", { json: { ids: w.map((x) => x.id), bestaetigt: true } });
    if (r.fehler.length) toast(`${groesseText(r.frei)} frei. Nicht gelöscht: ${r.fehler.map((f) => `${f.name} (${f.meldung})`).join("; ")}`, true);
    else toast(`${r.entfernt.length} ${r.entfernt.length === 1 ? "Modell" : "Modelle"} gelöscht, ${groesseText(r.frei)} frei.`);
  } catch (e) { toast(e.message, true); }
  modelleZeigen();
};
$("#e-schwelle").oninput = (ev) => { $("#e-schwelle-wert").textContent = (+ev.target.value).toLocaleString("de"); };
$("#e-verwerfen").onclick = async () => {
  // Wird gerade noch gespeichert, erst das Ergebnis abwarten: sonst füllte der alte Stand das Formular
  const nr = einstNr;
  while (einstOffen) { await einstKette; await new Promise((r) => setTimeout(r)); }
  if (nr !== einstNr) return;  // inzwischen schon wieder etwas geändert: das nicht mit wegwerfen
  einstGeaendert = false;
  einstStand();
  $("#e-quelle-neu").value = "";
  ladeEinstellungen();
  toast("Änderungen verworfen");
};
// Neuladen oder Schließen mit ungespeicherten Einstellungen oder Themen: der Browser fragt nach
window.addEventListener("beforeunload", (ev) => { if (einstGeaendert || themenGeaendert) { ev.preventDefault(); ev.returnValue = ""; } });
function zeichneQuellen() {
  $("#e-quellen").innerHTML = quellen.length ? quellen.map((q, i) => `<div class="quelle ${(S.quellenFehlen || []).includes(q) ? "fehlt" : ""}"><span>${esc(q)}</span>${(S.quellenFehlen || []).includes(q) ? `<small>nicht gefunden</small>` : ""}<button data-i="${i}" title="Entfernen">✕</button></div>`).join("")
    : `<div class="hinweis">Noch kein Ordner. Füge den Ordner deines Bilder-Backups hinzu.</div>`;
  $$("#e-quellen button").forEach((b) => b.onclick = (ev) => {
    // Doppelklick: nach dem ersten Klick ist die Liste nachgerückt, der zweite träfe den nächsten Ordner
    if (ev.detail < 2) quelleEntfernen(quellen[+b.dataset.i]);
  });
}
// Beim Entfernen fragen, ob die Bilder dieses Ordners auch aus dem Index (und damit aus Suche und Sortieren) sollen
async function quelleEntfernen(pfad) {
  try {
    const { anzahl } = await api(`/api/quellen/anzahl?pfad=${encodeURIComponent(pfad)}`);
    let ausIndex = false;
    if (anzahl > 0) {
      const w = await frage("Bilder-Ordner entfernen",
        `<p><b>${esc(pfad)}</b></p><p>Im Index ${anzahl === 1 ? "ist 1 Bild" : `sind ${bilderText(anzahl)}`} aus diesem Ordner.
         ${anzahl === 1 ? "Soll es" : "Sollen sie"} auch aus dem Index entfernt werden? In Suche und Sortieren ${anzahl === 1 ? "taucht es" : "tauchen sie"} dann nicht mehr auf.</p>
         <p>Die Dateien selbst werden nicht angefasst. Was im Index bleibt, muss beim erneuten
         Hinzufügen nicht neu analysiert werden.</p>`,
        "Aus dem Index entfernen", "Im Index behalten");
      if (w === false) return;
      ausIndex = w === true;
    }
    const erg = await einstReihe(() => api("/api/quellen/entfernen", { json: { pfad, aus_index: ausIndex } }));
    grundlagenSetzen(erg.einstellungen);
    quellenStand();
    if (S.nachholen) await nachholenLaden().catch(() => {});  // zählte die Bilder dieses Ordners noch mit
    await status();
    zeichneQuellen();
    if (ausIndex) trefferAuffrischen();
    toast(ausIndex ? `Ordner entfernt, ${bilderText(erg.entfernt)} aus dem Index genommen` : "Ordner entfernt");
  } catch (e) { toast(e.message, true); }
}
// Bilder-Ordner werden sofort gespeichert, sonst meldet "Index erstellen" trotzdem "kein Ordner"
// Liefert false, wenn der Ordner abgelehnt wurde
async function quellenSpeichern(neu) {
  quellenOffen.add(neu);
  try {
    // an die gespeicherte Liste anhängen, nicht die angezeigte schicken: im anderen Fenster hinzugefügte Ordner
    // fielen sonst heraus, dort entfernte kämen zurück
    grundlagenSetzen(await einstReihe(async () => {
      const da = await api("/api/einstellungen");
      return da.quellen.includes(neu) ? da : api("/api/einstellungen", { json: { quellen: [...da.quellen, neu] } });
    }));
    quellenOffen.delete(neu);
    quellenStand();
    await status();
    zeichneQuellen();
    // nur der neue: ein anderer, gerade abgezogener Ordner ist in der Liste ohnehin rot markiert
    if (S.quellenFehlen.includes(neu)) toast(`Ordner nicht gefunden: ${neu}`, true); else toast("Bilder-Ordner gespeichert");
    return true;
  }
  catch (e) {
    // abgelehnt (z. B. liegt in der Quarantäne): nicht in der Liste stehen lassen, sonst scheiterte
    // danach auch jedes „Speichern“ der übrigen Einstellungen an diesem Ordner
    quellenOffen.delete(neu);
    quellenStand();
    zeichneQuellen();
    // Eingabe zum Verbessern zurückholen, wenn dort nicht schon etwas Neues steht
    if (!$("#e-quelle-neu").value) $("#e-quelle-neu").value = neu;
    toast(e.message, true);
    return false;
  }
}
async function quelleHinzufuegen() {
  const p = pfadAus("#e-quelle-neu");
  $("#e-quelle-neu").value = "";
  // derselbe Ordner mit „\“ am Ende, „/“ statt „\“ oder anderer Schreibweise (Windows unterscheidet Groß/klein nicht)
  const norm = (x) => x.replace(/[\\/]+/g, "/").replace(/\/$/, "").toLowerCase();
  if (!p) return true;
  if (quellen.some((q) => norm(q) === norm(p))) { toast("Dieser Ordner ist schon in der Liste."); return true; }
  quellen.push(p);
  zeichneQuellen();
  return quellenSpeichern(p);
}
$("#e-quelle-waehlen").onclick = async () => { if (await ordnerWaehlen("#e-quelle-neu")) quelleHinzufuegen(); };
$("#e-quelle-add").onclick = quelleHinzufuegen;
$("#e-quelle-neu").addEventListener("keydown", (e) => { if (e.key === "Enter") quelleHinzufuegen(); });
$("#e-speichern").onclick = async () => {
  if (!$("#e-von").value || !$("#e-bis").value) { toast("Bitte bei der Arbeitszeit eine Uhrzeit für „von“ und „bis“ eintragen.", true); return; }
  if ($("#e-az-aktiv").checked && $("#e-von").value === $("#e-bis").value) {
    toast("Bei der Arbeitszeit sind „von“ und „bis“ gleich. Für den ganzen Tag bitte 00:00 bis 23:59 eintragen.", true);
    return;
  }
  if ($("#e-az-aktiv").checked && !$("#e-tage .an")) {  // sonst gälte jedes Foto als Freizeit
    toast("Für die Arbeitszeit ist kein Tag gewählt. Bitte Arbeitstage anklicken oder „Aufnahmezeit berücksichtigen“ ausschalten.", true);
    return;
  }
  // Pfad eingetippt, aber nicht auf „Hinzufügen“ geklickt: gehört dazu, sonst hieße es „Gespeichert“ ohne den Ordner
  if (!await quelleHinzufuegen()) return;
  if (einstSpeichert === einstNr) return;  // Doppelklick: genau das wird gerade gespeichert
  const werte = einstWerte();
  const nr = einstSpeichert = einstNr, karteAlt = JSON.stringify(S.einst.karte);
  try {
    const alt = S.einst;
    // ohne die Bilder-Ordner: die sind schon gespeichert. Der Unterschied wird erst beim Senden bestimmt: bis dahin
    // kann ein vorheriges Speichern fertig geworden sein
    grundlagenSetzen(await einstSenden(() => (einstBasis ? einstUnterschied(werte, einstBasis) : werte)));
    einstBasis = werte;
    if (nr === einstNr) einstGeaendert = false;
    if (JSON.stringify(S.einst.karte) !== karteAlt) S.detailVeraltet = true;  // kleine Karte beim Bild
    einstStand();
    ladeEinstellungen();  // zeigt auch, was im anderen Fenster gespeichert wurde
    toast("Gespeichert");
    await nachholenPruefen(alt, S.einst).catch(() => {});  // gespeichert ist trotzdem
  } catch (e) { toast(e.message, true); }
  finally { if (einstSpeichert === nr) einstSpeichert = -1; }
};

// Gesichter, Beschreibungen oder Texterkennung neu eingeschaltet: die schon eingelesenen Bilder haben das noch nicht.
// Ohne Hinweis stand links weiter „Index ist aktuell“, und die Personensuche blieb leer.
async function nachholenPruefen(alt, neu) {
  const an = (e) => [e.gesichter.aktiv, e.beschreibung.aktiv, e.ocr.modus !== "aus", e.ocr.modus === "alle"];
  const vorher = an(alt), nachher = an(neu);
  if (!nachher.some((x, i) => x !== vorher[i])) return;
  const { anzahl, laeuft } = await nachholenLaden();
  if (anzahl && nachher.some((x, i) => x && !vorher[i])) {
    toast(laeuft ? "Gespeichert. Für schon analysierte Bilder gilt das beim nächsten Indexlauf."
      : `Gespeichert. ${anzahl === 1 ? "1 schon eingelesenes Bild hat" : `${anzahl.toLocaleString("de")} schon eingelesene Bilder haben`} das noch nicht: links unten „Index aktualisieren“ anklicken.`);
  }
  status();
}
// Der Server merkt sich bis zum nächsten vollständigen Lauf, dass etwas nachzuholen ist (auch über einen Neustart)
async function nachholenLaden() {
  const n = await api("/api/index/nachholen");
  S.nachholen = n.gemerkt && !n.laeuft ? n.anzahl : 0;
  return n;
}

/* ------------------------------------------------------------ Start */

async function ladeGrundlagen() {
  grundlagenSetzen(await api("/api/einstellungen"));
  grundlagenFertig();
}
// Jede Antwort mit den Einstellungen hierüber übernehmen, nie nur S.einst setzen: im anderen Fenster angelegte
// Kategorien fehlten hier sonst bis zum Neuladen
function grundlagenSetzen(einst) {
  S.einst = einst;
  // Hauptkategorien: genau eine pro Bild (Ordner beim Sortieren). Zusatzkategorien: beliebig viele pro Bild.
  S.kategorien = S.einst.kategorien.filter((k) => !k.zusatz).map((k) => k.name);
  S.zusatz = S.einst.kategorien.filter((k) => k.zusatz).map((k) => k.name);
  S.farben = { Unklar: "#64748b" };
  S.einst.kategorien.forEach((k, i) => { S.farben[k.name] = k.farbe || FARBEN[i % FARBEN.length]; });
}

async function programmBeenden() {
  const ok = await frage("Programm beenden?",
    "Den Browser-Tab zu schließen genügt nicht, ImgSortSearch läuft dann im Hintergrund weiter.<br><br>" +
    "Läuft gerade der Index, wird er angehalten und beim nächsten Mal fortgesetzt. Beim Sortieren wird die aktuelle Datei noch fertig." +
    (einstGeaendert || themenGeaendert ? "<br><br><b>Achtung:</b> Ungespeicherte Änderungen gehen verloren." : ""), "Beenden");
  if (!ok) return;
  try { await api("/api/beenden", { method: "POST" }); } catch (e) { toast(e.message, true); return; }
  einstGeaendert = themenGeaendert = false;
  const seite = `<!doctype html><meta charset="utf-8"><title>ImgSortSearch</title>
    <body style="background:#0f1115;color:#e6e8ee;font:16px system-ui;display:grid;place-items:center;height:90vh">
    <p>ImgSortSearch ist beendet. Du kannst diesen Tab schließen.</p>`;
  location.replace(URL.createObjectURL(new Blob([seite], { type: "text/html" })));
}

(async function start() {
  setzeModus(S.modus);
  for (let i = 0; i < 50; i++) {
    try { await ladeGrundlagen(); break; } catch { await new Promise((r) => setTimeout(r, 200)); }
  }
  if (!S.einst) { toast("Verbindung zum Programm fehlgeschlagen. Bitte neu starten.", true); return; }
  api("/api/version").then((v) => {
    const feld = document.getElementById("programm-version");
    feld.textContent = v.text;
    feld.title = v.commit ? `Programmstand ${v.commit}${v.datum ? " vom " + v.datum : ""} (wie in der Ausgabe von update.bat)` : "Kein git-Stand gefunden";
    if (v.im_browser) {  // ohne eigenes Fenster: den Tab zu schließen beendet das Programm nicht
      const knopf = document.createElement("button");
      knopf.id = "programm-beenden";
      knopf.textContent = "Programm beenden";
      knopf.onclick = programmBeenden;
      feld.append(" · ", knopf);
    }
  }).catch(() => {});
  await ladeFilter().catch(() => {});
  suchen();
  nachholenLaden().catch(() => {}).then(status);
  if (!S.einst.quellen.length) { zeige("einstellungen"); toast("Willkommen! Füge zuerst den Ordner deines Bilder-Backups hinzu."); }
  try {  // Meldung von vor dem Neuladen (z. B. „Index zurückgesetzt“)
    const m = sessionStorage.getItem("nachLaden");
    if (m) { sessionStorage.removeItem("nachLaden"); toast(m); }
  } catch { /* egal */ }
})();
