"""Orte und Karte.

* Ortsnamen ohne Internet: Zu den GPS-Koordinaten eines Fotos wird der nächste Ort aus einer mitgelieferten
  Liste gesucht (GeoNames, alle Orte ab 1.000 Einwohnern). So lässt sich nach „München“ oder „Italien“ suchen.
* Kartenkacheln: Der Server holt sie nur, wenn die Karte in den Einstellungen eingeschaltet ist, von
  OpenStreetMap (mit eigener Kennung, höchstens zwei Verbindungen gleichzeitig, wie es die Nutzungsregeln
  verlangen) und legt sie im Datenordner ab. Einmal geladene Kacheln funktionieren danach auch offline.
"""
from __future__ import annotations

import gzip
import json
import logging
import math
import re
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np

from . import __version__
from .datenbank import Datenbank
from .einstellungen import daten_ordner
from .klassifizierung import abstand_m

log = logging.getLogger(__name__)
ORTE_ORDNER = Path(__file__).with_name("orte")

MAX_ABSTAND_ORT_KM = 30       # weiter weg (Meer, Wüste): kein Ortsname
MAX_ABSTAND_LAND_KM = 150     # aber das Land noch, z. B. auf einer Fähre
STADT_EINWOHNER = 50_000      # „bei Hamburg“: nächste größere Stadt im Umkreis
MAX_ABSTAND_STADT_KM = 25

KACHEL_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
KACHEL_ALTER_TAGE = 30        # danach bei Verbindung neu laden, sonst die alte weiter zeigen
BENUTZER_KENNUNG = f"ImgSortSearch/{__version__} (+https://github.com/nambolo/imgsortsearch)"

# erhöhen, wenn sich die Ortssuche ändert: dann werden die Orte aller Bilder einmal neu bestimmt (2: Bezirke wie "Lyon 03"
# zählen zu ihrer Stadt; 3: Stadt nur im selben Land, gebräuchliche Namen für Länder und Regionen; 4: deutsche Namen
# weiterer Städte; 5: Stadtstaaten und Stadtteile wie Manhattan zählen zu ihrer Stadt, deutsche Regionsnamen; 6: weitere
# Stadtteile wie Porz, Mestre und Venice Beach, Istanbul, Bangkok ... als Ganzes)
ORTE_STAND = "6"

# Die Liste nennt Länder amtlich ("Korea, Republik", "Russische Föderation"): "Südkorea" und "Russland" fanden nichts, und
# die Karte, die das Land hinter dem letzten Komma liest, zeigte "Republik"
LAND_NAMEN = {
    "BN": "Brunei", "BO": "Bolivien", "CI": "Elfenbeinküste", "FK": "Falklandinseln", "FM": "Mikronesien", "IR": "Iran",
    "KP": "Nordkorea", "KR": "Südkorea", "LA": "Laos", "MD": "Moldau", "MF": "Saint-Martin", "PS": "Palästina",
    "RU": "Russland", "SH": "St. Helena", "SX": "Sint Maarten", "SY": "Syrien", "TW": "Taiwan", "TZ": "Tansania",
    "US": "USA", "VA": "Vatikanstadt", "VE": "Venezuela", "BQ": "Karibische Niederlande"}
# weitere Namen, unter denen man das Land sucht
LAND_SUCHE = {
    "US": "Amerika", "GB": "Großbritannien UK", "NL": "Holland", "CZ": "Tschechei", "AE": "Emirate VAE",
    "BY": "Weißrussland", "CI": "Côte d'Ivoire", "MM": "Birma Burma", "MD": "Moldawien", "MK": "Mazedonien",
    "TL": "Osttimor", "SZ": "Swasiland", "BQ": "Bonaire Sint Eustatius Saba"}
