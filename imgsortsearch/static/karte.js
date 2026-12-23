"use strict";
/* Karte: Fotos mit GPS-Daten auf einer Karte (Leaflet, liegt im Programmordner, kein CDN).
   Kartenbilder kommen über den eigenen Server: aus dem Zwischenspeicher oder, wenn in den Einstellungen
   erlaubt, von OpenStreetMap. Ohne Internet bleiben die Ländergrenzen aus welt.geojson. */

const KACHEL_URL = "/api/karte/kachel/{z}/{x}/{y}.png";
const LEERE_KACHEL = "data:image/gif;base64,R0lGODlhAQABAAAAACH5BAEKAAEALAAAAAABAAEAAAICTAEAOw==";
const OSM_HINWEIS = "© OpenStreetMap-Mitwirkende";

const K = {
  karte: null, gruppe: null, punkte: [], orte: [], marker: new Map(), geladen: false, info: null,
  auswahlModus: false, rechteck: null, gezeigt: null, ziel: null,
};

let weltDaten = null;
function welt() {
  if (!weltDaten) weltDaten = fetch("vendor/welt.geojson").then((r) => r.json()).catch(() => null);
  return weltDaten;
}

// Grundkarte: Ländergrenzen darunter (immer da, auch offline), Kartenbilder darüber
function grundkarte(karte) {
  karte.createPane("welt").style.zIndex = 150;
  const leinwand = L.canvas({ pane: "welt" });
  let weg = false;  // kleine Karte: beim schnellen Blättern schon wieder entfernt, bevor die Ländergrenzen da sind
  karte.on("unload", () => { weg = true; });
  welt().then((geo) => {
    // dreimal nebeneinander: über den Pazifik oder am Rand der Weltkarte geht es wie bei den Kartenbildern weiter
    if (geo && !weg) [0, -360, 360].forEach((versatz) => L.geoJSON(geo, { pane: "welt", renderer: leinwand, interactive: false,
      coordsToLatLng: ([lon, lat]) => L.latLng(lat, lon + versatz),
      style: { color: "#46506b", weight: 1, fillColor: "#2b3346", fillOpacity: 1 } }).addTo(karte));
  });
  const kacheln = L.tileLayer(KACHEL_URL, { maxZoom: 19, errorTileUrl: LEERE_KACHEL, attribution: OSM_HINWEIS });
  const pruefen = () => { clearTimeout(K.infoTimer); K.infoTimer = setTimeout(kartenHinweis, 800); };
  kacheln.on("tileerror", pruefen);
  // Verbindung wieder da: „Keine Verbindung zum Kartenserver“ nicht stehen lassen
  kacheln.on("tileload", () => { if (K.getrennt) pruefen(); });
  kacheln.addTo(karte);
  karte.attributionControl.setPrefix("Leaflet");
  return kacheln;
}

function zoomKnoepfe(karte) {
  L.control.zoom({ zoomInTitle: "Vergrößern", zoomOutTitle: "Verkleinern" }).addTo(karte);
}

function fotoIcon(id) {
  return L.divIcon({ className: "", iconSize: [38, 38], iconAnchor: [19, 19],
    html: `<div class="foto-punkt" style="width:38px;height:38px;background-image:url(${vorschauUrl(id)})"></div>` });
}

function gruppenIcon(gruppe) {
  const n = gruppe.getChildCount();
  const groesse = n < 10 ? 46 : n < 100 ? 54 : 62;
  const erstes = gruppe.getAllChildMarkers()[0];
  return L.divIcon({ className: "", iconSize: [groesse, groesse], iconAnchor: [groesse / 2, groesse / 2],
    html: `<div class="foto-gruppe" style="width:${groesse}px;height:${groesse}px;background-image:url(${vorschauUrl(erstes.bildId)})"><b>${n.toLocaleString("de")}</b></div>` });
}

