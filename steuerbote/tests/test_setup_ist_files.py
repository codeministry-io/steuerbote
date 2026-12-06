"""The texts Steuerbote einrichten gives bei Ist-Versteuerung, read from their file without a bench: they stand in
steuerbote/steuerbote/setup_ist.py and steuerbote/setup/ist.py beside those of steuerbote/steuerbote/setup.py, and each
reads in German."""

from pathlib import Path
from unittest import TestCase

from steuerbote.tests.test_setup_files import messages, translations

APP = Path(__file__).resolve().parents[1]
SETUP_IST = APP / "steuerbote" / "setup_ist.py"
SETUP_IST_CORE = APP / "setup" / "ist.py"
SETUP = APP / "steuerbote" / "setup.py"


class SetupIstFilesTest(TestCase):
	def test_every_text_of_the_setup_bei_ist_reads_in_german(self):
		texts = messages(SETUP_IST)
		self.assertIn(
			"Bei Ist-Versteuerung Check Tax Templates finds templates of sales taxes that book the tax of a domestic "
			"turnover on the due account: {0}. Point each template to the account not yet due, so that its tax is due "
			"only with the payment.",
			texts,
		)
		german = translations()
		self.assertEqual(sorted(texts - german.keys()), [])

	def test_every_open_point_of_the_setup_bei_ist_reads_in_german(self):
		texts = messages(SETUP_IST_CORE)
		self.assertEqual(len(texts), 3)
		self.assertEqual(sorted(texts - translations().keys()), [])

	def test_no_text_of_the_setup_bei_ist_is_one_of_the_setup_under_soll(self):
		self.assertEqual(messages(SETUP_IST) & messages(SETUP), set())
		self.assertEqual(messages(SETUP_IST_CORE) & messages(SETUP), set())