# Englische Namen, ä/ö/ü als ae/oe/ue ("OErebro") und in Frankreich die Regionen von vor 2016 (Straßburg lag in "Lorraine")
REGION_NAMEN = {
    "BE.BRU": "Brüssel", "BE.VLG": "Flandern", "BE.WAL": "Wallonien",
    "AU.05": "Südaustralien", "AU.08": "Westaustralien",
    "CY.03": "Larnaka", "CY.04": "Nikosia", "CY.06": "Paphos",
    "CZ.52": "Prag", "CZ.78": "Südmähren", "CZ.79": "Südböhmen", "CZ.80": "Vysočina", "CZ.81": "Region Karlsbad",
    "CZ.82": "Region Königgrätz", "CZ.83": "Region Liberec", "CZ.84": "Region Olmütz", "CZ.85": "Mährisch-Schlesien",
    "CZ.86": "Region Pardubice", "CZ.87": "Region Pilsen", "CZ.88": "Mittelböhmen", "CZ.89": "Region Ústí",
    "CZ.90": "Region Zlín",
    "DK.17": "Hauptstadtregion", "DK.18": "Mitteljütland", "DK.19": "Nordjütland", "DK.20": "Seeland", "DK.21": "Süddänemark",
    "EG.02": "Rotes Meer", "EG.07": "Ismailia", "EG.08": "Gizeh", "EG.11": "Kairo", "EG.15": "Sues", "EG.16": "Assuan",
    "EG.26": "Südsinai", "EG.27": "Nordsinai",
    "ES.32": "Navarra", "ES.34": "Asturien", "ES.39": "Kantabrien", "ES.52": "Aragonien", "ES.54": "Kastilien-La Mancha",
    "ES.55": "Kastilien und León", "ES.58": "Galicien", "ES.59": "Baskenland",
    "FI.02": "Südwestfinnland", "FI.05": "Kanta-Häme", "FI.07": "Päijät-Häme", "FI.09": "Südkarelien", "FI.10": "Südsavo",
    "FI.11": "Nordsavo", "FI.12": "Nordkarelien", "FI.13": "Mittelfinnland", "FI.14": "Südösterbotten",
    "FI.15": "Österbotten", "FI.16": "Mittelösterbotten", "FI.17": "Nordösterbotten", "FI.19": "Lappland",
    "FR.24": "Centre-Val de Loire", "FR.27": "Bourgogne-Franche-Comté", "FR.28": "Normandie", "FR.32": "Hauts-de-France",
    "FR.44": "Grand Est", "FR.53": "Bretagne", "FR.75": "Nouvelle-Aquitaine", "FR.76": "Okzitanien",
    "FR.84": "Auvergne-Rhône-Alpes", "FR.94": "Korsika",
    "GB.NIR": "Nordirland", "GB.SCT": "Schottland",
    "GR.ESYE11": "Ostmakedonien und Thrakien", "GR.ESYE12": "Zentralmakedonien", "GR.ESYE13": "Westmakedonien",
    "GR.ESYE14": "Thessalien", "GR.ESYE22": "Ionische Inseln", "GR.ESYE23": "Westgriechenland",
    "GR.ESYE24": "Mittelgriechenland", "GR.ESYE25": "Peloponnes", "GR.ESYE31": "Attika", "GR.ESYE41": "Nördliche Ägäis",
    "GR.ESYE42": "Südliche Ägäis", "GR.ESYE43": "Kreta",
    "HR.01": "Bjelovar-Bilogora", "HR.02": "Brod-Posavina", "HR.03": "Dubrovnik-Neretva", "HR.04": "Istrien",
    "HR.05": "Karlovac", "HR.06": "Koprivnica-Križevci", "HR.07": "Krapina-Zagorje", "HR.08": "Lika-Senj",
    "HR.09": "Međimurje", "HR.10": "Osijek-Baranja", "HR.11": "Požega-Slawonien", "HR.12": "Primorje-Gorski kotar",
    "HR.13": "Šibenik-Knin", "HR.14": "Sisak-Moslavina", "HR.15": "Split-Dalmatien", "HR.16": "Varaždin",
    "HR.17": "Virovitica-Podravina", "HR.18": "Vukovar-Syrmien", "HR.19": "Zadar", "HR.20": "Gespanschaft Zagreb",
    "HR.21": "Zagreb",
    "IS.38": "Ostisland", "IS.39": "Hauptstadtregion", "IS.40": "Nordostisland", "IS.41": "Nordwestisland",
    "IS.42": "Südisland", "IS.43": "Reykjanes", "IS.44": "Westfjorde", "IS.45": "Westisland",
    "IT.01": "Abruzzen", "IT.02": "Basilikata", "IT.03": "Kalabrien", "IT.06": "Friaul-Julisch Venetien", "IT.10": "Marken",
    "IT.18": "Umbrien", "IT.19": "Aostatal",
    "JP.40": "Tokio",
    "LU.CA": "Luxemburg", "LU.ES": "Luxemburg", "LU.LU": "Luxemburg", "LU.ME": "Luxemburg",
    "MC.00": "Monaco", "MX.09": "Mexiko-Stadt",
    "NL.06": "Nordbrabant", "NL.07": "Nordholland", "NL.11": "Südholland",
    "NO.05": "Finnmark", "NO.08": "Møre og Romsdal", "NO.13": "Østfold", "NO.21": "Sør-Trøndelag",
    "PL.72": "Niederschlesien", "PL.73": "Kujawien-Pommern", "PL.74": "Łódź", "PL.75": "Lublin", "PL.76": "Lebus",
    "PL.77": "Kleinpolen", "PL.78": "Masowien", "PL.79": "Oppeln", "PL.80": "Karpatenvorland", "PL.81": "Podlachien",
    "PL.82": "Pommern", "PL.83": "Schlesien", "PL.84": "Heiligkreuz", "PL.85": "Ermland-Masuren", "PL.86": "Großpolen",
    "PL.87": "Westpommern",
    "PT.14": "Lissabon", "PT.23": "Azoren",
    "SE.03": "Gävleborg", "SE.07": "Jämtland", "SE.08": "Jönköping", "SE.15": "Örebro", "SE.16": "Östergötland",
    "SE.18": "Södermanland", "SE.22": "Värmland", "SE.23": "Västerbotten", "SE.24": "Västernorrland", "SE.25": "Västmanland",
    "SE.28": "Västra Götaland", "SE.27": "Skåne",
    "SM.07": "San Marino",
    "TN.03": "Kairouan", "TN.16": "Monastir", "TN.19": "Nabeul", "TN.23": "Sousse", "TN.28": "Médenine", "TN.32": "Sfax",
    "TR.12": "Bingöl", "TR.43": "Kütahya",
    "US.CA": "Kalifornien",
    "ZA.05": "Ostkap", "ZA.11": "Westkap"}

