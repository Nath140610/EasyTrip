"""Prix réels pour EasyTrip.

- FlixBus : prix et places restantes en direct, via l'API de recherche publique
  utilisée par le site FlixBus (aucune clé).
- SNCF (TGV INOUI, OUIGO, Intercités) : grilles tarifaires officielles publiées
  par SNCF Voyageurs en open data (ressources.data.sncf.com). Le prix exact d'un
  train dépend du remplissage : on affiche la fourchette officielle min-max.
- BlaBlaCar (covoiturage) : API officielle, active si BLABLACAR_API_KEY est
  renseignée dans .env (clé gratuite sur https://dev.blablacar.com).
"""

from __future__ import annotations

import json
import re
import threading
import time
import unicodedata
from datetime import datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

USER_AGENT = "EasyTrip/1.0 (projet etudiant)"
DATA_DIR = Path(__file__).resolve().parent / "data"
SNCF_CACHE = DATA_DIR / "tarifs_sncf.json"
SNCF_MAX_AGE = 7 * 24 * 3600  # les grilles changent rarement : une semaine
SNCF_DATASETS = "https://ressources.data.sncf.com/api/explore/v2.1/catalog/datasets/{}/exports/json"


def _get_json(url: str, timeout: int = 15) -> object:
    request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def euros(value: float) -> str:
    return f"{value:.2f} €".replace(".", ",").replace(",00 €", " €")


def euro_range(low: float, high: float) -> str:
    return euros(low) if abs(high - low) < 0.01 else f"{low:.0f}–{high:.0f} €"


# --------------------------------------------------------------------------
# SNCF : grilles tarifaires officielles (open data)
# --------------------------------------------------------------------------

_STOPWORDS = {"ET", "DE", "LA", "LE", "LES", "DES", "DU", "D", "L", "HALL", "GARE", "SNCF", "VOYAGEURS"}
_sncf_lock = threading.Lock()
_sncf_fares: list[tuple[str, tuple, tuple, float, float]] | None = None


def station_tokens(name: str) -> tuple[str, ...]:
    text = unicodedata.normalize("NFKD", str(name or "").upper())
    text = "".join(char for char in text if not unicodedata.combining(char))
    words = re.sub(r"[^A-Z0-9]+", " ", text).split()
    words = ["ST" if word == "SAINT" else "STE" if word == "SAINTE" else word for word in words]
    return tuple(word for word in words if word not in _STOPWORDS)


def _download_sncf_fares() -> list[dict]:
    rows = []
    for record in _get_json(SNCF_DATASETS.format("tarifs-tgv-inoui-ouigo"), timeout=90):
        if record.get("classe") == "2" and record.get("profil_tarifaire") == "Tarif Normal":
            rows.append({"carrier": record["transporteur"], "from": record["gare_origine"],
                         "to": record["gare_destination"], "min": record["prix_minimum"],
                         "max": record["prix_maximum"]})
    for record in _get_json(SNCF_DATASETS.format("tarifs-intercites"), timeout=90):
        if (record.get("classe") == "2" and record.get("profil_tarifaire") == "Tarif Normal"
                and record.get("type_place") == "assise"):
            rows.append({"carrier": "INTERCITES", "from": record["origine"], "to": record["destination"],
                         "min": record["prix_min"], "max": record["prix_max"]})
    return rows


def load_sncf_fares() -> list:
    """Charge les grilles (cache disque d'une semaine, téléchargées sinon)."""
    global _sncf_fares
    with _sncf_lock:
        if _sncf_fares is not None:
            return _sncf_fares
        rows = None
        fresh = SNCF_CACHE.exists() and time.time() - SNCF_CACHE.stat().st_mtime < SNCF_MAX_AGE
        if not fresh:
            try:
                rows = _download_sncf_fares()
                DATA_DIR.mkdir(exist_ok=True)
                SNCF_CACHE.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
            except (HTTPError, URLError, TimeoutError, OSError, ValueError, KeyError):
                rows = None  # on retombe sur l'ancien cache s'il existe
        if rows is None and SNCF_CACHE.exists():
            rows = json.loads(SNCF_CACHE.read_text(encoding="utf-8"))
        _sncf_fares = [(row["carrier"], station_tokens(row["from"]), station_tokens(row["to"]),
                        float(row["min"]), float(row["max"])) for row in (rows or [])]
        return _sncf_fares


def preload_sncf_fares() -> None:
    threading.Thread(target=load_sncf_fares, daemon=True).start()


def _station_score(dataset: tuple, leg: tuple) -> int:
    """0 = pas la même gare ; plus le score est haut, plus la correspondance est sûre."""
    if not dataset or not leg or dataset[0] != leg[0]:
        return 0
    first, second = set(dataset), set(leg)
    if first == second:
        return 3
    if first <= second or second <= first:
        return 2
    return 1  # même ville, autre gare : fourchette indicative de la ville


def sncf_carrier(leg: dict) -> str | None:
    label = f"{leg.get('displayName') or ''} {leg.get('routeShortName') or ''}".upper()
    if "OUIGO" in label:
        return "OUIGO" if leg.get("mode") == "HIGHSPEED_RAIL" else "OUIGO TRAIN CLASSIQUE"
    if "INOUI" in label or "TGV" in label:
        return "TGV INOUI"
    if label.startswith("IC ") or "INTERCIT" in label:
        return "INTERCITES"
    return None


