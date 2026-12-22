"""Moteur de recherche EasyTrip.

Lancez-le avec :
    python server.py

Il répond à POST /api/itineraries et POST /api/train-itineraries avec de
VRAIS horaires, obtenus en direct auprès d'API publiques et gratuites
(aucune clé nécessaire) :

- Transitous (https://transitous.org, moteur MOTIS) : géocodage des villes et
  horaires réels des trains (SNCF, TGV INOUI, OUIGO, TER, Trenitalia...) et des
  cars longue distance (FlixBus, BlaBlaCar Bus...), à partir des données
  ouvertes publiées par les transporteurs.
- Collecte : un fil d'arrière-plan relève régulièrement prix et horaires et les
  range dans une petite base (voir collector.py et store.py), publiée sur
  GET /api/departures.
- API publique : GET /api/v1/..., avec une clé créée dans /parametres/ (voir api.py).
- OSRM (https://project-osrm.org) : distance et durée réelles par la route,
  utilisées pour le covoiturage.

Les prix des billets ne sont publiés par aucune API ouverte : chaque trajet
renvoie donc vers le site officiel du vendeur pour le tarif et l'achat.
"""

from __future__ import annotations

import hmac
import json
import math
import os
import re
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import date as date_type, datetime, timedelta, timezone
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote_plus, unquote, urlencode, urlparse
from urllib.request import Request, urlopen

import api
import collector
import places
import prices
import store

try:
    from zoneinfo import ZoneInfo
    PARIS = ZoneInfo("Europe/Paris")
except Exception:  # Windows sans tzdata : heure d'hiver par défaut
    PARIS = timezone(timedelta(hours=1))


ROOT = Path(__file__).resolve().parent
# Render fournit PORT et exige une écoute sur 0.0.0.0.
PORT = int(os.environ.get("PORT") or os.environ.get("EASYTRIP_PORT", "8000"))
HOST = os.environ.get("EASYTRIP_HOST") or ("0.0.0.0" if os.environ.get("PORT") else "127.0.0.1")
# Seuls ces fichiers sont publics : jamais .env, server.py ou data/.
PUBLIC_FILES = {"/", "/staff", "/staff/", "/staff/index.html", "/parametres", "/parametres/",
                "/parametres/index.html", "/index.html", "/IMAGE_DE_FOND.jpg"}
PUBLIC_PREFIXES = ("/src/", "/assets/")


def is_public(raw_path: str) -> bool:
    """Le chemin est décodé avant d'être contrôlé, sinon %2e%2e contourne le test."""
    path = unquote(urlparse(raw_path).path)
    if path in PUBLIC_FILES:
        return True
    return (path.startswith(PUBLIC_PREFIXES) and not path.endswith("/")
            and ".." not in path and "\\" not in path)

TRANSITOUS_URL = "https://api.transitous.org/api/v1"
OSRM_URL = "https://router.project-osrm.org/route/v1/driving"
USER_AGENT = "EasyTrip/1.0 (projet etudiant)"


def env_value(name: str) -> str:
    """Lit une variable d'environnement ou le fichier .env, sans dépendance."""
    value = os.environ.get(name, "").strip()
    if value:
        return value
    dotenv = ROOT / ".env"
    if dotenv.exists():
        for line in dotenv.read_text(encoding="utf-8").splitlines():
            key, separator, candidate = line.partition("=")
            if separator and key.strip() == name:
                return candidate.strip().strip("\"'")
    return ""


BLABLACAR_API_KEY = env_value("BLABLACAR_API_KEY")
if BLABLACAR_API_KEY.startswith("collez_"):
    BLABLACAR_API_KEY = ""

# Panneau /staff/ : sans mot de passe défini, il reste fermé.
STAFF_PASSWORD = env_value("STAFF_PASSWORD")
STAFF_MIN_LENGTH = 10
STAFF_MAX_FAILURES = 10  # essais ratés par minute, tous visiteurs confondus
STAFF_PAGE = 50
_staff_failures: list[float] = []
_staff_lock = threading.Lock()


