"""Petite base de données des prix et horaires relevés.

- Sur Render : PostgreSQL, dès que DATABASE_URL est définie (voir render.yaml).
- En local : un fichier SQLite, data/easytrip.db, sans rien installer.

La table principale, `releves`, est bornée à MAX_ROWS lignes. Aucune donnée
personnelle n'y entre : ni adresse IP, ni adresse saisie, seulement des villes.
Une panne de la base ne doit jamais bloquer une recherche : les fonctions
publiques journalisent l'erreur et renvoient une valeur vide.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
SQLITE_PATH = Path(os.environ.get("EASYTRIP_DB") or Path(__file__).resolve().parent / "data" / "easytrip.db")
MAX_ROWS = 5000
KEEP_DAYS = 30  # on garde un relevé 30 jours après la date du voyage

COLUMNS = ("origin", "destination", "travel_date", "mode", "depart", "company",
           "arrive", "duration", "transfers", "low", "high", "exact", "seen_at")
KEY = COLUMNS[:6]

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS releves (
        origin TEXT NOT NULL, destination TEXT NOT NULL, travel_date TEXT NOT NULL,
        mode TEXT NOT NULL, depart TEXT NOT NULL, company TEXT NOT NULL,
        arrive TEXT NOT NULL, duration INTEGER NOT NULL, transfers INTEGER NOT NULL,
        low REAL, high REAL, exact INTEGER NOT NULL, seen_at TEXT NOT NULL,
        PRIMARY KEY (origin, destination, travel_date, mode, depart, company))""",
    "CREATE TABLE IF NOT EXISTS etat (cle TEXT PRIMARY KEY, valeur TEXT NOT NULL)",
    # Clés de l'API publique : l'empreinte seulement, jamais la clé.
    """CREATE TABLE IF NOT EXISTS cles (
        empreinte TEXT PRIMARY KEY, jour TEXT NOT NULL, appels INTEGER NOT NULL, vue_le TEXT NOT NULL)""",
)

_ready = False
_lock = threading.Lock()


@contextmanager
def _connection():
    """Une connexion courte par opération, validée ou annulée en bloc."""
    global _ready
    if DATABASE_URL:
        import psycopg  # installé seulement là où PostgreSQL sert
        connection = psycopg.connect(DATABASE_URL, connect_timeout=10)
    else:
        SQLITE_PATH.parent.mkdir(exist_ok=True)
        connection = sqlite3.connect(SQLITE_PATH, timeout=10)
    try:
        with _lock:
            if not _ready:
                for statement in SCHEMA:
                    connection.execute(statement)
                connection.commit()
                _ready = True
        yield connection
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    finally:
        connection.close()


def _sql(query: str) -> str:
    return query.replace("?", "%s") if DATABASE_URL else query


def _log(action: str, error: Exception) -> None:
    # Le type suffit : le message d'une erreur de connexion peut contenir l'hôte.
    print(f"Base de données : {action} impossible ({type(error).__name__}).", flush=True)


def now() -> datetime:
    return datetime.now(timezone.utc)


def save(rows: list[dict]) -> int:
    """Ajoute ou met à jour des relevés. Renvoie le nombre de lignes écrites."""
    if not rows:
        return 0
    seen_at = now().isoformat(timespec="seconds")
    values = [tuple({**row, "seen_at": seen_at}[column] for column in COLUMNS) for row in rows]
    updates = ", ".join(f"{column} = excluded.{column}" for column in COLUMNS if column not in KEY)
    query = _sql(f"INSERT INTO releves ({', '.join(COLUMNS)}) VALUES ({', '.join('?' * len(COLUMNS))}) "
                 f"ON CONFLICT ({', '.join(KEY)}) DO UPDATE SET {updates}")
    try:
        with _connection() as connection:
            connection.cursor().executemany(query, values)
        return len(values)
    except Exception as error:
        _log("écriture", error)
        return 0


def prune() -> None:
    """Garde la base toute petite : voyages passés, puis lignes les plus anciennes."""
    oldest = (date.today() - timedelta(days=KEEP_DAYS)).isoformat()
    try:
        with _connection() as connection:
            connection.execute(_sql("DELETE FROM releves WHERE travel_date < ?"), (oldest,))
            row = connection.execute(
                _sql("SELECT seen_at FROM releves ORDER BY seen_at DESC LIMIT 1 OFFSET ?"), (MAX_ROWS,)).fetchone()
            if row:
                connection.execute(_sql("DELETE FROM releves WHERE seen_at <= ?"), (row[0],))
    except Exception as error:
        _log("nettoyage", error)


