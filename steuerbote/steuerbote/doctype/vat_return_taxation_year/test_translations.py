"""Every text the table Taxation per Year of the VAT Return Settings shows has a German translation in
translations/de.csv: its name, the labels and descriptions of its fields and the values of the taxation."""

import csv
import json
from pathlib import Path
from unittest import TestCase

APP = Path(__file__).resolve().parents[3]
TRANSLATIONS = APP / "translations" / "de.csv"
DEFINITION = Path(__file__).with_name("vat_return_taxation_year.json")
# The values of the taxation are the German terms of the forms, which every language shows as they are.
UNTRANSLATED = frozenset({"Soll", "Ist"})


def translations() -> dict[str, str]:
	with TRANSLATIONS.open(encoding="utf-8", newline="") as file:
		return dict(csv.reader(file))


def texts_of_the_table() -> set[str]:
	definition = json.loads(DEFINITION.read_text(encoding="utf-8"))
	texts = {definition["name"]}
	for field in definition["fields"]:
		texts.update(field[key] for key in ("label", "description") if field.get(key))
		if field["fieldtype"] == "Select":
			texts.update(option for option in field["options"].split("\n") if option)
	return texts


class TranslationsTest(TestCase):
	def test_every_text_of_the_table_is_translated(self):
		german = translations()
		for text in sorted(texts_of_the_table() - UNTRANSLATED):
			with self.subTest(text=text):
				self.assertTrue(german.get(text))

	def test_the_values_of_the_taxation_stay_as_they_are(self):
		german = translations()
		for value in sorted(UNTRANSLATED & texts_of_the_table()):
			with self.subTest(value=value):
				self.assertEqual(german.get(value, value), value)

	def test_the_table_and_its_label_in_the_settings_read_besteuerung_je_jahr(self):
		german = translations()
		self.assertEqual(german["Taxation per Year"], "Besteuerung je Jahr")
		self.assertEqual(german["Taxation"], "Besteuerung")
		self.assertEqual(german["Year"], "Jahr")
