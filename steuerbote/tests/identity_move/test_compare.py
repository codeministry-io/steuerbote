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
	"companies_of": {"VAT Return/A": "Muster GmbH"},
}
NO_STATUS = "Steuerbote E2E Ohne Status GmbH"


def with_no_status_draft(capture: dict, codes: list[str], built: object = DOCUMENT) -> dict:
	"""A capture with a draft Voranmeldung of the company that never stated its Kleinunternehmer status."""
	capture = json.loads(json.dumps(capture))
	capture["documents"]["VAT Return/N"] = built
	capture["calculations"]["VAT Return/N"] = {"status": "Bereit", "codes": {"hints": codes}}
	capture["deadlines"]["N"] = {"deadline": "2026-04-10"}
	capture["companies_of"].update({"VAT Return/N": NO_STATUS, "N": NO_STATUS})
	return capture


class CompareTest(TestCase):
	def test_equal_captures_differ_in_nothing_and_the_facts_of_the_companies_are_left_to_verify(self):
		after = json.loads(json.dumps(BEFORE))
		after["companies"]["Muster GmbH"]["2026"]["permanent_extension"] = None
		self.assertEqual(differences(BEFORE, after), ([], 3))

	def test_the_version_of_the_product_in_the_header_is_no_difference_but_every_other_field_is(self):
		before = json.loads(json.dumps(BEFORE))
		before["documents"]["VAT Return/A"]["header"] = {"empfaenger": "9123", "produkt_version": "0.16.3"}
		after = json.loads(json.dumps(BEFORE))
		after["documents"]["VAT Return/A"]["header"] = {"empfaenger": "9123", "produkt_version": "0.17.0"}
		self.assertEqual(differences(before, after), ([], 3))
		after["documents"]["VAT Return/A"]["header"]["empfaenger"] = "9181"
		self.assertEqual(differences(before, after)[0], ["documents/VAT Return/A: header"])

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

	def test_the_hint_on_the_comparison_with_2025_changes_with_its_catalogue_and_no_other_code_does(self):
		before, after = (json.loads(json.dumps(BEFORE)) for _ in range(2))
		draft = "VAT Return/A"
		before["calculations"][draft]["codes"] = {"hints": ["KEIN-KATALOG", "X"], "findings": "text"}
		after["calculations"][draft]["codes"] = {"hints": ["X", "ZUORDNUNG-JAHRGANG"], "findings": "text"}
		self.assertEqual(differences(before, after), ([], 3))
		for codes in (
			{"hints": ["X"], "findings": "text"},
			{"hints": ["ZUORDNUNG-JAHRGANG"], "findings": "text"},
			{"hints": ["X", "Y", "ZUORDNUNG-JAHRGANG"], "findings": "text"},
			{"hints": ["X", "ZUORDNUNG-JAHRGANG"], "findings": "other"},
			{"hints": ["X", "ZUORDNUNG-JAHRGANG"]},
		):
			with self.subTest(codes=codes):
				after["calculations"][draft]["codes"] = codes
				self.assertEqual(differences(before, after)[0], [f"calculations/{draft}: codes"])

	def test_the_company_without_a_status_must_be_refused_after_the_move(self):
		"""Its regime is unknown after the move, so a fresh Berechnen of its draft must name BESTEUERUNG-UNBEKANNT, which
		it did not before; its other parts may change with that."""
		before = with_no_status_draft(BEFORE, [])
		after = with_no_status_draft(
			BEFORE, ["BESTEUERUNG-UNBEKANNT"], {"error": "ValidationError", "message": "x"}
		)
		after["deadlines"]["N"] = {"deadline": "2026-05-10"}
		self.assertEqual(differences(before, after), ([], 3))
		self.assertEqual(
			differences(before, with_no_status_draft(BEFORE, []))[0],
			["calculations/VAT Return/N: refusal BESTEUERUNG-UNBEKANNT missing after the move"],
		)

	def test_the_company_without_a_status_needs_a_draft(self):
		after = json.loads(json.dumps(BEFORE))
		self.assertEqual(
			differences(BEFORE, after, require_refused=True)[0],
			[f"calculations: no draft of {NO_STATUS}"],
		)

	def test_the_exit_code_fails_a_difference_and_a_capture_without_a_built_document(self):
		with TemporaryDirectory() as directory:
			paths = [Path(directory) / name for name in ("before.json", "after.json", "empty.json")]
			before = with_no_status_draft(BEFORE, [])
			after = with_no_status_draft(BEFORE, ["BESTEUERUNG-UNBEKANNT"])
			paths[0].write_text(json.dumps(before), encoding="utf-8")
			paths[1].write_text(json.dumps({**before, "deadlines": {}}), encoding="utf-8")
			paths.append(Path(directory) / "refused.json")
			paths[3].write_text(json.dumps(after), encoding="utf-8")
			paths[2].write_text(json.dumps({}), encoding="utf-8")
			self.assertEqual(main([str(paths[0]), str(paths[3])]), 0)
			self.assertEqual(main([str(paths[0]), str(paths[0])]), 1)
			self.assertEqual(main([str(paths[0]), str(paths[1])]), 1)
			self.assertEqual(main([str(paths[2]), str(paths[2])]), 1)