def upcoming() -> list[dict]:
    """Relevés avec prix, pour les voyages à partir de demain."""
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    try:
        with _connection() as connection:
            rows = connection.execute(
                _sql(f"SELECT {', '.join(COLUMNS)} FROM releves WHERE low IS NOT NULL AND travel_date >= ?"),
                (tomorrow,)).fetchall()
        return [dict(zip(COLUMNS, row)) for row in rows]
    except Exception as error:
        _log("lecture", error)
        return []


def lowest(origin: str, destination: str) -> dict | None:
    """Prix le plus bas relevé entre deux villes, toutes dates confondues."""
    try:
        with _connection() as connection:
            row = connection.execute(
                _sql("SELECT low, company, travel_date FROM releves WHERE origin = ? AND destination = ? "
                     "AND low IS NOT NULL ORDER BY low, travel_date DESC LIMIT 1"), (origin, destination)).fetchone()
            count = connection.execute(
                _sql("SELECT COUNT(*) FROM releves WHERE origin = ? AND destination = ? AND low IS NOT NULL"),
                (origin, destination)).fetchone()[0]
        return {"low": row[0], "company": row[1], "date": row[2], "count": count} if row else None
    except Exception as error:
        _log("lecture", error)
        return None


def page(offset: int, limit: int) -> tuple[int, list[dict]]:
    """Nombre total et relevés les plus récents (panneau staff). Lève si la base est injoignable."""
    with _connection() as connection:
        total = connection.execute("SELECT COUNT(*) FROM releves").fetchone()[0]
        rows = connection.execute(
            _sql(f"SELECT {', '.join(COLUMNS)} FROM releves ORDER BY seen_at DESC, {', '.join(KEY)} LIMIT ? OFFSET ?"),
            (limit, offset)).fetchall()
    return total, [dict(zip(COLUMNS, row)) for row in rows]


def get_state(key: str) -> str | None:
    """Lève une exception si la base est injoignable : l'appelant doit le savoir."""
    with _connection() as connection:
        row = connection.execute(_sql("SELECT valeur FROM etat WHERE cle = ?"), (key,)).fetchone()
    return row[0] if row else None


def set_state(key: str, value: str) -> None:
    with _connection() as connection:
        connection.execute(_sql("INSERT INTO etat (cle, valeur) VALUES (?, ?) "
                                "ON CONFLICT (cle) DO UPDATE SET valeur = excluded.valeur"), (key, value))


# Clés de l'API publique (api.py). Ces fonctions lèvent si la base est injoignable.

def add_key(digest: str, maximum: int) -> bool:
    """Enregistre une clé, après avoir retiré celles inutilisées depuis 90 jours."""
    moment = now()
    with _connection() as connection:
        connection.execute(_sql("DELETE FROM cles WHERE vue_le < ?"), ((moment - timedelta(days=90)).isoformat(),))
        if connection.execute("SELECT COUNT(*) FROM cles").fetchone()[0] >= maximum:
            return False
        connection.execute(_sql("INSERT INTO cles (empreinte, jour, appels, vue_le) VALUES (?, '', 0, ?)"),
                           (digest, moment.isoformat()))
    return True


def key_usage(digest: str, today: str) -> int | None:
    """Appels du jour, ou None si la clé n'existe pas."""
    with _connection() as connection:
        row = connection.execute(_sql("SELECT jour, appels FROM cles WHERE empreinte = ?"), (digest,)).fetchone()
    return None if row is None else row[1] if row[0] == today else 0


def count_call(digest: str, today: str, limit: int) -> bool:
    """Compte un appel en une seule requête : deux appels simultanés ne dépassent pas la limite."""
    with _connection() as connection:
        return connection.execute(
            _sql("UPDATE cles SET appels = CASE WHEN jour = ? THEN appels + 1 ELSE 1 END, jour = ?, vue_le = ? "
                 "WHERE empreinte = ? AND (jour <> ? OR appels < ?)"),
            (today, today, now().isoformat(), digest, today, limit)).rowcount == 1


def delete_key(digest: str) -> None:
    with _connection() as connection:
        connection.execute(_sql("DELETE FROM cles WHERE empreinte = ?"), (digest,))
