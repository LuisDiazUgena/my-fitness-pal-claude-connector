"""
MyFitnessPal client: reads the food diary and logs "Quick add" entries (calories and macros).

MyFitnessPal has no public API. This uses the endpoints of its own web app with the session
cookie of a logged-in browser. MyFitnessPal renews that cookie on every visit; the renewed one
is saved in a session file so the connection lasts as long as the connector keeps being used.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import unicodedata
from datetime import date, datetime, timedelta
from pathlib import Path

import requests

BASE_URL = "https://www.myfitnesspal.com"
SESSION_COOKIE = "__Secure-next-auth.session-token"
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"
KJ_PER_KCAL = 4.184
MAX_CALORIES = 50000  # the limit of MyFitnessPal's own quick add form

# Common names for the four default meals, in English and Spanish, by meal position.
MEAL_ALIASES = {
    0: {"breakfast", "desayuno"},
    1: {"lunch", "comida", "almuerzo"},
    2: {"dinner", "cena"},
    3: {"snack", "snacks", "merienda", "tentempie", "picoteo", "aperitivo"},
}
DATE_WORDS = {"today": 0, "hoy": 0, "yesterday": -1, "ayer": -1, "anteayer": -2, "tomorrow": 1, "manana": 1}


class SessionExpired(Exception):
    """The browser session is no longer valid: a new cookie is needed."""


class InvalidInput(ValueError):
    """An argument that cannot be sent to MyFitnessPal (unknown meal, wrong date...)."""


def _plain(text: str) -> str:
    """Lowercase and without accents, to compare names."""
    return "".join(c for c in unicodedata.normalize("NFD", text.strip().lower()) if unicodedata.category(c) != "Mn")


def parse_cookie(value: str) -> dict[str, str]:
    """The whole "Cookie:" header copied from the browser, or just the session token."""
    value = value.strip().removeprefix("Cookie:").strip()
    if "=" not in value:
        return {SESSION_COOKIE: value}
    return {n: v for n, _, v in (p.strip().partition("=") for p in value.split(";")) if n}


def resolve_date(value: str, today: date) -> str:
    """YYYY-MM-DD, or a word such as "today"/"hoy" or "yesterday"/"ayer"."""
    word = _plain(value)
    if word in DATE_WORDS:
        return (today + timedelta(days=DATE_WORDS[word])).isoformat()
    try:
        return date.fromisoformat(value.strip()).isoformat()
    except ValueError:
        raise InvalidInput(f"invalid date {value!r}: use YYYY-MM-DD, 'today' or 'yesterday'") from None


def resolve_meal(value: str | int, meal_names: list[str]) -> str:
    """The user's own name for a meal, given that name, its position (0-based) or a common alias."""
    if isinstance(value, int) or str(value).strip().isdigit():
        position = int(value)
        if 0 <= position < len(meal_names):
            return meal_names[position]
    else:
        wanted = _plain(str(value))
        for name in meal_names:
            if _plain(name) == wanted:
                return name
        for position, aliases in MEAL_ALIASES.items():
            if wanted in aliases and position < len(meal_names):
                return meal_names[position]
    raise InvalidInput(f"unknown meal {value!r}: the meals in this diary are {', '.join(meal_names)}")


def quick_add_item(day: str, meal_name: str, calories: float, protein: float | None,
                   carbs: float | None, fat: float | None) -> dict:
    if not 0 < calories <= MAX_CALORIES:
        raise InvalidInput(f"calories must be between 0 and {MAX_CALORIES}")
    for label, grams in (("protein", protein), ("carbs", carbs), ("fat", fat)):
        if grams is not None and grams < 0:
            raise InvalidInput(f"{label} cannot be negative")
    return {
        "type": "quick_add",
        "date": day,
        "meal_name": meal_name,
        "nutritional_contents": {
            "energy": {"value": round(calories), "unit": "calories"},
            "protein": round(protein or 0, 1),
            "carbohydrates": round(carbs or 0, 1),
            "fat": round(fat or 0, 1),
        },
    }


def kcal(nutrients: dict) -> float:
    energy = nutrients.get("energy")
    if isinstance(energy, dict):
        value = float(energy.get("value") or 0)
        return value / KJ_PER_KCAL if str(energy.get("unit", "")).lower() in ("kilojoules", "kj") else value
    return float(energy or nutrients.get("calories") or 0)