def staff_refusal(password: object) -> tuple[int, str] | None:
    """None si le mot de passe est bon, sinon (statut HTTP, message)."""
    if len(STAFF_PASSWORD) < STAFF_MIN_LENGTH:
        return HTTPStatus.SERVICE_UNAVAILABLE, (
            f"Panneau fermé : définissez STAFF_PASSWORD ({STAFF_MIN_LENGTH} caractères minimum) dans les réglages du serveur.")
    with _staff_lock:
        recent = time.monotonic() - 60
        _staff_failures[:] = [moment for moment in _staff_failures if moment > recent]
        if len(_staff_failures) >= STAFF_MAX_FAILURES:
            return HTTPStatus.TOO_MANY_REQUESTS, "Trop d'essais ratés. Attendez une minute."
        if not hmac.compare_digest(str(password or "").encode(), STAFF_PASSWORD.encode()):
            _staff_failures.append(time.monotonic())
            return HTTPStatus.UNAUTHORIZED, "Mot de passe incorrect."
    return None


def staff_answer(payload: dict) -> dict:
    """Applique le réglage demandé, puis renvoie l'état et une page de relevés."""
    if isinstance(payload.get("active"), bool):
        collector.set_active(payload["active"])
    offset = payload.get("offset")
    offset = offset if isinstance(offset, int) and 0 <= offset <= store.MAX_ROWS * 2 else 0
    total, rows = store.page(offset, STAFF_PAGE)
    return {**collector.status(), "total": total, "limit": store.MAX_ROWS, "rows": rows}


# Valeurs envoyées par le formulaire web -> type de recherche.
MODE_ALIASES = {"covoiturage": "car", "voiture": "car", "avion": "plane", "car": "car",
                "plane": "plane", "train": "train", "bus": "bus"}

RAIL_MODES = {"HIGHSPEED_RAIL", "LONG_DISTANCE", "NIGHT_RAIL", "REGIONAL_FAST_RAIL",
              "REGIONAL_RAIL", "RAIL", "SUBURBAN"}
MODE_LABELS = {
    "HIGHSPEED_RAIL": "Train grande vitesse", "LONG_DISTANCE": "Train grandes lignes",
    "NIGHT_RAIL": "Train de nuit", "REGIONAL_FAST_RAIL": "Train régional express",
    "REGIONAL_RAIL": "TER", "RAIL": "Train", "SUBURBAN": "RER / Transilien",
    "COACH": "Car longue distance", "BUS": "Bus", "SUBWAY": "Métro", "METRO": "Métro",
    "TRAM": "Tramway", "FERRY": "Ferry", "AIRPLANE": "Avion", "FUNICULAR": "Funiculaire",
    "CABLE_CAR": "Téléphérique",
}

# Vendeur officiel selon le transporteur (le prix réel s'y trouve).
SELLERS = [
    (r"flixbus", "FlixBus", "https://www.flixbus.fr/"),
    (r"blablacar", "BlaBlaCar Bus", "https://www.blablacar.fr/bus"),
    (r"trenitalia", "Trenitalia France", "https://www.trenitalia.com/fr.html"),
    (r"renfe", "Renfe", "https://www.renfe.com/fr/fr"),
    (r"eurostar|thalys", "Eurostar", "https://www.eurostar.com/fr-fr"),
    (r"ouigo", "OUIGO", "https://www.ouigo.com/"),
    (r"deutsche bahn|db fernverkehr", "Deutsche Bahn", "https://int.bahn.de/fr"),
    (r"sncb", "SNCB", "https://www.belgiantrain.be/fr"),
    (r"cff|sbb", "CFF", "https://www.sbb.ch/fr"),
]
DEFAULT_SELLER = ("SNCF Connect", "https://www.sncf-connect.com/")


class LiveSearchError(RuntimeError):
    """Erreur contrôlée d'un fournisseur de données transport."""


def fetch_json(url: str, timeout: int = 20) -> object:
    request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except HTTPError as error:
        raise LiveSearchError(f"Le service de données a répondu {error.code}.") from error
    except (URLError, TimeoutError, OSError) as error:
        raise LiveSearchError("Le service de données est temporairement injoignable.") from error


def normalized(value: object) -> str:
    text = unicodedata.normalize("NFKD", str(value or "").strip().lower())
    return re.sub(r"\s+", "-", "".join(char for char in text if not unicodedata.combining(char)))


# --------------------------------------------------------------------------
# Géocodage (Transitous)
# --------------------------------------------------------------------------

_GEOCODE_CACHE: dict[str, dict] = {}
_PLACES_CACHE: dict[str, list] = {}
CACHE_LIMIT = 2000


def remember(cache: dict, key: str, value: object) -> None:
    if len(cache) >= CACHE_LIMIT:
        cache.clear()
    cache[key] = value


def geocode_results(text: str) -> list[dict]:
    results = fetch_json(f"{TRANSITOUS_URL}/geocode?{urlencode({'text': text, 'language': 'fr'})}")
    return results if isinstance(results, list) else []


