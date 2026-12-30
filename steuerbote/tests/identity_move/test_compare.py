"""The comparison of the captures before and after the move of the identity, without a site."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from steuerbote.tests.identity_move.compare import differences, main

DOCUMENT = {"header": {"empfaenger": "9123"}, "nutzdaten": "<Nutzdaten/>"}
BEFORE = {
	"documents": {
		"VAT Return/A": DOCUMENT,
		"VAT Return/B": {"error": "ValidationError", "message": "before"},
		"Annual Accounts/C": {"master_data": "x", "notes": {"error": "HeldBackError"}},
	},
	"calculations": {"VAT Return/A": {"status": "Bereit", "codes": {"hints": ["X"]}, "transmittable": "ok"}},
	"deadlines": {"A": {"deadline": "2026-12-10"}},
	"companies": {"Muster GmbH": {"2026": {"small_business": False, "permanent_extension": True}}},
}


class CompareTest(TestCase):
	def test_equal_captures_differ_in_nothing_and_the_facts_of_the_companies_are_left_to_verify(self):
		after = json.loads(json.dumps(BEFORE))
		after["companies"]["Muster GmbH"]["2026"]["permanent_extension"] = None
		self.assertEqual(differences(BEFORE, after), ([], 3))

	def test_an_error_must_keep_its_message(self):
		after = json.loads(json.dumps(BEFORE))
		after["documents"]["VAT Return/B"]["message"] = "after"
		after["documents"]["Annual Accounts/C"]["notes"] = {"error": "HeldBackError", "message": "other"}
		after["calculations"]["VAT Return/A"]["transmittable"] = {"error": "ValidationError", "message": "no"}
		found, _ = differences(BEFORE, after)
		self.assertEqual(
			found,
			[
				"documents/Annual Accounts/C: notes message",
				"documents/VAT Return/B: message",
				"calculations/VAT Return/A: transmittable",
			],
		)

	def test_names_each_difference_by_document_and_key(self):
		after = json.loads(json.dumps(BEFORE))
		after["documents"]["VAT Return/A"]["nutzdaten"] = "<Nutzdaten>9181</Nutzdaten>"
		after["documents"]["VAT Return/B"] = DOCUMENT
		after["documents"]["Annual Accounts/C"]["notes"] = "y"
		after["documents"]["VAT Return/D"] = DOCUMENT
		after["deadlines"]["A"] = {"deadline": "2026-11-10"}
		after["calculations"]["VAT Return/A"]["codes"] = {"hints": ["BESTEUERUNG-UNBEKANNT", "X"]}
		found, _ = differences(BEFORE, after)
		self.assertEqual(
			found,
			[
				"documents/Annual Accounts/C: notes built after only",
				"documents/VAT Return/A: nutzdaten",
				"documents/VAT Return/B: built after only",
				"documents/VAT Return/D: only after",
				"calculations/VAT Return/A: codes",
				"deadlines/A: value",
			],
		)
		self.assertNotIn("9181", " ".join(found))

	def test_the_exit_code_fails_a_difference_and_a_capture_without_a_built_document(self):
		with TemporaryDirectory() as directory:
			paths = [Path(directory) / name for name in ("before.json", "after.json", "empty.json")]
			paths[0].write_text(json.dumps(BEFORE), encoding="utf-8")
			paths[1].write_text(json.dumps({**BEFORE, "deadlines": {}}), encoding="utf-8")
			paths[2].write_text(json.dumps({}), encoding="utf-8")
			self.assertEqual(main([str(paths[0]), str(paths[0])]), 0)
			self.assertEqual(main([str(paths[0]), str(paths[1])]), 1)
			self.assertEqual(main([str(paths[2]), str(paths[2])]), 1)