# Städte, die die Liste nur englisch oder in Landessprache kennt: "Kapstadt", "Marrakesch" und "Damaskus" fanden nichts
ORT_NAMEN = {
    ("Addis Ababa", "ET"): "Addis Abeba", ("Algiers", "DZ"): "Algier", ("Aqaba", "JO"): "Akaba",
    ("Arkhangel’sk", "RU"): "Archangelsk", ("Aswān", "EG"): "Assuan", ("Brunico", "IT"): "Bruneck",
    ("Cape Town", "ZA"): "Kapstadt", ("Carthage", "TN"): "Karthago", ("Damascus", "SY"): "Damaskus",
    ("Dar es Salaam", "TZ"): "Daressalam", ("Djibouti", "DJ"): "Dschibuti", ("Donetsk", "UA"): "Donezk",
    ("Dunkirk", "FR"): "Dünkirchen", ("Giza", "EG"): "Gizeh", ("Guatemala City", "GT"): "Guatemala-Stadt",
    ("Havana", "CU"): "Havanna", ("Ho Chi Minh City", "VN"): "Ho-Chi-Minh-Stadt", ("Hong Kong", "HK"): "Hongkong",
    ("Irákleion", "GR"): "Heraklion", ("Karachi", "PK"): "Karatschi", ("Khartoum", "SD"): "Khartum",
    ("Kolkata", "IN"): "Kalkutta", ("Kuwait City", "KW"): "Kuwait-Stadt", ("Marrakesh", "MA"): "Marrakesch",
    ("Mogadishu", "SO"): "Mogadischu", ("Mosul", "IQ"): "Mossul", ("Muscat", "OM"): "Maskat",
    ("Nicosia", "CY"): "Nikosia", ("Nijmegen", "NL"): "Nimwegen", ("Novosibirsk", "RU"): "Nowosibirsk",
    ("Ostend", "BE"): "Ostende", ("Panama City", "PA"): "Panama-Stadt", ("Pátra", "GR"): "Patras",
    ("Rostov-on-Don", "RU"): "Rostow am Don", ("Sevastopol", "UA"): "Sewastopol",
    ("Sharm el-Sheikh", "EG"): "Scharm El-Scheich", ("Shiraz", "IR"): "Schiras", ("Singapore", "SG"): "Singapur",
    ("Siracusa", "IT"): "Syrakus", ("Sochi", "RU"): "Sotschi", ("Tabriz", "IR"): "Täbris", ("Taipei", "TW"): "Taipeh",
    ("Tashkent", "UZ"): "Taschkent", ("Tbilisi", "GE"): "Tiflis", ("Tehran", "IR"): "Teheran",
    ("Tripoli", "LY"): "Tripolis", ("Vatican City", "VA"): "Vatikanstadt", ("Vipiteno", "IT"): "Sterzing",
    ("Vladivostok", "RU"): "Wladiwostok", ("Volgograd", "RU"): "Wolgograd", ("Windhoek", "NA"): "Windhuk",
    ("Yalta", "UA"): "Jalta", ("Yekaterinburg", "RU"): "Jekaterinburg", ("Yerevan", "AM"): "Eriwan",
    ("Zanzibar", "TZ"): "Sansibar", ("Zaragoza", "ES"): "Saragossa", ("Århus", "DK"): "Aarhus"}
# weitere Namen, unter denen man die Stadt sucht
ORT_SUCHE = {
    ("A Coruña", "ES"): "La Coruña", ("Bratislava", "SK"): "Pressburg", ("Chisinau", "MD"): "Kischinau",
    ("Cluj-Napoca", "RO"): "Klausenburg", ("Colmar", "FR"): "Kolmar", ("Cusco", "PE"): "Cuzco",
    ("Delhi", "IN"): "Neu-Delhi", ("Guangzhou", "CN"): "Kanton", ("Ho Chi Minh City", "VN"): "Saigon",
    ("Kaliningrad", "RU"): "Königsberg", ("Kathmandu", "NP"): "Katmandu", ("Katowice", "PL"): "Kattowitz",
    ("Kharkiv", "UA"): "Charkiw Charkow", ("Košice", "SK"): "Kaschau", ("Kyoto", "JP"): "Kioto",
    ("Mariánské Lázně", "CZ"): "Marienbad", ("Marrakesh", "MA"): "Marrakech", ("Mumbai", "IN"): "Bombay",
    ("Olomouc", "CZ"): "Olmütz", ("Pécs", "HU"): "Fünfkirchen", ("Shanghai", "CN"): "Schanghai",
    ("Sibiu", "RO"): "Hermannstadt", ("Sighișoara", "RO"): "Schäßburg", ("Sopron", "HU"): "Ödenburg",
    ("Split", "HR"): "Spalato", ("Timişoara", "RO"): "Temeswar", ("Varanasi", "IN"): "Benares",
    ("Vatican City", "VA"): "Vatikan", ("Vilnius", "LT"): "Wilna"}