function karteAnlegen() {
  K.karte = L.map("landkarte", { worldCopyJump: true, minZoom: 2, zoomSnap: 0.5, boxZoom: false, zoomControl: false,
    // nach oben und unten ist an den Polen Schluss: sonst ließ sich die Karte ganz aus dem Bild schieben
    maxBounds: [[-85.06, -36000], [85.06, 36000]], maxBoundsViscosity: 1,
    // mit Schwung losgelassen glitt sie sekundenlang um mehrere Welten weiter, unterwegs ohne Fotos und Ländergrenzen
    inertiaMaxSpeed: 1000 });
  zoomKnoepfe(K.karte);
  K.karte.setView([30, 10], 2);
  K.kacheln = grundkarte(K.karte);
  K.online = !!(S.einst.karte && S.einst.karte.online);
  K.gruppe = L.markerClusterGroup({
    showCoverageOnHover: false, zoomToBoundsOnClick: false, spiderfyOnMaxZoom: false,
    maxClusterRadius: 64, iconCreateFunction: gruppenIcon,
  });
  const gruppeZeigen = (e) => { if (!K.auswahlModus) zeigeFotos(e.layer.getAllChildMarkers()); };
  const fotoZeigen = (e) => {
    if (K.auswahlModus) return;  // beim Aufziehen eines Rechtecks zählt der Klick nicht als Fotowahl
    // ein einzelnes Foto: alle Fotos an derselben Stelle (etwa 30 m) mitnehmen
    const p = e.layer.getLatLng();
    const nah = [...K.marker.values()].filter((m) => K.gruppe.hasLayer(m) && m.getLatLng().distanceTo(p) < 30);
    zeigeFotos(nah.length ? nah : [e.layer]);
  };
  // Gruppen und Fotos sind mit der Tabulatortaste erreichbar: die Eingabetaste wirkt wie ein Klick
  const beiEingabe = (fn) => (e) => { if (e.originalEvent.key === "Enter") fn(e); };
  K.gruppe.on("clusterclick", gruppeZeigen).on("clusterkeypress", beiEingabe(gruppeZeigen));
  K.gruppe.on("click", fotoZeigen).on("keypress", beiEingabe(fotoZeigen));
  // Während die Gruppen beim Zoomen gleiten, übergeht markercluster jedes „moveend“. Springt die Karte genau dann über
  // die Datumsgrenze zurück (zurueckZurMitte), blieben die Fotos bis zur nächsten Bewegung unsichtbar.
  K.gruppe.on("animationend", () => { if (!K.gruppe._inZoomAnimation) K.gruppe._moveEnd(); });
  K.gruppe.addTo(K.karte);
  K.karte.on("moveend", () => { if (!zurueckZurMitte()) kopienWechseln(); });
  // Die Fläche ändert sich auch ohne Fenstergröße (Hinweisleiste über den Ansichten geht auf oder zu):
  // sonst bliebe unten ein Streifen ohne Kartenbilder. Versteckt (Höhe 0) nichts tun.
  new ResizeObserver(() => { if ($("#landkarte").clientHeight) K.karte.invalidateSize(); }).observe($("#landkarte"));
  bereichAuswahl();
}

// „worldCopyJump“ greift nur beim Ziehen. Mit dem Mausrad am Rand vergrößert und verkleinert, wanderte die Karte immer
// weiter auf entfernte Kopien der Welt, für die es keine Ländergrenzen mehr gibt: übrig blieb eine leere Fläche.
function zurueckZurMitte() {
  const c = K.karte.getCenter();
  if (Math.abs(c.lng) <= 180 || K.auswahlModus || K.karte.dragging.moving()) return false;
  K.karte.setView(c.wrap(), K.karte.getZoom(), { animate: false });  // meldet selbst wieder „moveend“
  return true;
}