def summarize_entry(item: dict) -> dict:
    nutrients = item.get("nutritional_contents") or {}
    food = item.get("food") or {}
    serving = item.get("serving_size") or {}
    description = food.get("description") or ""
    entry = {
        "id": item.get("id"),
        "meal": item.get("meal_name"),
        "food": "Quick add" if item.get("type") == "quick_add" or description.startswith("Quick Add") else description,
        "calories": round(kcal(nutrients)),
        "protein_g": round(float(nutrients.get("protein") or 0), 1),
        "carbs_g": round(float(nutrients.get("carbohydrates") or 0), 1),
        "fat_g": round(float(nutrients.get("fat") or 0), 1),
    }
    if serving and item.get("servings") is not None:
        entry["amount"] = f"{item['servings']:g} × {serving.get('value', 1):g} {serving.get('unit', '')}".strip()
    return entry


def summarize_day(day: str, items: list[dict], meal_names: list[str]) -> dict:
    """The day's food entries grouped by meal, with the totals."""
    entries = [summarize_entry(i) for i in items if i.get("type", "food_entry") in ("food_entry", "quick_add")]
    meals: dict[str, list[dict]] = {name: [] for name in meal_names}
    for e in entries:  # setdefault: a meal renamed or removed since the entry was logged
        meals.setdefault(e["meal"], []).append(e)
    total = {k: round(sum(e[k] for e in entries), 1) for k in ("calories", "protein_g", "carbs_g", "fat_g")}
    total["calories"] = round(total["calories"])
    return {"date": day, "meals": meals, "total": total}


def _fingerprint(cookie: str) -> str:
    return hashlib.sha256(cookie.encode()).hexdigest()


class CookieStore:
    """The cookie set in the configuration and the renewed one saved after each visit."""

    def __init__(self, configured: str, session_file: Path):
        self.configured = configured
        self.session_file = session_file
        self._lock = threading.Lock()

    def current(self) -> str:
        """The renewed cookie, unless a different one was configured since it was saved."""
        try:
            saved = json.loads(self.session_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return self.configured
        if saved.get("source") == _fingerprint(self.configured) and saved.get("cookie"):
            return saved["cookie"]
        return self.configured

    def save(self, cookie: str) -> None:
        if not cookie:
            return
        with self._lock:
            tmp = self.session_file.with_suffix(".tmp")
            tmp.write_text(json.dumps({"source": _fingerprint(self.configured), "cookie": cookie}), encoding="utf-8")
            os.chmod(tmp, 0o600)
            tmp.replace(self.session_file)


class MyFitnessPal:
    """One logged-in session. Raises SessionExpired if the cookie no longer works."""

    def __init__(self, cookie: str, session: requests.Session | None = None):
        self.session = session or requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT, "Accept": "application/json"})
        for name, value in parse_cookie(cookie).items():
            self.session.cookies.set(name, value, domain=".myfitnesspal.com", path="/")
        response = self.session.get(f"{BASE_URL}/api/auth/session", allow_redirects=False, timeout=30)
        response.raise_for_status()
        try:
            logged_in = bool(response.json().get("userId"))
        except ValueError:
            logged_in = False
        if not logged_in:
            raise SessionExpired("the MyFitnessPal session is not logged in")

    def cookie(self) -> str:
        """The current session cookie (MyFitnessPal renews it on each visit)."""
        return "; ".join(f"{c.name}={c.value}" for c in self.session.cookies if c.name.startswith(SESSION_COOKIE))

    def _check(self, response: requests.Response) -> requests.Response:
        if response.is_redirect or response.status_code in (401, 403):
            raise SessionExpired(f"HTTP {response.status_code} from MyFitnessPal")
        if response.status_code >= 400:
            raise RuntimeError(f"HTTP {response.status_code} from MyFitnessPal: {response.text[:300]}")
        return response

    def meal_names(self) -> list[str]:
        response = self._check(self.session.get(
            f"{BASE_URL}/api/services/users", params={"fields[]": ["diary_preferences"]},
            allow_redirects=False, timeout=30))
        names = ((response.json().get("diary_preferences") or {}).get("meal_names")) or []
        return names or ["Breakfast", "Lunch", "Dinner", "Snacks"]

    def diary(self, day: str) -> list[dict]:
        response = self._check(self.session.get(
            f"{BASE_URL}/api/services/diary/read_diary",
            params={"entry_date": day, "fields": "all", "types": "food_entry"},
            allow_redirects=False, timeout=30))
        payload = response.json()
        return payload if isinstance(payload, list) else payload.get("items") or []

    def add(self, item: dict) -> dict:
        response = self._check(self.session.post(
            f"{BASE_URL}/api/services/diary", json={"items": [item]}, allow_redirects=False, timeout=30))
        created = response.json()
        return created[0] if isinstance(created, list) and created else {}

    def delete(self, entry_id: str) -> None:
        self._check(self.session.delete(
            f"{BASE_URL}/api/services/diary/{entry_id}", allow_redirects=False, timeout=30))


def today_local(tz: str | None = None) -> date:
    if tz:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo(tz)).date()
    return date.today()