def sncf_fare(leg: dict) -> tuple[float, float, bool] | None:
    """(prix min, prix max, gare exacte ?) pour un trajet SNCF, ou None."""
    carrier = sncf_carrier(leg)
    if not carrier:
        return None
    origin = station_tokens(leg.get("from", {}).get("name"))
    destination = station_tokens(leg.get("to", {}).get("name"))
    best, best_score = [], 0
    for fare_carrier, fare_from, fare_to, low, high in load_sncf_fares():
        if fare_carrier != carrier:
            continue
        for a, b in ((fare_from, fare_to), (fare_to, fare_from)):  # grilles symétriques
            score = min(_station_score(a, origin), _station_score(b, destination))
            if score > best_score:
                best, best_score = [(low, high)], score
            elif score and score == best_score:
                best.append((low, high))
    if not best:
        return None
    return min(low for low, _ in best), max(high for _, high in best), best_score >= 2


# --------------------------------------------------------------------------
# FlixBus : prix en direct
# --------------------------------------------------------------------------

FLIX_API = "https://global.api.flixbus.com"
_flix_cities: dict[str, str | None] = {}
_flix_searches: dict[tuple, tuple[float, list]] = {}
_flix_lock = threading.Lock()


def flix_city_id(name: str) -> str | None:
    city = re.split(r"\s*\(|\s+[-–]\s+", str(name or ""), maxsplit=1)[0].strip()
    if city in _flix_cities:
        return _flix_cities[city]
    results = _get_json(f"{FLIX_API}/search/autocomplete/cities?" + urlencode(
        {"q": city, "lang": "fr", "country": "fr", "flixbus_cities_only": "false"}))
    city_id = results[0]["id"] if isinstance(results, list) and results else None
    _flix_cities[city] = city_id
    return city_id


def _flix_rides(from_id: str, to_id: str, day: str, passengers: int) -> list[dict]:
    key = (from_id, to_id, day, passengers)
    with _flix_lock:
        cached = _flix_searches.get(key)
        if cached and time.time() - cached[0] < 300:  # prix en direct : cache de 5 min
            return cached[1]
    data = _get_json(f"{FLIX_API}/search/service/v4/search?" + urlencode({
        "from_city_id": from_id, "to_city_id": to_id,
        "departure_date": datetime.fromisoformat(day).strftime("%d.%m.%Y"),
        "products": json.dumps({"adult": passengers}), "currency": "EUR", "locale": "fr",
        "search_by": "cities", "include_after_midnight_rides": 1,
    }))
    rides = [ride for trip in data.get("trips", []) for ride in trip.get("results", {}).values()]
    with _flix_lock:
        _flix_searches[key] = (time.time(), rides)
    return rides


def flixbus_offer(leg: dict, departure: datetime, passengers: int = 1) -> dict | None:
    """Prix réel FlixBus du car qui part à cette heure, pour tout le groupe, avec lien d'achat."""
    try:
        from_id = flix_city_id(leg.get("from", {}).get("name"))
        to_id = flix_city_id(leg.get("to", {}).get("name"))
        if not from_id or not to_id:
            return None
        rides = _flix_rides(from_id, to_id, departure.date().isoformat(), passengers)
    except (HTTPError, URLError, TimeoutError, OSError, ValueError, KeyError):
        return None
    wanted = departure.strftime("%Y-%m-%dT%H:%M")
    for ride in rides:
        if str(ride.get("departure", {}).get("date", "")).startswith(wanted):
            price = ride.get("price", {})
            amount = price.get("total_with_platform_fee") or price.get("total")
            seats = ride.get("available", {}).get("seats")
            url = flixbus_url(from_id, to_id, departure, passengers)
            if ride.get("status") != "available" or amount is None or (seats is not None and seats < passengers):
                return {"sold_out": True, "url": url}
            return {"price": float(amount), "seats": seats, "url": url}
    return None


def flixbus_url(from_id: str, to_id: str, departure: datetime, passengers: int = 1) -> str:
    return "https://shop.flixbus.fr/search?" + urlencode({
        "departureCity": from_id, "arrivalCity": to_id,
        "rideDate": departure.strftime("%d.%m.%Y"), "adult": passengers,
    })


# --------------------------------------------------------------------------
# BlaBlaCar covoiturage (API officielle, clé gratuite)
# --------------------------------------------------------------------------

def blablacar_trips(api_key: str, origin: dict, destination: dict, departure: datetime) -> list[dict]:
    data = _get_json("https://public-api.blablacar.com/api/v3/trips?" + urlencode({
        "key": api_key, "from_coordinate": f"{origin['lat']},{origin['lon']}",
        "to_coordinate": f"{destination['lat']},{destination['lon']}",
        "start_date_local": departure.strftime("%Y-%m-%dT%H:%M:%S"),
        "locale": "fr-FR", "currency": "EUR", "count": 5,
    }))
    return data.get("trips", []) if isinstance(data, dict) else []