// Die Weltkarte wiederholt sich nach links und rechts, ein Foto liegt aber nur auf einer der Kopien. Über den
// Pazifik geschoben fehlten sonst die Fotos auf der anderen Seite der Datumsgrenze.
function sichtbareLaenge(lon, sicht) {
  if (lon >= sicht.getWest() && lon <= sicht.getEast()) return lon;
  const nah = lon + 360 * Math.round((sicht.getCenter().lng - lon) / 360);
  return nah >= sicht.getWest() && nah <= sicht.getEast() ? nah : lon;
}
function kopienWechseln() {
  const sicht = K.karte.getBounds(), um = [];
  // ebenso der Rahmen des gewählten Bereichs: sonst stand die Leiste offen, aber der Rahmen war weg
  if (K.rechteck && !K.auswahlModus) {
    const b = K.rechteck.getBounds(), v = sicht.intersects(b) ? 0 : 360 * Math.round((sicht.getCenter().lng - b.getCenter().lng) / 360);
    if (v) K.rechteck.setBounds(L.latLngBounds([b.getSouth(), b.getWest() + v], [b.getNorth(), b.getEast() + v]));
  }
  K.marker.forEach((m) => {
    const p = m.getLatLng(), lon = sichtbareLaenge(p.lng, sicht);
    if (lon !== p.lng) um.push([m, L.latLng(p.lat, lon)]);
  });
  if (!um.length) return;
  const marker = um.map(([m]) => m);
  K.gruppe.removeLayers(marker);
  um.forEach(([m, p]) => m.setLatLng(p));
  inGruppe(marker);
}
// Viele Fotos nach und nach in die Gruppe legen, damit die Oberfläche bedienbar bleibt. Nicht „chunkedLoading“ von
// markercluster: das lässt sich nicht abbrechen, und nach einem Filterwechsel kamen die alten Fotos wieder dazu.
function inGruppe(marker) {
  const nr = K.gruppeNr;
  let i = 0;
  const weiter = () => {
    const seit = performance.now();
    while (nr === K.gruppeNr && i < marker.length && performance.now() - seit < 150) {
      K.gruppe.addLayers(marker.slice(i, i + 2000));
      i += 2000;
    }
    if (nr === K.gruppeNr && i < marker.length) setTimeout(weiter, 20);
  };
  weiter();
}
// Liegt das Foto im Rechteck, gleich auf welcher Kopie der Weltkarte?
function imRechteck(grenzen, m) {
  const p = m.getLatLng(), west = grenzen.getWest();
  // die erste Kopie östlich der linken Kante. Mit dem Mausrad kommt man im Bereichsmodus viele Kopien weit.
  return grenzen.contains([p.lat, p.lng + 360 * Math.ceil((west - p.lng) / 360)]);
}

async function kartenHinweis() {
  const nr = K.hinweisNr = (K.hinweisNr || 0) + 1;
  let info;
  try { info = await api("/api/karte/info"); } catch { return; }
  if (nr !== K.hinweisNr) return;  // überholt: „Keine Verbindung“ bliebe sonst stehen, obwohl die neuere Antwort schon da ist
  K.info = info;
  const h = $("#k-hinweis");
  const getrennt = K.getrennt;
  K.getrennt = K.info.online && K.info.offline;
  // Verbindung wieder da: in beiden Karten nachholen, was fehlt, auch in der gerade nicht sichtbaren
  if (getrennt && K.info.online && !K.getrennt) [K.kacheln, miniKacheln].forEach(fehlendeKacheln);
  clearTimeout(K.wiederTimer);
  if (K.getrennt) K.wiederTimer = setTimeout(wiederVerbinden, 10000);
  if (!K.info.online) {
    h.innerHTML = `Offline-Karte: nur Ländergrenzen${K.info.kacheln ? " und schon geladene Kartenbilder" : ""}. Für Straßen und Orte
      unter <a href="#" data-einst>Einstellungen → Karte</a> „Kartenmaterial aus dem Internet laden“ einschalten.`;
    h.hidden = false;
  } else if (K.info.offline) {
    h.innerHTML = `Keine Verbindung zum Kartenserver${K.info.fehler ? ` (${esc(K.info.fehler)})` : ""}. Es werden nur schon geladene Kartenbilder gezeigt.`;
    h.hidden = false;
  } else h.hidden = true;
  const a = $("[data-einst]", h);
  if (a) a.onclick = (ev) => {
    ev.preventDefault();
    zeige("einstellungen");
    // auf kleinen Bildschirmen liegt der Schalter unten: hinscrollen
    setTimeout(() => $("#e-karte-online")?.closest(".feld, label, div")?.scrollIntoView({ block: "center" }), 50);
  };
}