# Stadtteile von Dubai mit eigener hoher Einwohnerzahl, deren Abstand zum Mittelpunkt Dubais in der Liste (weit draußen
# in der Wüste) zu groß ist, um sie daran zu erkennen: der Burj Khalifa lag "bei Dayrah". Battir ist ein Dorf mit falscher
# Einwohnerzahl, ganz Bethlehem lag "bei Battir"
KEINE_STADT = {("Battir", "PS"), ("Dayrah", "AE"), ("Jebel Ali", "AE")}
# Teile einer Stadt, die die Liste als eigene Großstadt führt oder in einem anderen Land als ihre Stadt: (Name, Land, Region)
# -> (Stadt, Land) wie in der Liste. Fotos aus New York verteilten sich im Ortsfilter auf fünf "Städte", der Las Vegas Strip
# stand unter "Paradise" und die Klagemauer unter "Battir"
TEIL_VON = {
    **{(n, "US", "NY"): ("New York", "US") for n in (
        "Manhattan", "Brooklyn", "Queens", "The Bronx", "Staten Island", "Bayside", "Briarwood", "Coney Island", "Fordham",
        "Jamaica", "Kings Bridge", "Parkchester", "Queens Village", "South Ozone Park", "Wakefield", "Washington Heights")},
    **{(n, "US", "NV"): ("Las Vegas", "US") for n in ("Enterprise", "Paradise", "Spring Valley", "Sunrise Manor")},
    **{(n, "CA", "08"): ("Toronto", "CA") for n in ("Etobicoke", "Woburn")}, ("Old City", "PS", "WE"): ("Jerusalem", "IL"),
    # Fotos aus Köln-Porz, Venedig-Mestre oder vom Flughafen Tokio-Haneda fehlten im Ortsfilter bei Köln, Venedig und Tokio
    **{(n, "DE", "07"): ("Köln", "DE") for n in ("Porz am Rhein", "Rodenkirchen", "Wahn-Heide")},
    ("Rheinhausen", "DE", "07"): ("Duisburg", "DE"), ("Wattenscheid", "DE", "07"): ("Bochum", "DE"),
    ("Mestre", "IT", "20"): ("Venedig", "IT"),
    **{(n, "IT", "07"): ("Rom", "IT") for n in ("Acilia-Castel Fusano-Ostia Antica", "Lido di Ostia")},
    ("Quarto Oggiaro", "IT", "09"): ("Mailand", "IT"), ("Juan-les-Pins", "FR", "93"): ("Antibes", "FR"),
    ("Praga Południe", "PL", "78"): ("Warschau", "PL"), ("Fordon", "PL", "73"): ("Bydgoszcz", "PL"),
    ("Zemun", "RS", "SE"): ("Belgrad", "RS"), ("Petržalka", "SK", "02"): ("Bratislava", "SK"),
    ("Kisela Voda", "MK", "F6"): ("Skopje", "MK"), ("East Helsinki", "FI", "01"): ("Helsinki", "FI"),
    **{(n, "EE", "01"): ("Tallinn", "EE") for n in ("Haabersti", "Lasnamäe", "Mustamäe")},
    ("Saltivka", "UA", "07"): ("Kharkiv", "UA"), ("Sykhiv", "UA", "15"): ("Lviv", "UA"),
    ("Cheremushky", "UA", "17"): ("Odesa", "UA"),
    ("Muratpaşa", "TR", "07"): ("Antalya", "TR"), ("Karşıyaka", "TR", "35"): ("Izmir", "TR"),
    ("Nilüfer", "TR", "16"): ("Bursa", "TR"),
    **{(n, "GB", "ENG"): ("London", "GB") for n in (
        "Bexley", "Chingford", "Dagenham", "Enfield Town", "Feltham", "Harrow", "Hayes", "Hounslow", "Purley", "Romford",
        "South Croydon", "Southall", "Sutton", "Uxbridge")},
    ("Hove", "GB", "ENG"): ("Brighton", "GB"), ("Bletchley", "GB", "ENG"): ("Milton Keynes", "GB"),
    **{(n, "US", "CA"): ("Los Angeles", "US") for n in ("Venice", "Wilmington")},
    **{(n, "US", "FL"): ("Miami", "US") for n in ("Allapattah", "Flagami")},
    ("Dorchester", "US", "MA"): ("Boston", "US"), ("Maryvale", "US", "AZ"): ("Phoenix", "US"),
    **{(n, "CA", "10"): ("Québec", "CA") for n in ("Beauport", "Charlesbourg", "Sainte-Foy")},
    **{(n, "CA", "08"): ("Ottawa", "CA") for n in ("Gloucester", "Nepean", "Orléans")},
    **{(n, "JP", "40"): ("Tokio", "JP") for n in (
        "Aoi", "Aoto", "Edogawe", "Funabori", "Haneda", "Hirai", "Horikiri", "Ichinoe", "Ikegami", "Kamata", "Kanamachi",
        "Katsushika", "Mizue", "Rokuchō", "Takenotsuka", "Toneri", "Ōmorinaka", "Ōta")},
    ("Soweto", "ZA", "06"): ("Johannesburg", "ZA"), ("Manukau City", "NZ", "E7"): ("Auckland", "NZ")}
