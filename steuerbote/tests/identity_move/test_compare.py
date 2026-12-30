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
	"deadlines": {"A": {"deadline": "2026-12-10"}},
	"companies": {"Muster GmbH": {"2026": {"small_business": False, "permanent_extension": True}}},
}


class CompareTest(TestCase):
	def test_equal_captures_differ_in_nothing(self):
		after = json.loads(json.dumps(BEFORE))
		after["documents"]["VAT Return/B"]["message"] = "after"
		self.assertEqual(differences(BEFORE, after), ([], 3))

	def test_names_each_difference_by_document_and_key(self):
		after = json.loads(json.dumps(BEFORE))
		after["documents"]["VAT Return/A"]["nutzdaten"] = "<Nutzdaten>9181</Nutzdaten>"
		after["documents"]["VAT Return/B"] = DOCUMENT
		after["documents"]["Annual Accounts/C"]["notes"] = "y"
		after["documents"]["VAT Return/D"] = DOCUMENT
		after["deadlines"]["A"] = {"deadline": "2026-11-10"}
		after["companies"]["Muster GmbH"]["2026"]["permanent_extension"] = None
		found, _ = differences(BEFORE, after)
		self.assertEqual(
			found,
			[
				"documents/Annual Accounts/C: notes built after only",
				"documents/VAT Return/A: nutzdaten",
				"documents/VAT Return/B: built after only",
				"documents/VAT Return/D: only after",
				"deadlines/A: value",
				"companies/Muster GmbH: value",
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