// Keine Verbindung: Der Server versucht es nach einer Pause wieder, Leaflet holt fehlende Kartenbilder aber nicht
// von selbst nach. Der Hinweis bleibt, bis das erste Bild wirklich angekommen ist (oder erneut scheitert).
async function wiederVerbinden() {
  const kacheln = $("#ansicht-karte").classList.contains("aktiv") ? K.kacheln
    : miniKarte && miniKarte.getContainer().offsetParent ? miniKacheln : null;
  if (!kacheln) { K.wiederTimer = setTimeout(wiederVerbinden, 10000); return; }  // gerade keine Karte zu sehen
  let info = null;
  try { info = await api("/api/karte/info"); } catch { /* Server antwortet nicht: später noch einmal */ }
  if (!info || (info.online && info.offline)) {
    clearTimeout(K.wiederTimer);
    K.wiederTimer = setTimeout(wiederVerbinden, 10000);
  } else if (!fehlendeKacheln(kacheln)) kartenHinweis();
}
function fehlendeKacheln(kacheln) {
  if (!kacheln) return 0;
  const leer = Object.values(kacheln._tiles).filter((k) => k.current && k.el.src === LEERE_KACHEL);
  leer.forEach((k) => { k.el.src = kacheln.getTileUrl(k.coords); });
  return leer.length;
}

// Offline gibt es nur Ländergrenzen: nicht so weit hineinzoomen, dass nur noch eine graue Fläche bleibt
function nahZoom(online) { return K.online ? online : 7; }

function kartenParameter() {
  return new URLSearchParams({ kategorie: $("#k-kategorie").value, jahr: $("#k-jahr").value });
}

// Liefert false, wenn inzwischen neuer geladen wird
async function ladePunkte(anpassen) {
  // schnell hintereinander gewechselte Filter: nur die letzte Antwort zählt
  const nr = K.ladeNr = (K.ladeNr || 0) + 1;
  // auch wenn dieses Laden von einem neueren überholt wird (Indexlauf fertig): eingepasst wird trotzdem
  K.einpassen = anpassen = !!(anpassen || K.einpassen);
  const filter = [$("#k-kategorie").value, $("#k-jahr").value];
  let r;
  try { r = await api("/api/karte/punkte?" + kartenParameter()); }
  catch (e) {
    if (nr !== K.ladeNr) return false;
    // nicht geladen: die Karte zeigt weiter die alten Fotos, also auch wieder den Filter dazu
    K.einpassen = false;
    if (K.filter) [$("#k-kategorie").value, $("#k-jahr").value] = K.filter;
    throw e;
  }
  if (nr !== K.ladeNr) return false;
  K.filter = filter;
  vorschauStandSetzen(r.vorschau_stand);
  K.einpassen = false;
  K.gruppeNr = nr;  // was von den vorigen Fotos noch in die Gruppe sollte, entfällt
  K.punkte = r.punkte;
  K.orte = r.orte;
  K.gruppe.clearLayers();
  K.marker.clear();
  const neu = r.punkte.map(([id, lat, lon, ort]) => {
    const m = L.marker([lat, lon], { icon: fotoIcon(id), title: K.orte[ort] || "" });
    m.bildId = id;
    m.ort = ort;
    K.marker.set(id, m);
    return m;
  });
  inGruppe(neu);
  K.geladen = true;
  if (!anpassen) kopienWechseln();
  gezeigteAuffrischen();
  $("#k-zahl").textContent = `${r.punkte.length.toLocaleString("de")} ${r.punkte.length === 1 ? "Foto" : "Fotos"} mit Standort`
    + (r.ohne_gps ? ` · ${r.ohne_gps.toLocaleString("de")} ohne` : "");
  // Ansicht inzwischen verlassen: ohne Größe käme ein falscher Ausschnitt heraus, erst beim nächsten Öffnen einpassen
  if (anpassen && !$("#landkarte").clientHeight) K.einpassen = true;
  else if (anpassen && neu.length) {
    // Der Hinweis oben links liegt über der Karte: Fotos nicht darunter verstecken
    const h = $("#k-hinweis");
    const oben = h.hidden ? 40 : h.offsetTop + h.offsetHeight + 30;
    // nicht K.gruppe.getBounds(): viele Fotos kommen nach und nach in die Gruppe, sie ist hier noch leer
    K.karte.fitBounds(fotoGrenzen(neu), { paddingTopLeft: [40, oben], paddingBottomRight: [40, 40], maxZoom: nahZoom(14) });
  }
  return true;
}

// Fotos beiderseits der Datumsgrenze (Fidschi, Neuseeland und Samoa): das kleinste Rechteck reicht über sie hinweg.
// Sonst war die ganze Welt zu sehen, mit den Fotos ganz links und ganz rechts am Rand.
function fotoGrenzen(marker) {
  const orte = marker.map((m) => m.getLatLng()), grenzen = L.latLngBounds(orte);
  if (grenzen.getEast() - grenzen.getWest() <= 180) return grenzen;
  const ueber = L.latLngBounds(orte.map((p) => L.latLng(p.lat, p.lng < 0 ? p.lng + 360 : p.lng)));
  return ueber.getEast() - ueber.getWest() <= 180 ? ueber : grenzen;
}

