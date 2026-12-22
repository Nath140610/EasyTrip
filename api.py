"""API publique d'EasyTrip : une clé par utilisateur, sans compte.

La clé se crée dans /parametres/ et s'envoie dans l'en-tête Authorization.
Seule son empreinte SHA-256 est enregistrée : une clé perdue ne se retrouve
pas, elle se remplace.

    GET /api/v1/search   recherche en direct
    GET /api/v1/prices   prix déjà relevés
    GET /api/v1/places   villes et départements
"""

from __future__ import annotations

import hashlib
import re
import secrets
import threading
import time
import unicodedata

import store

DAILY_LIMIT = 100           # appels par clé et par jour (heure de Paris)
MAX_KEYS = 1000
MAX_NEW_KEYS_PER_HOUR = 30  # tous visiteurs confondus
MODES = ("train", "bus", "covoiturage", "avion")
PAGE = 100

_created: list[float] = []
_lock = threading.Lock()


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def _digest(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def read_key(headers) -> str:
    """« Authorization: Bearer et_... ». Jamais dans l'adresse, qui finit dans les journaux."""
    scheme, _, key = (headers.get("Authorization") or "").strip().partition(" ")
    return key.strip() if scheme.lower() == "bearer" else ""


def _usage(used: int) -> dict:
    return {"used": used, "limit": DAILY_LIMIT}


def manage(action: object, key: str, today: str) -> dict:
    """Création, suivi et suppression d'une clé depuis la page Paramètres."""
    if action == "create":
        with _lock:
            recent = time.monotonic() - 3600
            _created[:] = [moment for moment in _created if moment > recent]
            if len(_created) >= MAX_NEW_KEYS_PER_HOUR:
                raise ApiError(429, "Trop de clés créées en ce moment. Réessayez dans une heure.")
            _created.append(time.monotonic())
        new_key = "et_" + secrets.token_urlsafe(24)
        if not store.add_key(_digest(new_key), MAX_KEYS):
            raise ApiError(503, "Le nombre maximum de clés est atteint. Réessayez plus tard.")
        return {"key": new_key, "usage": _usage(0), "permanent": bool(store.DATABASE_URL)}
    if action not in {"status", "revoke"}:
        raise ApiError(400, "Action inconnue.")
    used = store.key_usage(_digest(key), today) if key else None
    if used is None:
        raise ApiError(401, "Clé inconnue ou supprimée.")
    if action == "revoke":
        store.delete_key(_digest(key))
        return {"revoked": True}
    return {"usage": _usage(used), "permanent": bool(store.DATABASE_URL)}


def authorize(key: str, today: str) -> dict:
    """Compte l'appel. Lève ApiError si la clé est absente, inconnue ou épuisée."""
    if not key:
        raise ApiError(401, "Clé manquante. Envoyez l'en-tête « Authorization: Bearer VOTRE_CLE ».")
    digest = _digest(key)
    if store.count_call(digest, today, DAILY_LIMIT):
        return _usage(store.key_usage(digest, today) or 1)
    if store.key_usage(digest, today) is None:
        raise ApiError(401, "Clé inconnue ou supprimée.")
    raise ApiError(429, f"Limite de {DAILY_LIMIT} appels par jour atteinte. Elle repart à zéro à minuit, heure de Paris.")


def _folded(text: str) -> str:
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().casefold()
    return re.sub(r"[^a-z0-9]+", " ", plain).strip()


def _city_matches(label: str, wanted: str) -> bool:
    """« Lyon » ou « Lyon (Rhône, 69) », mais pas « Lyon » pour « Lyonville »."""
    return _folded(wanted) in {_folded(label), _folded(label.split(" (")[0])}


def _number(query: dict, name: str, default: int, low: int, high: int) -> int:
    try:
        value = int(query.get(name) or default)
    except ValueError:
        value = low - 1
    if not low <= value <= high:
        raise ApiError(400, f"« {name} » doit être un nombre entre {low} et {high}.")
    return value


def _route(route: dict) -> dict:
    return {
        "mode": route["mode"], "company": route.get("company") or route["booking_name"],
        "departure": route["start"], "arrival": route["end"], "duration_minutes": route["minutes"],
        "changes": route.get("changes", 0),
        "price": {"min": route["low"], "max": route.get("high"), "currency": "EUR",
                  "exact": bool(route.get("exact")), "text": route["price"]},
        "booking_url": route["booking_url"],
        "steps": [{key: segment[key] for key in ("time", "end", "mode", "company", "from", "to")}
                  for segment in route["segments"]],
    }


def answer(resource: str, query: dict, search, suggest) -> dict:
    """Contenu d'une réponse, une fois la clé acceptée."""
    if resource == "search":
        modes = [mode.strip().lower() for mode in (query.get("modes") or ",".join(MODES)).split(",") if mode.strip()]
        unknown = [mode for mode in modes if mode not in MODES]
        if unknown:
            raise ApiError(400, f"Mode inconnu : {unknown[0]}. Modes acceptés : {', '.join(MODES)}.")
        found = search({**{name: query.get(name) for name in ("from", "to", "date", "time", "passengers")
                           if query.get(name)}, "transportModes": modes})
        return {"from": found["from"], "to": found["to"], "date": found["date"], "passengers": found["passengers"],
                "routes": [_route(route) for route in found["routes"]], "warnings": found["warnings"]}
    if resource == "prices":
        limit, offset = _number(query, "limit", PAGE, 1, 500), _number(query, "offset", 0, 0, store.MAX_ROWS * 2)
        rows = [row for row in store.upcoming()
                if all(not query.get(name) or _city_matches(row[column], query[name])
                       for name, column in (("from", "origin"), ("to", "destination")))
                and query.get("date") in (None, "", row["travel_date"])]
        rows.sort(key=lambda row: (row["low"], row["travel_date"], row["depart"]))
        return {"total": len(rows), "prices": [{
            "from": row["origin"], "to": row["destination"], "date": row["travel_date"], "mode": row["mode"],
            "company": row["company"], "departure": row["depart"], "arrival": row["arrive"],
            "duration_minutes": row["duration"], "changes": row["transfers"],
            "price": {"min": row["low"], "max": row["high"], "currency": "EUR", "exact": bool(row["exact"])},
            "seen_at": row["seen_at"],
        } for row in rows[offset:offset + limit]]}
    if resource == "places":
        if len((query.get("q") or "").strip()) < 2:
            raise ApiError(400, "« q » doit contenir au moins 2 lettres.")
        return {"places": suggest(query["q"])}
    raise ApiError(404, "Route inconnue. Routes disponibles : search, prices, places.")
