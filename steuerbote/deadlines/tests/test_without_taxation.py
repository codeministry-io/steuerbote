"""The deadlines, the Dauerfristverlängerung and the Sondervorauszahlung do not depend on the taxation: neither the
Voranmeldung (§ 18 Absatz 1 Satz 1 and Absatz 2 UStG, § 46 UStDV), nor the Dauerfristverlängerung and the
Sondervorauszahlung (§§ 46 to 48 UStDV), nor the Zusammenfassende Meldung (§ 18a Absatz 1 UStG), nor the Erklärungen
of the year (§ 18 Abs. 3 Satz 1 UStG, § 31 Abs. 1 and 1a KStG, § 14a Satz 1 GewStG, § 5b Abs. 1 EStG, § 149 Abs. 2
Satz 1, Abs. 3 Nr. 2 to 4 and Abs. 4 AO) nor the shift from a weekend or a holiday (§ 108 Absatz 3 AO) tell Soll from
Ist. The modules that compute, read or show these numbers and deadlines therefore never name the taxation, read from
their syntax trees without a bench. Names other than the taxation from the rules of the settings, such as PeriodRule,
Prepayment or has_dauerfrist, stay allowed."""

import ast
from collections.abc import Iterator
from pathlib import Path
from unittest import TestCase

APP = Path(__file__).resolve().parents[2]

PACKAGES = (
	"dauerfrist",
	"deadlines",
	"steuerbote/doctype/vat_return_extension",
	"steuerbote/doctype/vat_return_extension_base",
	"steuerbote/doctype/vat_return_prepayment",
	"steuerbote/doctype/deadline_reminder",
	"steuerbote/report/offene_fristen",
)

MODULES = (
	"dauerfrist/__init__.py",
	"dauerfrist/calculation.py",
	"dauerfrist/form.py",
	"dauerfrist/period.py",
	"deadlines/__init__.py",
	"deadlines/annual.py",
	"deadlines/holidays.py",
	"deadlines/obligations.py",
	"deadlines/overview.py",
	"dauerfrist_sources.py",
	"prior_filings.py",
	"steuerbote/doctype/vat_return/bridge.py",
	"zm_sources.py",
	"holiday_list.py",
	"elster/ust1h_xml.py",
	"steuerbote/deadlines.py",
	"steuerbote/doctype/vat_return_extension/__init__.py",
	"steuerbote/doctype/vat_return_extension/bridge.py",
	"steuerbote/doctype/vat_return_extension/vat_return_extension.py",
	"steuerbote/doctype/vat_return_extension/vat_return_extension_dashboard.py",
	"steuerbote/doctype/vat_return_extension_base/__init__.py",
	"steuerbote/doctype/vat_return_extension_base/vat_return_extension_base.py",
	"steuerbote/doctype/vat_return_prepayment/__init__.py",
	"steuerbote/doctype/vat_return_prepayment/vat_return_prepayment.py",
	"steuerbote/doctype/deadline_reminder/__init__.py",
	"steuerbote/doctype/deadline_reminder/deadline_reminder.py",
	"steuerbote/report/offene_fristen/__init__.py",
	"steuerbote/report/offene_fristen/offene_fristen.py",
)


def names_the_taxation(name: str) -> bool:
	return name.startswith(("Taxation", "taxation_")) or name == "taxation"


def spelled(node: ast.AST) -> list[str]:
	match node:
		case ast.alias(name=module, asname=alias):
			return [*module.split("."), *([alias] if alias else [])]
		case ast.ImportFrom(module=str() as module):
			return module.split(".")
		case ast.Global(names=declared) | ast.Nonlocal(names=declared):
			return declared
		case (
			ast.Name(id=str() as name)
			| ast.Attribute(attr=str() as name)
			| ast.arg(arg=str() as name)
			| ast.keyword(arg=str() as name)
			| ast.FunctionDef(name=str() as name)
			| ast.AsyncFunctionDef(name=str() as name)
			| ast.ClassDef(name=str() as name)
			| ast.ExceptHandler(name=str() as name)
			| ast.Constant(value=str() as name)
		):
			return [name]
	return []


def names(tree: ast.AST) -> Iterator[tuple[int, str]]:
	"""Every name the module spells out with the line it stands on: identifiers, attributes, imported names and
	each part of an imported module path, keyword arguments, parameters, names of functions and classes, and
	strings."""
	for node in ast.walk(tree):
		yield from ((getattr(node, "lineno", 0), name) for name in spelled(node))


def findings(relative: str) -> list[str]:
	path = APP / relative
	tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
	return [f"{relative}:{line}: {name}" for line, name in names(tree) if names_the_taxation(name)]


def is_test(path: Path) -> bool:
	return path.name.startswith("test_") or "tests" in path.parts


class WithoutTaxationTest(TestCase):
	def test_each_module_of_the_list_exists(self):
		self.assertEqual([module for module in MODULES if not (APP / module).is_file()], [])

	def test_the_list_holds_every_module_of_the_packages(self):
		"""A new module of these packages joins the list, so that nothing computes a deadline unread."""
		found = {
			path.relative_to(APP).as_posix()
			for package in PACKAGES
			for path in (APP / package).rglob("*.py")
			if not is_test(path.relative_to(APP / package))
		}
		self.assertEqual(sorted(found - set(MODULES)), [])

	def test_no_module_names_the_taxation(self):
		self.assertEqual([finding for module in MODULES for finding in findings(module)], [])

	def test_the_rule_finds_each_way_of_naming_the_taxation(self):
		source = "\n".join(
			(
				"from steuerbote.ustva.taxation import Taxation",
				"import steuerbote.ustva.taxation as rules",
				"def due(doc, taxation_year=None):",
				"	settings.taxation_for(2027)",
				"	settings.get('taxation_type')",
				"	return compute(taxation='Ist')",
				"class TaxationRule: pass",
				"x = doc.get('payment_terms')",
			)
		)
		self.assertEqual(
			sorted({name for _, name in names(ast.parse(source)) if names_the_taxation(name)}),
			["Taxation", "TaxationRule", "taxation", "taxation_for", "taxation_type", "taxation_year"],
		)