// Inzwischen aussortierte Fotos aus der offenen Leiste nehmen (und neue im gewählten Rechteck zeigen)
function gezeigteAuffrischen() {
  if (!K.gezeigt) return;
  const { ids, grenzen } = K.gezeigt;
  const da = grenzen ? [...K.marker.values()].filter((m) => imRechteck(grenzen, m))
    : ids.map((i) => K.marker.get(i)).filter(Boolean);
  if (!da.length) { fotosSchliessen(); return; }
  const alt = new Set(ids);
  // auch bei denselben Fotos: Standort oder Ortsname können sich geändert haben
  if (da.length !== ids.length || da.some((m) => !alt.has(m.bildId)) || ortsText(da).text !== K.gezeigt.ort.text) {
    const g = $("#k-fotos-gitter"), stand = g.scrollTop;
    zeigeFotos(da, grenzen);
    g.scrollTop = stand;
  }
}

async function ladeKarte() {
  if (!K.karte) karteAnlegen();
  // Filterauswahl wie in der Suche
  for (const [von, nach] of [["#f-kategorie", "#k-kategorie"], ["#f-jahr", "#k-jahr"]]) {
    const alt = $(nach).value;
    $(nach).innerHTML = $(von).innerHTML;
    $(nach).value = alt;
    if ($(nach).selectedIndex < 0) { $(nach).value = ""; fotosSchliessen(); }  // Kategorie inzwischen gelöscht
  }
  setTimeout(() => K.karte.invalidateSize(), 0);  // war die Ansicht versteckt, kennt Leaflet die Größe nicht
  const online = !!(S.einst.karte && S.einst.karte.online);
  if (online !== K.online) { K.online = online; K.kachelnNeu = true; }  // Einstellung geändert
  if (K.kachelnNeu) K.kacheln.redraw();
  if (K.ziel) {
    // Sprung zu einem bestimmten Foto: Kartenfilter (z. B. anderes Jahr) würden es ausblenden
    $("#k-kategorie").value = "";
    $("#k-jahr").value = "";
    fotosSchliessen();
    if (K.auswahlModus) K.auswahlEnde();
    K.einpassen = false;
    K.ladeNr = (K.ladeNr || 0) + 1;  // was noch mit den alten Filtern unterwegs ist, gilt nicht mehr
  }
  await kartenHinweis();  // vor dem Einpassen, damit die Fotos nicht unter dem Hinweis liegen
  // Kartenbilder abgeschaltet oder gelöscht: tief hineingezoomt bliebe nur eine graue Fläche
  if (K.kachelnNeu && !K.online && !K.ziel && K.info && !K.info.kacheln && K.karte.getZoom() > nahZoom()) K.karte.setZoom(nahZoom());
  K.kachelnNeu = false;
  // beim ersten Mal auf die Fotos einpassen, auch wenn die Karte bis eben noch leer war (Indexlauf)
  // von einem neueren Laden überholt: das springt dann auch zum Foto, hier wären die Fotos noch nicht da
  if (!await ladePunkte((!K.geladen || !K.punkte.length) && !K.ziel)) return;
  if (K.ziel) { const z = K.ziel; K.ziel = null; springeZu(z); }
}
window.ladeKarte = ladeKarte;
// erst beim nächsten Öffnen der Karte neu zeichnen: versteckt lüde sie die eben gelöschten Bilder gleich wieder herunter
window.kartenbilderNeu = () => { K.kachelnNeu = true; };
["#k-kategorie", "#k-jahr"].forEach((s) => $(s).addEventListener("change", () => {
  K.ziel = null;      // noch nicht ausgeführter Sprung zu einem Foto: der neue Filter gilt
  fotosSchliessen();  // die gezeigten Fotos passen sonst nicht mehr zum Filter
  ladePunkte(true).catch((e) => toast(e.message, true));
}));