# weiter weg heißt nur zufällig so: Sutton gibt es in England mehrfach
MAX_ABSTAND_TEIL_KM = 40
# Stadtstaaten und Städte, die eine eigene Region sind ("Land.Region" oder "Land"): alles darin zählt zu ihnen. Fotos vom
# Wannsee standen sonst unter Potsdam, und Singapur und Hongkong zerfielen in ihre Stadtteile
STADT_REGION = {
    "AE.03": "Dubai", "AT.09": "Wien", "CN.22": "Peking", "CN.23": "Shanghai", "CZ.52": "Prag", "DE.04": "Hamburg",
    "DE.16": "Berlin", "GI": "Gibraltar", "HK": "Hongkong", "HU.05": "Budapest", "IN.07": "Delhi", "MC": "Monaco",
    "MX.09": "Mexiko-Stadt", "MY.14": "Kuala Lumpur", "RU.48": "Moskau", "RU.66": "Sankt Petersburg", "SG": "Singapur",
    "TH.40": "Bangkok", "TR.34": "Istanbul", "UA.12": "Kiew"}


# ------------------------------------------------------------------ Ortsnamen

_BEZIRK = re.compile(r".+ \d+\b")  # "Marseille 13", "Paris 15 Vaugirard"


class Ortsliste:
    """Die mitgelieferte Ortsliste, nach Breitengrad sortiert für eine schnelle Umkreissuche."""

    def __init__(self, ordner: Path = ORTE_ORDNER):
        lat, lon, ew, namen, cc, region, alt, teil, roh = [], [], [], [], [], [], [], [], []
        with gzip.open(ordner / "orte.tsv.gz", "rt", encoding="utf-8") as f:
            for zeile in f:
                t = zeile.rstrip("\n").split("\t")
                if len(t) < 7:
                    continue
                lat.append(float(t[0]))
                lon.append(float(t[1]))
                schluessel = (t[2], t[3])
                namen.append(ORT_NAMEN.get(schluessel, t[2]))
                cc.append(t[3])
                region.append(t[4])
                ew.append(int(t[5] or 0))
                alt.append(" ".join(x for x in (t[2] if schluessel in ORT_NAMEN else "", t[6],
                                                ORT_SUCHE.get(schluessel, "")) if x))
                teil.append(len(t) > 7 and t[7] == "1" or schluessel in KEINE_STADT  # Stadtteil (Bogenhausen, Kreuzberg)
                            or (t[2], t[3], t[4]) in TEIL_VON)
                roh.append((t[2], t[3]))
        tabellen = json.loads((ordner / "regionen.json").read_text("utf-8"))
        self.laender: dict[str, str] = tabellen["laender"]
        self.regionen: dict[str, str] = tabellen["regionen"]
        reihe = np.argsort(np.array(lat))
        self.lat = np.array(lat, dtype=np.float64)[reihe]
        self.lon = np.array(lon, dtype=np.float64)[reihe]
        self.ew = np.array(ew, dtype=np.int64)[reihe]
        # als „Stadt“ für „bei …“ und den Ortsfilter zählen nur größere Orte, keine Stadtteile
        self.cc = [cc[i] for i in reihe]
        self._cc = np.array(self.cc)
        self.stadt = (self.ew >= STADT_EINWOHNER) & ~np.array(teil, dtype=bool)[reihe]
        self.namen = [namen[i] for i in reihe]
        self.region = [region[i] for i in reihe]
        self.alt = [alt[i] for i in reihe]
        # nicht als Stadtteil markiert, aber einer: viel kleiner und nah an einer Großstadt (Billstedt, Hamburg), kleiner
        # und fast in ihrer Mitte (Mokotów, Warschau) oder ein nummerierter Bezirk. Fotos aus der Innenstadt von Lyon
        # standen sonst unter "Lyon 03", "Lyon 06" ... im Ortsfilter statt unter Lyon
        for i in np.flatnonzero(self.stadt):
            lat_, lon_, ew_, cc_ = self.lat[i], self.lon[i], self.ew[i], self.cc[i]
            n = (self._naechster(lat_, lon_, 15, nur_staedte=True, groesser_als=ew_ * 10, land=cc_)
                 or self._naechster(lat_, lon_, 5, nur_staedte=True, groesser_als=ew_ * 4, land=cc_))
            if n is None and _BEZIRK.match(self.namen[i]):
                n = self._naechster(lat_, lon_, 15, nur_staedte=True, groesser_als=ew_, land=cc_)
                if n is not None and not self.namen[i].startswith(self.namen[n[0]] + " "):
                    n = None
            if n is not None:
                self.stadt[i] = False
        # erst danach: an Jamaica (Queens) ist zu erkennen, dass Briarwood daneben keine eigene Stadt ist
        self.gehoert_zu = self._zugehoerig([roh[i] for i in reihe])  # Ort -> seine Stadt, wo sie feststeht
        self.stadt[list(self.gehoert_zu)] = False

    def _zugehoerig(self, roh: list[tuple[str, str]]) -> dict[int, int]:
        """Stadtstaaten (STADT_REGION) und einzelne Stadtteile (TEIL_VON): Nummer des Orts -> Nummer seiner Stadt."""
        groesster: dict[tuple[str, str], int] = {}  # (Name in der Liste oder deutscher Name, Land)
        for i, (name, cc) in enumerate(roh):
            for schluessel in {(name, cc), (self.namen[i], cc)}:
                if schluessel not in groesster or self.ew[i] > self.ew[groesster[schluessel]]:
                    groesster[schluessel] = i
        erg = {}
        for i, (name, cc) in enumerate(roh):
            stadt = STADT_REGION.get(cc) or STADT_REGION.get(f"{cc}.{self.region[i]}")
            ziel = (stadt, cc) if stadt else TEIL_VON.get((name, cc, self.region[i]))
            if ziel is None or groesster[ziel] == i:
                continue
            z = groesster[ziel]
            if stadt or abstand_m(self.lat[i], self.lon[i], self.lat[z], self.lon[z]) <= MAX_ABSTAND_TEIL_KM * 1000:
                erg[i] = z
        return erg

    def _naechster(self, lat: float, lon: float, max_km: float, nur_staedte: bool = False,
                   groesser_als: int = 0, land: str = "") -> tuple[int, float] | None:
        grad = max_km / 111.0
        a, b = np.searchsorted(self.lat, [lat - grad, lat + grad])
        if a >= b:
            return None
        la, lo = self.lat[a:b], self.lon[a:b]
        dlon = (lo - lon + 180) % 360 - 180
        km = 111.2 * np.sqrt((la - lat) ** 2 + (dlon * math.cos(math.radians(lat))) ** 2)
        # vor dem Vergleich: sonst gewann eine Großstadt knapp außerhalb des Umkreises, und es blieb gar keine übrig
        km = np.where(km <= max_km, km, np.inf)
        if nur_staedte:
            km = np.where(self.stadt[a:b], km, np.inf)
        if land:
            km = np.where(self._cc[a:b] == land, km, np.inf)
        if groesser_als:
            km = np.where(self.ew[a:b] > groesser_als, km, np.inf)
        if nur_staedte:
            # die größere Stadt gewinnt, wenn sie nicht viel weiter weg ist (Heumaden: Stuttgart, nicht Esslingen)
            rang = km - 5 * np.log10(np.maximum(self.ew[a:b], 1) / STADT_EINWOHNER)
            i = int(np.argmin(np.where(np.isfinite(km), rang, np.inf)))
        else:
            i = int(np.argmin(km))
        if not np.isfinite(km[i]):
            return None
        return a + i, float(km[i])

    def ort(self, lat: float, lon: float) -> dict:
        """{"name", "stadt", "region", "land", "text", "such"}; leere Texte, wenn nichts in der Nähe ist."""
        leer = {"name": "", "stadt": "", "region": "", "land": "", "text": "", "such": ""}
        if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
            return leer
        n = self._naechster(lat, lon, MAX_ABSTAND_LAND_KM)
        if n is None:
            return leer
        i, km = n
        cc = self.cc[i]
        amtlich = self.laender.get(cc, cc)
        land = LAND_NAMEN.get(cc, amtlich)
        land_such = " ".join(dict.fromkeys(t for t in (land, amtlich, LAND_SUCHE.get(cc, "")) if t))
        if km > MAX_ABSTAND_ORT_KM:
            return dict(leer, land=land, text=land, such=land_such)
        name = self.namen[i]
        schluessel = f"{cc}.{self.region[i]}"
        region_liste = self.regionen.get(schluessel, "")
        region = REGION_NAMEN.get(schluessel, region_liste)
        # "California" soll weiter Kalifornien finden, die überholten französischen Namen dagegen führten in die Irre
        region_such = region if region == region_liste or cc == "FR" else f"{region} {region_liste}"
        stadt = name if self.stadt[i] else ""
        such = [name, self.alt[i]]
        if not stadt:
            # Die Stadt nur aus demselben Land: Fotos aus Kehl standen im Ortsfilter unter "Straßburg", die aus Tarvis unter
            # "Villach". Gesucht werden darf die nahe Stadt jenseits der Grenze trotzdem
            s = ((self.gehoert_zu[i], 0.0) if i in self.gehoert_zu
                 else self._naechster(lat, lon, MAX_ABSTAND_STADT_KM, nur_staedte=True, land=cc))
            if s is not None:
                stadt = self.namen[s[0]]
            for n in dict.fromkeys(x[0] for x in (s, self._naechster(lat, lon, MAX_ABSTAND_STADT_KM, nur_staedte=True)) if x):
                such += [self.namen[n], self.alt[n]]
        # "Monte-Carlo, Monaco" statt "Monte-Carlo bei Monaco, Monaco"
        teile = [name + (f" bei {stadt}" if stadt and stadt not in (name, land) and " bei " not in name else "")]
        # Heißt der Ort wie sein Land, keine Region: hinter dem letzten Komma liest die Karte das Land, San Marino lag so
        # im Land "Borgo Maggiore"
        teile += [t for t in dict.fromkeys((region, land)) if t and t != name] if name != land else []
        return {"name": name, "stadt": stadt or name, "region": region, "land": land,
                "text": ", ".join(teile), "such": " ".join(t for t in such + [region_such, land_such] if t)}


