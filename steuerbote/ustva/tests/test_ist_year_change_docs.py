"""The year change of docs/entwicklung.md names the defaults bei Ist beside those for Soll: a new edition of the
DATEV-Kontenrahmen is checked against both, and both carry a revision of their own that test_defaults.py pins."""

import re
from pathlib import Path
from unittest import TestCase

from steuerbote.ustva import defaults
from steuerbote.ustva.tests import test_defaults

DOC = Path(__file__).resolve().parents[3] / "docs" / "entwicklung.md"
CODE = re.compile(r"`([^`]+)`")
DEFAULTS_NAMES = ("DEFAULTS", "IST_DEFAULTS", "REVISION", "IST_REVISION")
"""The defaults of the mapping for Soll and Ist in steuerbote/ustva/defaults.py and the revision of each."""
DIGESTS_NAMES = ("DIGESTS", "IST_DIGESTS")
"""The SHA-256 of each version of the defaults for Soll and Ist in steuerbote/ustva/tests/test_defaults.py."""


def year_change_of_the_voranmeldung() -> str:
	"""The section „Umsatzsteuer-Voranmeldung Schritt für Schritt“ of the year change, with its year 2027."""
	text = DOC.read_text(encoding="utf-8")
	start = text.index("\n### Umsatzsteuer-Voranmeldung Schritt für Schritt\n")
	return text[start : text.index("\n### Umsatzsteuererklärung Schritt für Schritt\n", start)]


class IstDefaultsInTheYearChangeTest(TestCase):
	def test_the_names_are_those_of_the_code(self):
		for name in DEFAULTS_NAMES:
			with self.subTest(name=name):
				self.assertTrue(hasattr(defaults, name))
		for name in DIGESTS_NAMES:
			with self.subTest(name=name):
				self.assertTrue(hasattr(test_defaults, name))

	def test_the_year_change_of_the_voranmeldung_names_the_defaults_for_soll_and_ist(self):
		named = set(CODE.findall(year_change_of_the_voranmeldung()))
		for name in (*DEFAULTS_NAMES, *DIGESTS_NAMES):
			with self.subTest(name=name):
				self.assertIn(name, named)
