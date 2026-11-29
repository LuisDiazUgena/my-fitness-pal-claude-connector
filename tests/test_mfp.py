import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import mfp  # noqa: E402

MEALS = ["Breakfast", "Lunch", "Dinner", "Snacks"]


class ResolveDate(unittest.TestCase):
    today = date(2026, 3, 1)

    def test_iso_date(self):
        self.assertEqual(mfp.resolve_date("2026-02-14", self.today), "2026-02-14")

    def test_words_in_english_and_spanish(self):
        self.assertEqual(mfp.resolve_date("today", self.today), "2026-03-01")
        self.assertEqual(mfp.resolve_date("Hoy", self.today), "2026-03-01")
        self.assertEqual(mfp.resolve_date("ayer", self.today), "2026-02-28")
        self.assertEqual(mfp.resolve_date("yesterday", self.today), "2026-02-28")

    def test_invalid(self):
        with self.assertRaises(mfp.InvalidInput):
            mfp.resolve_date("14/02/2026", self.today)


class ResolveMeal(unittest.TestCase):
    def test_own_name_any_case(self):
        self.assertEqual(mfp.resolve_meal("dinner", MEALS), "Dinner")

    def test_spanish_aliases(self):
        self.assertEqual(mfp.resolve_meal("Desayuno", MEALS), "Breakfast")
        self.assertEqual(mfp.resolve_meal("comida", MEALS), "Lunch")
        self.assertEqual(mfp.resolve_meal("cena", MEALS), "Dinner")
        self.assertEqual(mfp.resolve_meal("tentempié", MEALS), "Snacks")

    def test_position(self):
        self.assertEqual(mfp.resolve_meal("2", MEALS), "Dinner")
        self.assertEqual(mfp.resolve_meal(3, MEALS), "Snacks")

    def test_renamed_meals(self):
        meals = ["Desayuno", "Comida", "Cena", "Merienda", "Pre-entreno"]
        self.assertEqual(mfp.resolve_meal("pre-entreno", meals), "Pre-entreno")
        self.assertEqual(mfp.resolve_meal("breakfast", meals), "Desayuno")

    def test_unknown(self):
        with self.assertRaises(mfp.InvalidInput):
            mfp.resolve_meal("brunch", MEALS)
        with self.assertRaises(mfp.InvalidInput):
            mfp.resolve_meal("4", MEALS)


class QuickAddItem(unittest.TestCase):
    def test_payload(self):
        item = mfp.quick_add_item("2026-03-01", "Lunch", 612.4, 30.04, 70, None)
        self.assertEqual(item, {
            "type": "quick_add", "date": "2026-03-01", "meal_name": "Lunch",
            "nutritional_contents": {"energy": {"value": 612, "unit": "calories"},
                                     "protein": 30.0, "carbohydrates": 70, "fat": 0},
        })

    def test_limits(self):
        for calories in (0, -5, mfp.MAX_CALORIES + 1):
            with self.assertRaises(mfp.InvalidInput):
                mfp.quick_add_item("2026-03-01", "Lunch", calories, None, None, None)
        with self.assertRaises(mfp.InvalidInput):
            mfp.quick_add_item("2026-03-01", "Lunch", 100, -1, None, None)


class Summaries(unittest.TestCase):
    items = [
        {"id": "a", "type": "food_entry", "meal_name": "Breakfast", "servings": 85,
         "serving_size": {"value": 1, "unit": "g"}, "food": {"description": "Raspberries"},
         "nutritional_contents": {"energy": {"unit": "calories", "value": 21.25}, "protein": 0.85,
                                  "carbohydrates": 5.1, "fat": 0}},
        {"id": "b", "type": "food_entry", "meal_name": "Snacks",
         "food": {"description": "Quick Add - MyFitnessPal Premium"},
         "nutritional_contents": {"energy": {"unit": "kilojoules", "value": 418.4}, "protein": 5,
                                  "carbohydrates": 10, "fat": 2}},
        {"id": "c", "type": "exercise_entry", "meal_name": None},
        {"id": "d", "type": "food_entry", "meal_name": "Brunch", "food": {"description": "Toast"},
         "nutritional_contents": {"energy": 80}},
    ]

    def test_entry(self):
        entry = mfp.summarize_entry(self.items[0])
        self.assertEqual(entry, {"id": "a", "meal": "Breakfast", "food": "Raspberries", "calories": 21,
                                 "protein_g": 0.8, "carbs_g": 5.1, "fat_g": 0.0, "amount": "85 × 1 g"})

    def test_quick_add_in_kilojoules(self):
        entry = mfp.summarize_entry(self.items[1])
        self.assertEqual((entry["food"], entry["calories"]), ("Quick add", 100))

    def test_day(self):
        day = mfp.summarize_day("2026-03-01", self.items, MEALS)
        self.assertEqual(list(day["meals"]), MEALS + ["Brunch"])
        self.assertEqual([e["id"] for e in day["meals"]["Breakfast"]], ["a"])
        self.assertEqual(day["meals"]["Lunch"], [])
        self.assertEqual(day["total"], {"calories": 201, "protein_g": 5.8, "carbs_g": 15.1, "fat_g": 2.0})


class ParseCookie(unittest.TestCase):
    def test_header_or_token(self):
        self.assertEqual(mfp.parse_cookie("abc"), {mfp.SESSION_COOKIE: "abc"})
        self.assertEqual(mfp.parse_cookie("Cookie: a=1; b=2"), {"a": "1", "b": "2"})


class CookieStoreTest(unittest.TestCase):
    def test_renewed_cookie_until_a_new_one_is_configured(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "session.json"
            store = mfp.CookieStore("first", path)
            self.assertEqual(store.current(), "first")
            store.save("renewed")
            self.assertEqual(store.current(), "renewed")
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(mfp.CookieStore("second", path).current(), "second")

    def test_corrupt_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "session.json"
            path.write_text("{not json")
            self.assertEqual(mfp.CookieStore("first", path).current(), "first")


if __name__ == "__main__":
    unittest.main()