_ortsliste: Ortsliste | None = None
_orte_lock = threading.Lock()


def ortsliste() -> Ortsliste:
    global _ortsliste
    with _orte_lock:
        if _ortsliste is None:
            _ortsliste = Ortsliste()
        return _ortsliste


def _gps_schluessel(lat, lon) -> str:
    return f"{lat:.4f},{lon:.4f}"


def orte_zuordnen(db: Datenbank, stop: threading.Event | None = None, fortschritt=None, nur=None) -> int:
    """Ortsnamen für alle Bilder mit (neuen oder geänderten) GPS-Daten eintragen. Liefert die Anzahl.
    ``nur``: nur diese Bilder ansehen (z. B. GPS im Metadaten-Editor geändert)."""
    if nur is None and db.meta("orte_stand") != ORTE_STAND:
        with db.verbindung() as v:
            v.execute("UPDATE bilder SET ort_fuer='' WHERE ort_fuer IS NOT NULL")
            v.execute("INSERT OR REPLACE INTO meta VALUES ('orte_stand', ?)", (ORTE_STAND,))
    bed, par = "", []
    if nur is not None:
        nur = [int(i) for i in nur]
        bed, par = f"id IN ({','.join('?' * len(nur))}) AND ", nur
    offen = db.abfrage(f"SELECT id, gps_lat, gps_lon, ort_fuer FROM bilder WHERE {bed}"
                       "((gps_lat IS NOT NULL AND gps_lon IS NOT NULL) OR ort_fuer IS NOT NULL)", par)
    offen = [r for r in offen if (None if r["gps_lat"] is None or r["gps_lon"] is None
                                  else _gps_schluessel(r["gps_lat"], r["gps_lon"])) != r["ort_fuer"]]
    if not offen:
        return 0
    liste = ortsliste()
    cache: dict[str, dict] = {}
    geaendert = 0
    for start in range(0, len(offen), 500):
        if stop is not None and stop.is_set():
            break
        updates = []
        for r in offen[start:start + 500]:
            if r["gps_lat"] is None or r["gps_lon"] is None:  # GPS weggefallen
                updates.append(("", "", "", "", "", None, r["id"], r["gps_lat"], r["gps_lon"]))
                continue
            k = _gps_schluessel(r["gps_lat"], r["gps_lon"])
            if k not in cache:
                cache[k] = liste.ort(r["gps_lat"], r["gps_lon"])
            o = cache[k]
            updates.append((o["text"], o["name"], o["stadt"], o["land"], o["such"], k, r["id"],
                            r["gps_lat"], r["gps_lon"]))
        with db.verbindung() as v:
            # nur, wenn der Standort noch derselbe ist (inzwischen im Metadaten-Editor geändert: dort schon eingetragen)
            v.executemany("UPDATE bilder SET ort=?, ort_name=?, ort_stadt=?, ort_land=?, ort_such=? "
                          "WHERE id=? AND gps_lat IS ? AND gps_lon IS ?", [u[:5] + u[6:] for u in updates])
        # Erst wenn der Ort auch im Suchtext steht, gilt das Bild als erledigt (ort_fuer). Wurde das Programm vorher
        # geschlossen, war der Ort zwar zu sehen, aber dauerhaft nicht zu finden
        db.suchtext_aktualisieren_viele(u[6] for u in updates)
        with db.verbindung() as v:
            v.executemany("UPDATE bilder SET ort_fuer=? WHERE id=? AND gps_lat IS ? AND gps_lon IS ?",
                          [u[5:] for u in updates])
        geaendert += len(updates)
        if fortschritt is not None:
            fortschritt(geaendert, len(offen))
    ortsliste_freigeben()  # rund 40 MB, wird erst beim nächsten Indexlauf wieder gebraucht
    return geaendert


