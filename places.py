"""Noms de lieux avec leur département : « Lyon (Rhône, 69) »."""

from __future__ import annotations

import re

_LIST = """01 Ain|02 Aisne|03 Allier|04 Alpes-de-Haute-Provence|05 Hautes-Alpes|06 Alpes-Maritimes|07 Ardèche|
08 Ardennes|09 Ariège|10 Aube|11 Aude|12 Aveyron|13 Bouches-du-Rhône|14 Calvados|15 Cantal|16 Charente|
17 Charente-Maritime|18 Cher|19 Corrèze|2A Corse-du-Sud|2B Haute-Corse|21 Côte-d'Or|22 Côtes-d'Armor|23 Creuse|
24 Dordogne|25 Doubs|26 Drôme|27 Eure|28 Eure-et-Loir|29 Finistère|30 Gard|31 Haute-Garonne|32 Gers|33 Gironde|
34 Hérault|35 Ille-et-Vilaine|36 Indre|37 Indre-et-Loire|38 Isère|39 Jura|40 Landes|41 Loir-et-Cher|42 Loire|
43 Haute-Loire|44 Loire-Atlantique|45 Loiret|46 Lot|47 Lot-et-Garonne|48 Lozère|49 Maine-et-Loire|50 Manche|
51 Marne|52 Haute-Marne|53 Mayenne|54 Meurthe-et-Moselle|55 Meuse|56 Morbihan|57 Moselle|58 Nièvre|59 Nord|
60 Oise|61 Orne|62 Pas-de-Calais|63 Puy-de-Dôme|64 Pyrénées-Atlantiques|65 Hautes-Pyrénées|
66 Pyrénées-Orientales|67 Bas-Rhin|68 Haut-Rhin|69 Rhône|70 Haute-Saône|71 Saône-et-Loire|72 Sarthe|73 Savoie|
74 Haute-Savoie|75 Paris|76 Seine-Maritime|77 Seine-et-Marne|78 Yvelines|79 Deux-Sèvres|80 Somme|81 Tarn|
82 Tarn-et-Garonne|83 Var|84 Vaucluse|85 Vendée|86 Vienne|87 Haute-Vienne|88 Vosges|89 Yonne|
90 Territoire de Belfort|91 Essonne|92 Hauts-de-Seine|93 Seine-Saint-Denis|94 Val-de-Marne|95 Val-d'Oise|
971 Guadeloupe|972 Martinique|973 Guyane|974 La Réunion|976 Mayotte"""
DEPARTMENTS = dict(entry.strip().split(" ", 1) for entry in _LIST.split("|"))
_CODES = {name: code for code, name in DEPARTMENTS.items()}


def department_code(result: dict) -> str | None:
    """Code du département d'un résultat de géocodage français."""
    if result.get("country") != "FR":
        return None
    # Le département est au niveau 6 (au niveau 5 pour Lyon, dont le 6 est la métropole).
    for level in (6, 5):
        for area in result.get("areas") or []:
            code = _CODES.get(str(area.get("name", "")).replace("’", "'"))
            if area.get("adminLevel") == level and code:
                return code
    postcode = str(result.get("zip") or "")[:5]
    if postcode.startswith("20"):
        return "2B" if postcode[:3] in {"202", "206"} else "2A"
    code = postcode[:3] if postcode.startswith("97") else postcode[:2]
    return code if code in DEPARTMENTS else None


def label(result: dict) -> str:
    """« Lyon (Rhône, 69) », « Paris (75) », « Barcelone (Espagne) »."""
    name = result.get("name") or ""
    code = department_code(result)
    if code:
        department = DEPARTMENTS[code]
        return f"{name} ({code})" if department == name else f"{name} ({department}, {code})"
    country = next((area.get("name") for area in result.get("areas") or [] if area.get("adminLevel") == 2), None)
    return f"{name} ({country})" if country else name


def split_query(query: str) -> tuple[str, str | None]:
    """Sépare « Saint-Denis (93) » en ville et précision entre parenthèses."""
    match = re.fullmatch(r"\s*(.+?)\s*\(([^()]+)\)\s*", query)
    return (match[1], match[2].strip()) if match else (query.strip(), None)


def matches(result: dict, hint: str) -> bool:
    """La précision peut être un code, un nom de département ou un pays."""
    wanted = {part.strip().casefold() for part in hint.split(",")}
    _, detail = split_query(label(result))
    return wanted <= {part.strip().casefold() for part in (detail or "").split(",")}