function springeZu({ lat, lon, id }) {
  const m = K.marker.get(id);
  const p = m ? m.getLatLng() : L.latLng(lat, lon);
  if (!m) toast("Dieses Foto ist nicht mehr auf der Karte. Gezeigt wird die Stelle, an der es lag.");
  // alle Fotos an derselben Stelle zeigen, auch wenn sie bei diesem Zoom noch eine Gruppe bilden
  zeigeFotos([...K.marker.values()].filter((x) => x.getLatLng().distanceTo(p) < 30));
  // schmales Fenster: Die Fotoleiste läge über der Kartenmitte und damit über dem Foto
  const leiste = $("#k-fotos"), breite = K.karte.getSize().x, zoom = nahZoom(15);
  const verdeckt = !leiste.hidden && breite / 2 > leiste.offsetLeft - 40 ? (breite - leiste.offsetLeft) / 2 : 0;
  K.karte.setView(K.karte.unproject(K.karte.project([lat, lon], zoom).add([verdeckt, 0]), zoom), zoom);
}

// aus der Detailansicht: Karte öffnen und zum Foto springen
window.karteZeigen = (lat, lon, id) => {
  K.ziel = { lat, lon, id };
  zeige("karte");
};

/* ------------------------------------------------------------ Fotos zu einer Stelle */

// „Palma (46) · Es Molinar bei Palma (3)“ und darunter „Balearen, Spanien“
function ortsText(marker) {
  const n = new Map();
  const regionen = new Map();
  marker.forEach((m) => {
    const o = K.orte[m.ort];
    if (!o) return;
    const [kurz, ...weiter] = o.split(", ");
    n.set(kurz, (n.get(kurz) || 0) + 1);
    const r = weiter.join(", ");
    if (r) regionen.set(r, (regionen.get(r) || 0) + 1);
  });
  // die häufigste Region; liegen die Fotos in mehreren Ländern, die Länder nennen
  const reg = [...regionen.entries()].sort((a, b) => b[1] - a[1]);
  const laender = [...new Set(reg.map(([r]) => r.split(", ").pop()))];
  const rest = !reg.length ? "" : laender.length > 1 ? laender.slice(0, 4).join(", ") + (laender.length > 4 ? " u. a." : "")
    : reg.length > 1 && reg[1][1] * 4 > reg[0][1] ? laender[0] : reg[0][0];
  const liste = [...n.entries()].sort((a, b) => b[1] - a[1]);
  if (!liste.length) return { kurz: "", text: "" };
  const teile = liste.slice(0, 4).map(([o, z]) => liste.length > 1 ? `${o} (${z.toLocaleString("de")})` : o);
  // für den Suchchip: bei Fotos aus mehreren Ländern nicht nur den häufigsten Ort nennen
  return { kurz: laender.length > 1 ? laender.slice(0, 3).join(", ") : liste[0][0], mehrere: liste.length > 1,
    text: teile.join(" · ") + (liste.length > 4 ? ` · und ${liste.length - 4} weitere` : "") + (rest ? `\n${rest}` : "") };
}

// grenzen: nur beim aufgezogenen Rechteck. Sonst gelten genau diese Fotos (das umschließende Rechteck einer
// Gruppe enthielte auch Fotos der Nachbargruppen).
function zeigeFotos(marker, grenzen) {
  if (!marker.length) { $("#k-fotos").hidden = true; return; }
  // Gruppe oder Foto angeklickt: ein vorher aufgezogenes Rechteck gehört nicht zu diesen Fotos
  if (!grenzen && K.rechteck) { K.rechteck.remove(); K.rechteck = null; }
  K.gezeigt = { ids: marker.map((m) => m.bildId), grenzen: grenzen || null, ort: ortsText(marker) };
  $("#k-fotos-titel").textContent = `${marker.length.toLocaleString("de")} ${marker.length === 1 ? "Foto" : "Fotos"}`;
  $("#k-fotos-ort").textContent = K.gezeigt.ort.text || "Ort unbekannt";
  const max = 300;
  $("#k-fotos-gitter").innerHTML = marker.slice(0, max).map((m) =>
    `<img loading="lazy" tabindex="0" role="button" src="${vorschauUrl(m.bildId)}" data-id="${m.bildId}" title="${esc(K.orte[m.ort] || "")}" alt="">`).join("")
    + (marker.length > max ? `<div class="hinweis">… und ${(marker.length - max).toLocaleString("de")} weitere. „In der Suche zeigen“ zeigt alle.</div>` : "");
  $("#k-fotos").hidden = false;
  $("#k-fotos-gitter").scrollTop = 0;  // sonst begänne die nächste Gruppe dort, wohin die vorige gescrollt war
}