def ortsliste_freigeben() -> None:
    global _ortsliste
    with _orte_lock:
        _ortsliste = None


def ort_bedingung(wert: str) -> tuple[str, list]:
    """Filter „Ort“: ``land:Italien`` oder ``ort:München`` (der Ort selbst und Orte bei München)."""
    art, _, name = (wert or "").partition(":")
    if not name:
        return "1=1", []
    if art == "land":
        return "ort_land=?", [name]
    # ort_stadt ist bei Orten ohne größere Stadt der Ort selbst. Auch nach ort_name zu suchen, mischte gleichnamige Stadtteile
    # anderer Städte bei (Neustadt bei Dresden unter "Neustadt"), und es kamen mehr Bilder als in der Liste stand
    return "ort_stadt=?", [name]


def bereich_bedingung(wert: str) -> tuple[str, list]:
    """Filter „Kartenbereich“: ``süd,west,nord,ost`` in Grad. Über die Datumsgrenze hinweg ist west > ost."""
    try:
        s, w, n, o = (float(x) for x in wert.split(","))
    except (ValueError, AttributeError):
        return "1=1", []
    if s > n:
        s, n = n, s
    if o - w >= 360:
        return "(gps_lat BETWEEN ? AND ?)", [s, n]
    w = (w + 180) % 360 - 180
    o = (o + 180) % 360 - 180
    if w <= o:
        return "(gps_lat BETWEEN ? AND ? AND gps_lon BETWEEN ? AND ?)", [s, n, w, o]
    return "(gps_lat BETWEEN ? AND ? AND (gps_lon >= ? OR gps_lon <= ?))", [s, n, w, o]