def to_place(result: dict) -> dict:
    return {"name": result.get("name") or "", "label": places.label(result), "lat": float(result["lat"]),
            "lon": float(result["lon"]), "city": result.get("type") == "PLACE"}


def geocode(query: str) -> dict:
    """Transforme une ville/adresse saisie en coordonnées réelles.

    « Saint-Denis (93) » choisit la ville du bon département.
    """
    key = normalized(query)
    if key in _GEOCODE_CACHE:
        return _GEOCODE_CACHE[key]
    text, hint = places.split_query(query)
    results = geocode_results(text)
    if hint:
        results = [item for item in results if places.matches(item, hint)]
    if not results:
        raise ValueError(f"Lieu introuvable : {query}.")
    # Une ville (PLACE) est plus pertinente qu'un arrêt homonyme à l'étranger.
    place = to_place(next((item for item in results if item.get("type") == "PLACE"), results[0]))
    remember(_GEOCODE_CACHE, key, place)
    return place


def suggest(text: str) -> list[str]:
    """Villes proposées pendant la saisie, avec leur département."""
    text = places.split_query(text)[0][:80]
    key = normalized(text)
    if len(key) < 2:
        return []
    if key not in _PLACES_CACHE:
        found = {}
        for item in geocode_results(text):
            if item.get("type") == "PLACE":
                place = to_place(item)
                found.setdefault(place["label"], place)
        for label, place in found.items():  # la ville choisie est retrouvée sans nouvelle requête
            remember(_GEOCODE_CACHE, normalized(label), place)
        remember(_PLACES_CACHE, key, list(found)[:6])
    return _PLACES_CACHE[key]


def crow_distance_km(first: dict, second: dict) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (first["lat"], first["lon"], second["lat"], second["lon"]))
    a = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(a))


# --------------------------------------------------------------------------
# Mise en forme
# --------------------------------------------------------------------------