$("#k-fotos-gitter").addEventListener("click", (e) => {
  const img = e.target.closest("img[data-id]");
  if (!img) return;
  vollbildZeigen(ansichtUrl(img.dataset.id, 3000));
});
$("#k-fotos-gitter").addEventListener("keydown", (e) => {  // mit der Tabulatortaste erreicht: Eingabetaste wie Klick
  if (e.key === "Enter" && e.target.matches("img[data-id]")) { e.preventDefault(); e.target.click(); }
});
function fotosSchliessen() {
  $("#k-fotos").hidden = true;
  K.gezeigt = null;
  if (K.rechteck) { K.rechteck.remove(); K.rechteck = null; }
}
$("#k-fotos-zu").onclick = fotosSchliessen;

function grenzenText(b) {
  // etwas Rand, damit Fotos genau auf der Kante (Rundung) dabei sind
  const r = 0.00005;
  return [b.getSouth() - r, b.getWest() - r, b.getNorth() + r, b.getEast() + r].map((x) => x.toFixed(5)).join(",");
}

function inSucheZeigen(grenzen, text) {
  window.bereichFilter(grenzenText(grenzen), text, { kategorie: $("#k-kategorie").value, jahr: $("#k-jahr").value });
}
$("#k-fotos-suche").onclick = async () => {
  if (!K.gezeigt) return;
  const o = K.gezeigt.ort;
  const text = o.kurz ? `Karte: ${o.kurz}${o.mehrere ? " und Umgebung" : ""}` : "Kartenbereich";
  if (K.gezeigt.grenzen) { inSucheZeigen(K.gezeigt.grenzen, text); return; }
  try {
    const r = await api("/api/karte/auswahl", { json: { ids: K.gezeigt.ids } });
    window.bereichFilter(r.bereich, text, { kategorie: $("#k-kategorie").value, jahr: $("#k-jahr").value });
  } catch (e) { toast(e.message, true); }
};
$("#k-ausschnitt").onclick = () => inSucheZeigen(K.karte.getBounds(), "Kartenausschnitt");

/* ------------------------------------------------------------ Bereich aufziehen */