# ------------------------------------------------------------------ Kartenkacheln

class Kacheln:
    """Kartenkacheln aus dem Zwischenspeicher im Datenordner, fehlende auf Wunsch aus dem Internet."""

    def __init__(self, ordner: Path | None = None, holen=None):
        self.ordner = ordner or daten_ordner() / "kacheln"
        self._holen = holen or self._aus_dem_netz
        self._gleichzeitig = threading.BoundedSemaphore(2)  # OSM: höchstens 2 Verbindungen
        self.offline_bis = 0.0       # nach einem Netzfehler eine Weile nicht erneut versuchen
        self.letzter_fehler = ""

    def pfad(self, z: int, x: int, y: int) -> Path:
        return self.ordner / str(z) / str(x) / f"{y}.png"

    @staticmethod
    def gueltig(z: int, x: int, y: int) -> bool:
        return 0 <= z <= 19 and 0 <= x < 2 ** z and 0 <= y < 2 ** z

    @staticmethod
    def _gespeichert(p: Path) -> tuple[bytes | None, bool]:
        """(Kachel, noch frisch) aus dem Zwischenspeicher; None, wenn sie fehlt oder die Datei kein Bild ist
        (nach einem Absturz beim Schreiben, sonst bliebe dort 30 Tage lang ein Loch in der Karte)."""
        try:
            daten = p.read_bytes()
            alter = time.time() - p.stat().st_mtime
        except OSError:
            return None, False
        if not daten.startswith((b"\x89PNG", b"\xff\xd8")):
            return None, False
        return daten, alter < KACHEL_ALTER_TAGE * 86400

    def _aus_dem_netz(self, url: str) -> bytes:
        anfrage = urllib.request.Request(url, headers={"User-Agent": BENUTZER_KENNUNG})
        with urllib.request.urlopen(anfrage, timeout=10) as antwort:
            daten = antwort.read()
        if not daten.startswith(b"\x89PNG") and not daten.startswith(b"\xff\xd8"):
            raise ValueError("Antwort ist kein Bild")
        return daten

    def kachel(self, z: int, x: int, y: int, online: bool, url: str = KACHEL_URL) -> bytes | None:
        if not self.gueltig(z, x, y):
            return None
        p = self.pfad(z, x, y)
        alt, frisch = self._gespeichert(p)
        if alt is not None and (frisch or not online):
            return alt
        if not online or time.time() < self.offline_bis:
            return alt
        with self._gleichzeitig:
            da, frisch = self._gespeichert(p)
            if da is not None and frisch:
                return da  # inzwischen von einer parallelen Anfrage geholt
            if time.time() < self.offline_bis:
                return alt  # beim Warten kam heraus: keine Verbindung. Nicht jede Kachel einzeln 10 s versuchen
            pause = self.offline_bis
            try:
                daten = self._holen(url.format(z=z, x=x, y=y))
            except urllib.error.HTTPError as ex:
                self.letzter_fehler = f"Kartenserver: {ex.code}"
                if ex.code in (403, 429):  # gesperrt oder zu viele Anfragen: länger Pause
                    self.offline_bis = time.time() + 600
                return alt
            except Exception as ex:  # keine Verbindung
                self.letzter_fehler = str(getattr(ex, "reason", ex))
                self.offline_bis = time.time() + 60
                return alt
        # Hat der Kartenserver der zweiten Verbindung inzwischen "zu viele Anfragen" gemeldet, bleibt es bei der Pause
        if self.offline_bis == pause:
            self.offline_bis = 0.0
            self.letzter_fehler = ""
        # eigener Name je Anfrage: Karte und kleine Karte im Detail holen dieselbe Kachel auch gleichzeitig
        tmp = p.with_suffix(f".{threading.get_ident()}.tmp")
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_bytes(daten)
            tmp.replace(p)
        except OSError as ex:  # Platte voll, Datei gerade in Benutzung: anzeigen geht trotzdem
            log.warning("Kartenkachel nicht gespeichert: %s", ex)
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
        return daten

    def groesse(self) -> tuple[int, int]:
        """(Anzahl, Bytes) der gespeicherten Kacheln."""
        if not self.ordner.exists():
            return 0, 0
        n = b = 0
        for p in self.ordner.rglob("*.png"):
            n += 1
            try:
                b += p.stat().st_size
            except OSError:
                pass
        return n, b

    def leeren(self) -> None:
        import shutil
        if self.ordner.exists():
            shutil.rmtree(self.ordner, ignore_errors=True)