def to_local(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(PARIS)


def hhmm(moment: datetime, reference: date_type | None = None) -> str:
    text = moment.strftime("%H:%M")
    if reference and moment.date() > reference:
        text += f" (+{(moment.date() - reference).days} j)"
    return text


def readable_duration(minutes: float) -> str:
    minutes = max(1, round(minutes))
    return f"{minutes // 60} h {minutes % 60:02d}" if minutes >= 60 else f"{minutes} min"


def seller_for(agency: str) -> tuple[str, str]:
    for pattern, name, url in SELLERS:
        if re.search(pattern, agency or "", re.IGNORECASE):
            return name, url
    return DEFAULT_SELLER


# --------------------------------------------------------------------------
# Trains et cars : horaires réels via Transitous
# --------------------------------------------------------------------------

def transit_search(origin: dict, destination: dict, departure: datetime, kind: str,
                   passengers: int = 1) -> list[dict]:
    """kind = 'train' (trains uniquement) ou 'bus' (cars longue distance)."""
    params = {
        "fromPlace": f"{origin['lat']},{origin['lon']}",
        "toPlace": f"{destination['lat']},{destination['lon']}",
        "time": departure.isoformat(),
        "numItineraries": 8,
        "maxTransfers": 4,
        # Les modes urbains permettent de rejoindre la gare / la gare routière.
        "transitModes": ("HIGHSPEED_RAIL,LONG_DISTANCE,NIGHT_RAIL,REGIONAL_FAST_RAIL,REGIONAL_RAIL,"
                         "RAIL,SUBURBAN,SUBWAY,TRAM,BUS,FERRY") if kind == "train"
                        else "COACH,BUS,TRAM,SUBWAY,SUBURBAN",
    }
    data = fetch_json(f"{TRANSITOUS_URL}/plan?{urlencode(params)}", timeout=30)
    itineraries = data.get("itineraries", []) if isinstance(data, dict) else []

    # Les RER/Transilien sont des correspondances locales, pas le billet principal.
    wanted = RAIL_MODES - {"SUBURBAN"} if kind == "train" else {"COACH"}
    candidates, seen = [], set()
    for itinerary in itineraries:
        legs = [leg for leg in itinerary.get("legs", []) if leg.get("mode") not in {"WALK", "BIKE", "CAR"}]
        main_legs = [leg for leg in legs if leg.get("mode") in wanted and not is_local_rail(leg)]
        if not main_legs:
            continue
        # La même liaison principale ne doit apparaître qu'une fois.
        signature = tuple((leg.get("tripId") or leg.get("startTime")) for leg in main_legs)
        if signature not in seen:
            seen.add(signature)
            candidates.append((itinerary, legs, main_legs))
    if not candidates:
        return []
    # On écarte les trajets beaucoup plus longs que le meilleur, puis on trie par départ.
    fastest = min(item[0].get("duration", 0) for item in candidates)
    candidates = [item for item in candidates if item[0].get("duration", 0) <= fastest * 1.6]
    candidates.sort(key=lambda item: item[0]["startTime"])
    return [build_transit_route(*item, kind, origin, destination, passengers) for item in candidates[:3]]


def is_local_rail(leg: dict) -> bool:
    """RER / Transilien : ticket urbain, pas un billet grandes lignes."""
    agency = leg.get("agencyName") or ""
    return bool(re.fullmatch(r"RER|Transilien.*", agency.strip(), re.IGNORECASE)
                or "iledefrance-mobilites" in (leg.get("agencyUrl") or ""))


def leg_offer(leg: dict, passengers: int) -> dict:
    """Prix réel d'un trajet principal, pour tout le groupe."""
    agency = leg.get("agencyName") or "Transporteur"
    seller_name, seller_url = seller_for(f"{agency} {leg.get('displayName') or ''}")
    offer = {"seller": seller_name, "url": seller_url, "low": None, "high": None, "exact": False}
    if leg.get("mode") == "COACH" and re.search("flixbus", agency, re.IGNORECASE):
        flix = prices.flixbus_offer(leg, to_local(leg["startTime"]), passengers)
        if flix and flix.get("sold_out"):
            offer.update(url=flix["url"], text="Complet",
                         note=("FlixBus indique ce car complet. Choisissez un autre horaire." if passengers == 1 else
                               f"FlixBus n'a plus {passengers} places dans ce car. Choisissez un autre horaire."))
            return offer
        if flix:
            seats = f" Il reste {flix['seats']} places." if flix.get("seats") is not None else ""
            offer.update(url=flix["url"], low=flix["price"], high=flix["price"], exact=True,
                         text=prices.euros(flix["price"]),
                         note=f"Prix réel FlixBus en direct, frais de service inclus.{seats}")
            return offer
    fare = prices.sncf_fare(leg) if leg.get("mode") in RAIL_MODES else None
    if fare:
        low, high, exact_station = fare
        low, high = low * passengers, high * passengers
        offer.update(low=low, high=high, text=prices.euro_range(low, high),
                     note=("Grille tarifaire officielle SNCF (open data), 2de classe, tarif normal. "
                           "Le prix exact dépend du remplissage du train."
                           + ("" if exact_station else " Fourchette pour les gares de cette ville.")))
        return offer
    offer.update(text="Voir le prix",
                 note=f"Ce tarif n'est pas publié en données ouvertes : prix exact sur {seller_name}.")
    return offer


def build_transit_route(itinerary: dict, legs: list, main_legs: list, kind: str,
                        origin: dict, destination: dict, passengers: int = 1) -> dict:
    start, end = to_local(itinerary["startTime"]), to_local(itinerary["endTime"])
    segments, tickets = [], []
    for leg in legs:
        agency = leg.get("agencyName") or "Transporteur"
        number = leg.get("displayName") or leg.get("routeShortName") or ""
        mode = MODE_LABELS.get(leg.get("mode"), leg.get("mode", "Transport").title())
        if leg.get("mode") in RAIL_MODES and is_local_rail(leg):
            mode = "RER"
        if number.upper().startswith(mode.upper()):
            mode = ""
        leg_from = leg.get("from", {}).get("name") or origin["name"]
        leg_to = leg.get("to", {}).get("name") or destination["name"]
        departure_text = hhmm(to_local(leg["startTime"]), start.date())
        if leg in main_legs:
            offer = leg_offer(leg, passengers)
            realtime = " Retards en temps réel pris en compte." if leg.get("realTime") else ""
            cost, note = offer["text"], f"Horaire officiel {agency}.{realtime} {offer['note']}"
            label = f"{mode} {number}".strip() + f" · {leg_from} → {leg_to} · {departure_text}"
            # Un même vendeur (ex. SNCF Connect pour TGV + TER) vend tout le trajet en un seul panier.
            if tickets and tickets[-1]["seller"] == offer["seller"] and offer["seller"] != "FlixBus":
                tickets[-1]["labels"].append(label)
                tickets[-1]["offers"].append(offer)
            else:
                tickets.append({"seller": offer["seller"], "url": offer["url"], "labels": [label], "offers": [offer]})
        else:
            cost = "Ticket local"
            note = f"Correspondance locale ({agency}) : ticket à acheter sur place ou via l'appli du réseau."
        segments.append({
            "time": departure_text, "end": hhmm(to_local(leg["endTime"]), start.date()),
            "mode": f"{mode} {number}".strip(), "company": agency,
            "from": leg_from, "to": leg_to, "cost": cost, "note": note,
        })

    offers = [offer for ticket in tickets for offer in ticket["offers"]]
    total = (None, None, False)  # prix complet connu, en nombres : tri et relevés
    priced = [offer for offer in offers if offer["low"] is not None]
    if offers and len(priced) == len(offers):
        low, high = sum(o["low"] for o in priced), sum(o["high"] for o in priced)
        total = (low, high, all(o["exact"] for o in priced))
        price = prices.euros(low) if total[2] else prices.euro_range(low, high)
    elif priced:
        price = f"dès {sum(o['low'] for o in priced):.0f} €"
    elif any(o.get("text") == "Complet" for o in offers):
        price = "Complet"
    else:
        price = "Voir le prix"
    for ticket in tickets:
        ticket_offers = ticket.pop("offers")
        if all(o["low"] is not None for o in ticket_offers):
            low, high = sum(o["low"] for o in ticket_offers), sum(o["high"] for o in ticket_offers)
            ticket["price"] = prices.euros(low) if all(o["exact"] for o in ticket_offers) else prices.euro_range(low, high)
        else:
            known = [o for o in ticket_offers if o["low"] is not None]
            ticket["price"] = f"dès {sum(o['low'] for o in known):.0f} €" if known else ticket_offers[0]["text"]

    side_minutes = sum(leg.get("duration", 0) for leg in legs if leg not in main_legs) / 60
    direct = len(main_legs) == 1 and side_minutes <= 60
    return {
        "type": ("Train" if kind == "train" else "Bus") + (" direct" if direct else ""),
        "start": hhmm(start), "end": hhmm(end, start.date()),
        "duration": readable_duration(itinerary.get("duration", 0) / 60),
        "transfers": itinerary.get("transfers", 0), "price": price,
        "booking_name": tickets[0]["seller"], "booking_url": tickets[0]["url"],
        "tickets": tickets, "segments": segments, "source": "transitous",
        "changes": len(main_legs) - 1, "mode": kind, "minutes": round(itinerary.get("duration", 0) / 60),
        "low": total[0], "high": total[1], "exact": total[2],
        "company": " + ".join(dict.fromkeys(leg.get("agencyName") or "Transporteur" for leg in main_legs)),
    }


# --------------------------------------------------------------------------
# Covoiturage : BlaBlaCar (prix réels avec clé) + trajet routier réel via OSRM
# --------------------------------------------------------------------------

def blablacar_routes(origin: dict, destination: dict, departure: datetime, passengers: int) -> list[dict]:
    try:
        trips = prices.blablacar_trips(BLABLACAR_API_KEY, origin, destination, departure)
    except (HTTPError, URLError, TimeoutError, OSError, ValueError) as error:
        raise LiveSearchError(f"BlaBlaCar a refusé la recherche ({error}).") from error
    routes = []
    for trip in trips[:3]:
        points = trip.get("waypoints") or []
        if len(points) < 2:
            continue
        leave = datetime.fromisoformat(points[0]["date_time"])
        arrive = datetime.fromisoformat(points[-1]["date_time"])
        if leave.tzinfo is None:
            leave, arrive = leave.replace(tzinfo=PARIS), arrive.replace(tzinfo=PARIS)
        amount = float(trip.get("price", {}).get("amount", 0)) * passengers  # prix par place

        def place(point: dict) -> str:
            return point.get("place", {}).get("address") or point.get("place", {}).get("city") or ""

        vehicle = " ".join(filter(None, [trip.get("vehicle", {}).get("make"), trip.get("vehicle", {}).get("model")]))
        link = trip.get("link") or "https://www.blablacar.fr/"
        routes.append({
            "type": "Covoiturage", "start": hhmm(leave), "end": hhmm(arrive, leave.date()),
            "duration": readable_duration((arrive - leave).total_seconds() / 60), "transfers": 0,
            "price": prices.euros(amount), "booking_name": "BlaBlaCar", "booking_url": link,
            "tickets": [{"seller": "BlaBlaCar", "url": link, "price": prices.euros(amount),
                         "labels": [f"Covoiturage · {place(points[0])} → {place(points[-1])} · {hhmm(leave)}"]}],
            "segments": [{
                "time": hhmm(leave), "end": hhmm(arrive, leave.date()), "mode": "Covoiturage",
                "company": "BlaBlaCar", "from": place(points[0]), "to": place(points[-1]),
                "cost": prices.euros(amount),
                "note": f"Trajet réel publié sur BlaBlaCar{(' · ' + vehicle) if vehicle else ''}. Prix fixé par le conducteur."
                        + (" Vérifiez le nombre de places libres." if passengers > 1 else ""),
            }],
            "source": "blablacar", "mode": "car", "low": amount, "high": amount, "exact": True,
            "minutes": round((arrive - leave).total_seconds() / 60),
        })
    return routes


def car_search(origin: dict, destination: dict, departure: datetime, travel_date: str, passengers: int) -> list[dict]:
    if BLABLACAR_API_KEY:
        routes = blablacar_routes(origin, destination, departure, passengers)
        if routes:
            return routes
    url = f"{OSRM_URL}/{origin['lon']},{origin['lat']};{destination['lon']},{destination['lat']}?overview=false"
    data = fetch_json(url)
    if not isinstance(data, dict) or data.get("code") != "Ok" or not data.get("routes"):
        raise LiveSearchError("Aucun itinéraire routier trouvé.")
    road = data["routes"][0]
    km, minutes = road["distance"] / 1000, road["duration"] / 60
    arrival = departure + timedelta(minutes=minutes)
    # Sans clé BlaBlaCar : fourchette du prix conseillé BlaBlaCar (≈ 0,05-0,08 €/km).
    low, high = round(km * 0.05) * passengers, round(km * 0.08) * passengers
    booking_url = "https://www.blablacar.fr/search?" + urlencode({
        "fn": origin["name"], "tn": destination["name"], "db": travel_date, "seats": passengers,
    })
    return [{
        "type": "Covoiturage", "start": hhmm(departure), "end": hhmm(arrival, departure.date()),
        "duration": readable_duration(minutes), "transfers": 0,
        "price": f"≈ {low}-{high} €", "booking_name": "BlaBlaCar", "booking_url": booking_url,
        "tickets": [{"seller": "BlaBlaCar", "url": booking_url, "price": f"≈ {low}-{high} €",
                     "labels": [f"Covoiturage · {origin['name']} → {destination['name']}"]}],
        "segments": [{
            "time": hhmm(departure), "end": hhmm(arrival, departure.date()), "mode": "Voiture",
            "company": "BlaBlaCar", "from": origin["name"], "to": destination["name"],
            "cost": f"≈ {low}-{high} €",
            "note": (f"Trajet routier réel : {round(km)} km, {readable_duration(minutes)} sans pause (OSRM). "
                     "Prix estimé : ajoutez BLABLACAR_API_KEY dans .env pour les vrais trajets et prix."
                     + (" À plusieurs, vérifiez le nombre de places libres." if passengers > 1 else "")),
        }],
        "source": "osrm", "mode": "car", "low": low, "high": high, "minutes": round(minutes),
    }]


# --------------------------------------------------------------------------
# Avion : aucune API ouverte et gratuite ne publie les vols -> lien Google Flights
# --------------------------------------------------------------------------

def plane_search(origin: dict, destination: dict, departure: datetime, travel_date: str, passengers: int) -> list[dict]:
    km = crow_distance_km(origin, destination)
    if km < 250:
        return []
    minutes = km / 750 * 60 + 30
    url = "https://www.google.com/travel/flights?q=" + quote_plus(
        f"Vols de {origin['name']} à {destination['name']} le {travel_date}" + (f" pour {passengers} adultes" if passengers > 1 else ""))
    return [{
        "type": "Avion", "start": "—", "end": "—",
        "duration": f"≈ {readable_duration(minutes)} de vol", "transfers": 0,
        "price": "Voir le prix", "booking_name": "Google Flights", "booking_url": url,
        "tickets": [{"seller": "Google Flights", "url": url, "price": "Voir le prix",
                     "labels": [f"Vol · {origin['name']} → {destination['name']}"]}],
        "segments": [{
            "time": "—", "end": "—", "mode": "Vol", "company": "Compagnies aériennes",
            "from": origin["name"], "to": destination["name"], "cost": "Voir le prix",
            "note": (f"{round(km)} km à vol d'oiseau. Les horaires de vols ne sont pas disponibles en "
                     "données ouvertes : consultez les vols réels sur Google Flights."),
        }],
        "source": "estimate", "mode": "plane", "low": None, "minutes": round(minutes),
    }]


# --------------------------------------------------------------------------
# Orchestration
# --------------------------------------------------------------------------

MAX_PASSENGERS = 9


def read_passengers(value: object) -> int:
    try:
        count = int(str(value))
    except ValueError:
        count = 0
    if not 1 <= count <= MAX_PASSENGERS:
        raise ValueError(f"Le nombre de voyageurs doit être compris entre 1 et {MAX_PASSENGERS}.")
    return count


def per_person(route: dict, passengers: int) -> str | None:
    """« 23,96 € », « 29–88 € » ou « ≈ 20–33 € » quand le prix du groupe est connu."""
    if passengers == 1 or route.get("low") is None:
        return None
    text = prices.euro_range(route["low"] / passengers, route["high"] / passengers)
    return f"≈ {text}" if route["source"] == "osrm" else text


def search_routes(payload: dict, train_only: bool = False) -> dict:
    origin_text, destination_text = str(payload.get("from", "")).strip(), str(payload.get("to", "")).strip()
    if not origin_text or not destination_text:
        raise ValueError("Les champs 'from' et 'to' sont obligatoires.")
    if normalized(origin_text) == normalized(destination_text):
        raise ValueError("Le départ et l'arrivée doivent être différents.")
    travel_date = str(payload.get("date") or date_type.today())
    try:
        day = date_type.fromisoformat(travel_date)
    except ValueError as error:
        raise ValueError("La date doit être au format AAAA-MM-JJ.") from error
    try:
        hours, minutes = (int(part) for part in str(payload.get("time") or "08:00").split(":")[:2])
    except ValueError:
        hours, minutes = 8, 0
    departure = datetime(day.year, day.month, day.day, hours, minutes, tzinfo=PARIS)

    passengers = read_passengers(payload.get("passengers", 1))
    selected = {MODE_ALIASES.get(str(mode).lower()) for mode in payload.get("transportModes", [])} - {None}
    if train_only:
        selected = {"train"}
    if not selected:
        raise ValueError("Sélectionnez au moins un moyen de transport.")

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            origin, destination = pool.map(geocode, (origin_text, destination_text))
    except LiveSearchError as error:
        raise LiveSearchError(f"Impossible de localiser les villes : {error}") from error

    searches = {
        "train": ("Train", lambda: transit_search(origin, destination, departure, "train", passengers)),
        "bus": ("Bus", lambda: transit_search(origin, destination, departure, "bus", passengers)),
        "car": ("Covoiturage", lambda: car_search(origin, destination, departure, travel_date, passengers)),
        "plane": ("Avion", lambda: plane_search(origin, destination, departure, travel_date, passengers)),
    }
    order = [mode for mode in ("train", "bus", "car", "plane") if mode in selected]
    routes, warnings = [], []
    with ThreadPoolExecutor(max_workers=len(order)) as pool:
        futures = {mode: pool.submit(searches[mode][1]) for mode in order}
        for mode in order:
            label = searches[mode][0]
            try:
                found = futures[mode].result()
            except LiveSearchError as error:
                warnings.append(f"{label} : {error}")
                continue
            if not found and mode in {"train", "bus"}:
                warnings.append(f"{label} : aucun départ trouvé autour de cette heure.")
            routes.extend(found)

    lowest = None
    if origin["city"] and destination["city"]:  # jamais une adresse personnelle
        if passengers == 1:  # la base ne contient que des prix pour une personne
            store.save(collector.to_rows(routes, origin["label"], destination["label"], travel_date))
        lowest = store.lowest(origin["label"], destination["label"])
    for route in routes:
        route["per_person"] = per_person(route, passengers)
    return {"routes": routes, "warnings": warnings, "lowest": lowest, "date": travel_date, "passengers": passengers,
            "from": origin["label"], "to": destination["label"]}


def paris_today() -> str:
    return datetime.now(PARIS).date().isoformat()


class EasyTripHandler(SimpleHTTPRequestHandler):
    """Fichiers statiques du projet + API JSON."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def end_headers(self) -> None:
        # Toujours servir la dernière version des fichiers du site.
        self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self) -> None:
        self.send_response(HTTPStatus.NO_CONTENT)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.end_headers()

    def do_GET(self) -> None:
        if urlparse(self.path).path == "/api/health":
            self.send_json(HTTPStatus.OK, {"status": "ok", "source": "live"})
            return
        if urlparse(self.path).path == "/api/departures":
            self.send_json(HTTPStatus.OK, collector.board())
            return
        if urlparse(self.path).path == "/api/places":
            text = parse_qs(urlparse(self.path).query).get("q", [""])[0]
            try:
                self.send_json(HTTPStatus.OK, {"places": suggest(text)})
            except LiveSearchError as error:
                self.send_json(HTTPStatus.BAD_GATEWAY, {"error": str(error)})
            return
        if urlparse(self.path).path.startswith("/api/v1/"):
            self.answer_api()
            return
        if not is_public(self.path):
            self.send_json(HTTPStatus.NOT_FOUND, {"error": "Introuvable."})
            return
        super().do_GET()

    def do_HEAD(self) -> None:
        if is_public(self.path):
            super().do_HEAD()
        else:
            self.send_response(HTTPStatus.NOT_FOUND)
            self.end_headers()

    def answer_api(self) -> None:
        """API publique : la clé est vérifiée et l'appel compté avant tout travail."""
        url = urlparse(self.path)
        query = {name: values[0].strip() for name, values in parse_qs(url.query).items()}
        try:
            usage = api.authorize(api.read_key(self.headers), paris_today())
            found = api.answer(url.path.removeprefix("/api/v1/").strip("/"), query, search_routes, suggest)
            self.send_json(HTTPStatus.OK, {**found, "usage": usage})
        except api.ApiError as error:
            self.send_json(error.status, {"error": str(error)})
        except ValueError as error:
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
        except LiveSearchError as error:
            self.send_json(HTTPStatus.BAD_GATEWAY, {"error": str(error)})
        except Exception as error:
            print(f"API : échec ({type(error).__name__}).", flush=True)
            self.send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "Service momentanément indisponible. Réessayez."})

    def answer_keys(self, payload: dict) -> None:
        try:
            self.send_json(HTTPStatus.OK, api.manage(payload.get("action"), api.read_key(self.headers), paris_today()))
        except api.ApiError as error:
            self.send_json(error.status, {"error": str(error)})
        except Exception as error:
            print(f"Clés API : base injoignable ({type(error).__name__}).", flush=True)
            self.send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "La base de données ne répond pas. Réessayez."})

    def answer_staff(self, payload: dict) -> None:
        refusal = staff_refusal(payload.get("password"))
        if refusal:
            self.send_json(refusal[0], {"error": refusal[1]})
            return
        try:
            answer = staff_answer(payload)
        except Exception as error:
            print(f"Panneau staff : base injoignable ({type(error).__name__}).", flush=True)
            self.send_json(HTTPStatus.BAD_GATEWAY, {"error": "La base de données ne répond pas. Rien n'a été confirmé."})
            return
        self.send_json(HTTPStatus.OK, answer)

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        if path not in {"/api/itineraries", "/api/train-itineraries", "/api/staff", "/api/keys"}:
            self.send_json(HTTPStatus.NOT_FOUND, {"error": "Route introuvable."})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length > 16_384:
                raise ValueError("La requête est trop volumineuse.")
            payload = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(payload, dict):
                raise ValueError("Le corps de la requête doit être un objet JSON.")
            if path == "/api/staff":
                self.answer_staff(payload)
                return
            if path == "/api/keys":
                self.answer_keys(payload)
                return
            found = search_routes(payload, path.endswith("train-itineraries"))
            self.send_json(HTTPStatus.OK, {**found, "source": "live"})
        except (json.JSONDecodeError, ValueError) as error:
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
        except LiveSearchError as error:
            self.send_json(HTTPStatus.BAD_GATEWAY, {"error": str(error)})


if __name__ == "__main__":
    server = ThreadingHTTPServer((HOST, PORT), EasyTripHandler)
    print(f"EasyTrip disponible sur http://{HOST}:{PORT}")
    prices.preload_sncf_fares()
    print("Recherche en direct : Transitous (horaires), FlixBus (prix), grilles SNCF (prix), OSRM (route).")
    print("Covoiturage BlaBlaCar : " + ("prix réels activés." if BLABLACAR_API_KEY else "ajoutez BLABLACAR_API_KEY dans .env pour les prix réels."))
    collecting = collector.start(geocode, transit_search, PARIS)
    print("Collecte automatique : " + ("activée, base " + ("PostgreSQL." if store.DATABASE_URL else "SQLite locale.")
                                       if collecting else "désactivée (COLLECTE=0)."), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nArrêt du serveur.")
    finally:
        server.server_close()
