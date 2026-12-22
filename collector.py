"""Collecte automatique : le serveur relève lui-même horaires et prix.

Un fil d'arrière-plan passe en revue quelques liaisons fréquentées, pour demain
et pour dans une semaine, et range le résultat dans la base (store.py).

Il reste volontairement lent et léger : une requête à la fois, une pause entre
chaque, un passage toutes les 6 heures. Les API interrogées sont gratuites et
partagées. Si le serveur vient de redémarrer (Render gratuit s'endort), il
regarde la date du dernier passage avant d'en relancer un.

Réglages : COLLECTE=0 pour désactiver, COLLECTE_HEURES pour l'intervalle.
"""

from __future__ import annotations

import os
import threading
import time
from datetime import datetime, timedelta

import store

ROUTES = [
    ("Paris", "Lyon"), ("Paris", "Marseille"), ("Paris", "Bordeaux"), ("Paris", "Lille"),
    ("Paris", "Nantes"), ("Paris", "Strasbourg"), ("Lyon", "Marseille"), ("Bordeaux", "Toulouse"),
]
DAYS_AHEAD = (1, 7)
KINDS = ("train", "bus")
PAUSE = 4  # secondes entre deux requêtes
MAX_FAILURES = 4  # échecs d'affilée avant d'abandonner le passage


def interval_hours() -> float:
    try:
        return max(1.0, float(os.environ.get("COLLECTE_HEURES", "6")))
    except ValueError:
        return 6.0


def enabled() -> bool:
    return os.environ.get("COLLECTE", "1") != "0"


def to_rows(routes: list[dict], origin: str, destination: str, travel_date: str) -> list[dict]:
    """Ne garde que les vrais horaires de train et de car."""
    return [{
        "origin": origin, "destination": destination, "travel_date": travel_date,
        "mode": route["mode"], "depart": route["start"], "arrive": route["end"],
        "company": route["company"], "duration": route["minutes"], "transfers": route["changes"],
        "low": route["low"], "high": route["high"], "exact": int(route["exact"]),
    } for route in routes if route.get("source") == "transitous"]


def collect_once(geocode, search, timezone, pause: float = PAUSE) -> int:
    """Un passage complet. Renvoie le nombre de relevés enregistrés."""
    saved = failures = 0
    for origin_name, destination_name in ROUTES:
        for days in DAYS_AHEAD:
            day = datetime.now(timezone).date() + timedelta(days=days)
            departure = datetime(day.year, day.month, day.day, 8, 0, tzinfo=timezone)
            for kind in KINDS:
                try:
                    origin, destination = geocode(origin_name), geocode(destination_name)
                    routes = search(origin, destination, departure, kind)
                    saved += store.save(to_rows(routes, origin["name"], destination["name"], day.isoformat()))
                    failures = 0
                except Exception as error:  # un trajet en échec ne doit pas arrêter les autres
                    failures += 1
                    print(f"Collecte {origin_name}-{destination_name} ({kind}) : {error}", flush=True)
                    if failures >= MAX_FAILURES:
                        return saved
                time.sleep(pause)
    return saved


def _seconds_until_due() -> float:
    last = store.get_state("derniere_collecte")
    if not last:
        return 0
    due = datetime.fromisoformat(last) + timedelta(hours=interval_hours())
    return max(0.0, (due - store.now()).total_seconds())


def _loop(geocode, search, timezone) -> None:
    while True:
        try:
            wait = _seconds_until_due()
            if wait <= 0:
                # Noté avant de commencer : un redémarrage en plein passage ne relance pas tout.
                store.set_state("derniere_collecte", store.now().isoformat())
                saved = collect_once(geocode, search, timezone)
                store.prune()
                print(f"Collecte terminée : {saved} relevés enregistrés.", flush=True)
                continue
        except Exception as error:
            print(f"Collecte reportée ({type(error).__name__}).", flush=True)
            wait = 600
        time.sleep(min(wait, 3600) + 1)


def start(geocode, search, timezone) -> bool:
    if not enabled():
        return False
    threading.Thread(target=_loop, args=(geocode, search, timezone), daemon=True).start()
    return True


def board() -> dict:
    """Le trajet le moins cher relevé pour chaque liaison suivie."""
    rows = store.upcoming()
    followed = {pair: index for index, pair in enumerate(ROUTES)}
    best: dict[tuple, dict] = {}
    for row in rows:
        pair = (row["origin"], row["destination"])
        if pair in followed and (pair not in best or row["low"] < best[pair]["low"]):
            best[pair] = row
    return {"departures": [best[pair] for pair in sorted(best, key=followed.get)],
            "updated": max((row["seen_at"] for row in best.values()), default=None)}