function bereichAuswahl() {
  // Das Rechteck, das gerade aufgezogen wird. Das bisherige (K.rechteck) bleibt mit seiner Fotoleiste stehen, bis das
  // neue fertig ist: nach einem bloßen Klick oder Esc stand die Leiste sonst ohne ihren Rahmen da.
  let start = null, neu = null;
  const ende = () => {
    if (neu) neu.remove();
    start = neu = null;
    K.auswahlModus = false;
    $("#k-bereich").classList.remove("aktiv");
    $("#landkarte").classList.remove("auswahl");
    K.karte.dragging.enable();
    // erst nach dem zweiten Klick eines Doppelklicks: der erste beendet den Modus, der zweite zoomte sonst die Karte
    setTimeout(() => { if (!K.auswahlModus) K.karte.doubleClickZoom.enable(); }, 600);
    setTimeout(zurueckZurMitte);  // im Bereichsmodus aufgeschoben
  };
  K.auswahlEnde = ende;
  $("#k-bereich").onclick = () => {
    if (K.auswahlModus) { ende(); return; }
    K.auswahlModus = true;
    $("#k-bereich").classList.add("aktiv");
    $("#landkarte").classList.add("auswahl");
    K.karte.dragging.disable();
    K.karte.doubleClickZoom.disable();
    toast("Ein Rechteck aufziehen: mit gedrückter Maustaste oder mit dem Finger");
  };
  const abschliessen = (e) => {
    if (!start) return;
    if (e) {
      // sehr schnell gezogen: zwischen Drücken und Loslassen kam womöglich keine Bewegung an
      const g = K.karte.getSize(), p = K.karte.mouseEventToContainerPoint(e);
      const ecke = L.point(Math.min(g.x, Math.max(0, p.x)), Math.min(g.y, Math.max(0, p.y)));
      neu.setBounds(L.latLngBounds(start, K.karte.containerPointToLatLng(ecke)));
    }
    const rahmen = neu, b = rahmen.getBounds();
    neu = null;
    ende();
    const a = K.karte.latLngToContainerPoint(b.getNorthWest()), z = K.karte.latLngToContainerPoint(b.getSouthEast());
    if (Math.abs(a.x - z.x) < 6 && Math.abs(a.y - z.y) < 6) { rahmen.remove(); return; }  // nur geklickt, kein Rechteck
    if (K.rechteck) K.rechteck.remove();
    K.rechteck = rahmen;
    const drin = [...K.marker.values()].filter((m) => imRechteck(b, m));
    if (!drin.length) { toast("In diesem Bereich sind keine Fotos."); fotosSchliessen(); return; }
    zeigeFotos(drin, b);
  };
  // Esc: ein angefangenes Rechteck verwerfen, sonst die Fotoleiste schließen
  window.karteAbbrechen = () => { if (K.auswahlModus) ende(); else fotosSchliessen(); };
  const anfangen = (ecke) => {
    if (neu) neu.remove();
    start = ecke;
    neu = L.rectangle(L.latLngBounds(start, start), { color: "#22d3ee", weight: 2, fillOpacity: 0.12, interactive: false }).addTo(K.karte);
  };
  K.karte.on("mousedown", (e) => {
    if (!K.auswahlModus) return;
    // Maus außerhalb der Karte losgelassen (z. B. über der Leiste): trotzdem abschließen
    document.addEventListener("mouseup", abschliessen, { once: true });
    anfangen(e.latlng);
  });
  K.karte.on("mousemove", (e) => {
    if (start && e.originalEvent.buttons === 0) { abschliessen(); return; }
    if (start) neu.setBounds(L.latLngBounds(start, e.latlng));
  });
  // Mit dem Finger meldet der Browser beim Ziehen keine Mausbewegungen: Es geschah gar nichts. Die Berührung geht immer
  // an das Element, auf dem sie begann, auch außerhalb der Karte. Zwei Finger vergrößern wie sonst.
  const feld = $("#landkarte");
  feld.addEventListener("touchstart", (e) => {
    if (!K.auswahlModus || e.target.closest(".leaflet-control")) return;
    if (e.touches.length > 1) { if (neu) neu.remove(); start = neu = null; return; }
    e.preventDefault();  // sonst folgte auf das Antippen noch ein Mausklick
    anfangen(K.karte.mouseEventToLatLng(e.touches[0]));
  }, { passive: false });
  feld.addEventListener("touchmove", (e) => {
    if (!start) return;
    e.preventDefault();
    neu.setBounds(L.latLngBounds(start, K.karte.mouseEventToLatLng(e.touches[0])));
  }, { passive: false });
  feld.addEventListener("touchend", (e) => { abschliessen(e.changedTouches[0]); });
  feld.addEventListener("touchcancel", () => { if (start) ende(); });
}

/* ------------------------------------------------------------ kleine Karte beim Bild */

let miniKarte = null, miniKacheln = null;
let miniSicht = null;  // Ausschnitt der kleinen Karte: bleibt, wenn dasselbe Bild neu gezeichnet wird (z. B. neue Kategorie)
window.miniKarteZeigen = (el, lat, lon, id) => {
  if (miniKarte) { miniKarte.remove(); miniKarte = miniKacheln = null; }
  if (!el) return;
  const online = !!(S.einst.karte && S.einst.karte.online);
  miniKarte = L.map(el, { zoomControl: false, scrollWheelZoom: false, attributionControl: true });
  zoomKnoepfe(miniKarte);
  const art = [id, lat, lon, online].join();  // anderes Bild, anderer Standort, online statt offline: von vorn
  if (!miniSicht || miniSicht.art !== art) miniSicht = { art, mitte: [lat, lon], zoom: online ? 14 : 5 };
  miniKarte.setView(miniSicht.mitte, miniSicht.zoom);
  miniKarte.on("moveend", (e) => { miniSicht = { art, mitte: e.target.getCenter(), zoom: e.target.getZoom() }; });
  miniKacheln = grundkarte(miniKarte);
  L.circleMarker([lat, lon], { radius: 7, color: "#fff", weight: 2, fillColor: "#8b5cf6", fillOpacity: 1 })
    .addTo(miniKarte).bindTooltip("Auf der großen Karte zeigen").on("click", () => window.karteZeigen(lat, lon, id));
};
