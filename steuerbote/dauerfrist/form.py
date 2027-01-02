"""Form USt 1 H as ELSTER takes it: the two contexts of the Datenart UStVA for the Dauerfristverlängerung.

Sources are form USt 1 H 2026 of the BMF letter of 29 December 2025 (GZ III C 3 - S 7344/00039/007/036) and the
ERiC documentation 44.3.6.0 (https://download.elster.de/download/eric/eric_44/): the schema UStVA-2026.xsd,
Jahresdokumentation_UStVA_2026.ods, cited as JD, with its sheets "Anmeldungssteuern - Felder",
"Anmeldungssteuern - Regeln" and "Allg. Information" and its rules by Fehlercode, and the
ERiC-Entwicklerhandbuch, cited as HB.

The Datenart UStVA holds form USt 1 H as two contexts next to the Umsatzsteuervoranmeldung, and a filing holds
exactly one of the three (JD 110085099):

- Dauerfristverlaengerung, the Antrag of a company that files quarterly: „Soll eine Dauerfristverlängerung ohne
  Sondervorauszahlung abgegeben werden, ist nur Kz 09 zu füllen. Eine Berichtigung dieser Fallkonstellation
  ist nicht möglich.“ (HB 8.5.1) The schema of 2026 adds Kz 500 with its Begründung.
- Umsatzsteuersondervorauszahlung, the Anmeldung der Sondervorauszahlung of a company that files monthly, which
  is its Antrag as well (§ 48 Absatz 1 Satz 4 UStDV): Kz 38 and the yes fields Kz 10, Kz 26 and Kz 29.

Kz 09 is the Hersteller-ID, which ERiC requires in both contexts (JD 110085045). The XML writer adds it, as it
adds the Steuernummer and the Wirtschafts-Identifikationsnummer of the filer; Ust1H holds what the form itself
says. The fields and rules of a year are data, taken from the JD of that year: the JD of 2025 still had Kz 23 where
2026 has Kz 500. LAYOUTS holds one layout for each year of YEARS in steuerbote/ustva/years.py, and
python -m steuerbote.ustva.yearcheck compares it with the JD and the schema of its year.

2025 comes from form USt 1 H 2025 of the BMF letter of 9 December 2024 (GZ III C 3 - S 7344/19/10001 :006) and
Jahresdokumentation_UStVA_2025.ods and UStVA-2025.xsd of the documentation of ERiC 45.2.6.0: Kz 23, a yes field with
its Begründung in line 12, where 2026 has Kz 500; in the Anmeldung it follows Kz 10. Jahr has the Formatkennzeichen
O, the rules carry the context in their names (Df_Kz23_Begr_Gemeinsam, Svz_Kz23_Hinweis), and there are no hints on a
missing W-IdNr. or on Kz 26. The form keeps Kz 500 as 2026 has it, and the writer files Kz 23 with 1 for any of its
four codes, which are all „weitere oder abweichende Angaben oder Sachverhalte“; the code is not transmitted.

2027 comes provisionally from Jahresdokumentation_UStVA_2027.ods of the documentation of ERiC 45.2.6.0 and its
UStVA-2027.xsd: the fields of 2026 in both contexts, but Kz 09 of five digits alone, without the data of a Berater
that 2026 took after them, and so without the rules Df_Kz09_Laenge and Svz_Kz09_Laenge (110085046) on its length,
and the W-IdNr. with its Unterscheidungsmerkmal, seventeen characters (type W_IdNr_mit_U_Merkmal), which the beta
45.1.5.0 did not have yet. Lines and labels are those of form USt 1 H 2026 until the BMF letter with the form of
2027.
"""

import re
from collections.abc import Mapping as ReadOnlyMapping
from dataclasses import dataclass, replace
from decimal import Decimal
from enum import Enum
from types import MappingProxyType

from steuerbote.elster.charset import CharsetError, describe, transliterate
from steuerbote.ustva.kennzahlen import with_reason
from steuerbote.ustva.period import Rhythm
from steuerbote.ustva.rounding import ZERO, require_decimal, to_full_euros

YES = "1"
BEGRUENDUNG = "_Begruendung"
# The codes of Kz 500, which every return keeps; 2025 files Kz 23 with YES for each of them.
SUPPLEMENTARY_CODES = ("1", "2", "3", "4")
# The JD writes its expressions for Java, whose \Q...\E quotes what Python's re.escape does.
_JAVA_QUOTE = re.compile(r"\\Q(.*?)\\E")

NO_LAYOUT = "Steuerbote does not know form USt 1 H for {0} yet."
NOT_IN_CONTEXT = "The context {0} of form USt 1 H carries no Kennzahl {1}."
SONDERVORAUSZAHLUNG_MISSING = "The Anmeldung der Sondervorauszahlung needs Kennzahl 38, 0 if need be."
NOT_WHOLE_EUROS = "Kennzahl 38 takes whole euros, not {0}."
NEGATIVE = "Kennzahl {0} takes no negative amount: {1}."
TOO_MANY_DIGITS = "Kennzahl {0} has more digits than ELSTER takes: {1}."
OFFSET_WITHOUT_CORRECTION = (
	"Kennzahl 29 is only filed with a corrected Anmeldung der Sondervorauszahlung (Kz 10)."
)
UNKNOWN_CODE = "Kennzahl 500 takes 1, 2, 3 or 4, not {0}."
CODE_WITHOUT_BEGRUENDUNG = "Kennzahl 500 needs a Begründung."
BEGRUENDUNG_WITHOUT_CODE = "A Begründung is only filed with Kennzahl 500."
BEGRUENDUNG_TOO_LONG = "The Begründung of Kennzahl 500 has {0} characters, ELSTER takes at most {1}."
REASON_TOO_LONG = "The Begründung of Kennzahl 23 with the reason of the code in front has {0} characters, ELSTER takes at most {1}."
BEGRUENDUNG_CHARACTERS = "The Begründung of Kennzahl 500 contains characters ELSTER does not take: {0}."
MESSAGES = (
	NO_LAYOUT,
	NOT_IN_CONTEXT,
	SONDERVORAUSZAHLUNG_MISSING,
	NOT_WHOLE_EUROS,
	NEGATIVE,
	TOO_MANY_DIGITS,
	OFFSET_WITHOUT_CORRECTION,
	UNKNOWN_CODE,
	CODE_WITHOUT_BEGRUENDUNG,
	BEGRUENDUNG_WITHOUT_CODE,
	BEGRUENDUNG_TOO_LONG,
	REASON_TOO_LONG,
	BEGRUENDUNG_CHARACTERS,
)


class Context(Enum):
	"""The two contexts of form USt 1 H, named as their elements in the schema."""

	DAUERFRISTVERLAENGERUNG = "Dauerfristverlaengerung"
	UMSATZSTEUERSONDERVORAUSZAHLUNG = "Umsatzsteuersondervorauszahlung"

	@classmethod
	def for_rhythm(cls, rhythm: Rhythm) -> Context:
		"""A monthly filer files the Sondervorauszahlung, a quarterly one the Antrag alone.

		The Sondervorauszahlung is the condition of the Dauerfristverlängerung for a company „der die
		Voranmeldungen monatlich zu übermitteln hat“ (§ 47 Absatz 1 Satz 1 UStDV). Form USt 1 H says to a
		quarterly filer: „Eine Sondervorauszahlung ist nicht zu berechnen und anzumelden.“
		"""
		if Rhythm(rhythm) is Rhythm.MONTHLY:
			return cls.UMSATZSTEUERSONDERVORAUSZAHLUNG
		return cls.DAUERFRISTVERLAENGERUNG

	@property
	def with_sondervorauszahlung(self) -> bool:
		return self is Context.UMSATZSTEUERSONDERVORAUSZAHLUNG


class Format(Enum):
	"""The Formatkennzeichen of the JD (sheet "Allg. Information") that form USt 1 H uses."""

	# „Steuernummer im ELSTER-Steuernummerformat, nur Ziffern erlaubt, genau dreizehn Stellen“
	STEUERNUMMER = "A"
	# „alle Felder, die kein gesondertes Formatkennzeichen enthalten“
	GENERAL = "C"
	# „Listenfeld: Textfeld für das eine Auswahlmöglichkeit aus einer Werteliste vorgegeben wird“
	LIST = "H"
	# „JaFeld mit Wert für Ja 1“
	YES = "J"
	# „optionales Formatkennzeichen für Strings, die nur aus Ziffern bestehen dürfen und für Datum mit Format JJJJ“
	DIGITS = "O"
	# „Zahl ohne Nachkommastellen bzw. GeldbetragOhneCent, Ohne Vorzeichen, Null erlaubt“
	WHOLE_EUROS = "U"


@dataclass(frozen=True, slots=True)
class Field:
	"""A field of a context as the JD describes it, ``line`` being the Vordruckzeile of USt 1 H.

	``regex`` is the column "Format als regulärer Ausdruck" as the JD writes it, matched against the whole
	text, and ``min_length`` and ``max_length`` are its columns of the lengths, None where they are empty.
	"""

	element: str
	label: str
	format: Format
	regex: str
	min_length: int | None
	max_length: int | None
	line: int | None = None

	def accepts(self, text: str) -> bool:
		"""Whether ELSTER takes the text in this field."""
		if self.min_length is not None and len(text) < self.min_length:
			return False
		if self.max_length is not None and len(text) > self.max_length:
			return False
		# Java's \d means the digits 0 to 9 only.
		return re.fullmatch(_python_regex(self.regex), text, re.ASCII) is not None


class Severity(Enum):
	"""The Regelart of a rule in the JD: ERiC refuses a filing that breaks a Fehler and notes a Hinweis."""

	ERROR = "Fehler"
	HINT = "Hinweis"


@dataclass(frozen=True, slots=True)
class Rule:
	"""A rule of the JD by its Fehlercode and name; ``context`` is None for a rule on the whole Steuerfall."""

	code: str
	name: str
	severity: Severity
	context: Context | None = None


@dataclass(frozen=True, slots=True)
class Layout:
	"""Form USt 1 H of one year: the fields of each context in the order of the schema, and the rules."""

	year: int
	fields: ReadOnlyMapping[Context, tuple[Field, ...]]
	rules: tuple[Rule, ...]

	def __post_init__(self) -> None:
		object.__setattr__(self, "fields", MappingProxyType(dict(self.fields)))

	def elements(self, context: Context) -> tuple[str, ...]:
		return tuple(field.element for field in self.fields[context])

	def field(self, context: Context, element: str) -> Field:
		for field in self.fields[context]:
			if field.element == element:
				return field
		raise KeyError(f"{context.value} has no field {element}")

	def rule(self, context: Context | None, name: str) -> Rule:
		for rule in self.rules:
			if rule.context is context and rule.name == name:
				return rule
		raise KeyError(f"{context} has no rule {name}")

	@property
	def supplementary(self) -> str:
		"""The element of the ergänzende Angaben, Kz500 from 2026 and Kz23 in 2025: the one with a Begründung."""
		for field in self.fields[Context.DAUERFRISTVERLAENGERUNG]:
			if field.element.endswith(BEGRUENDUNG):
				return field.element.removesuffix(BEGRUENDUNG)
		raise KeyError(f"form USt 1 H {self.year} has no ergänzende Angaben")

	def rule_of(self, context: Context, field_rule: str) -> Rule:
		"""The rule of the context on a field by the end of its name, which 2025 begins with Df_ or Svz_ and 2026 with
		nothing, such as Kz500_Begr_Gemeinsam or Svz_Kz23_Begr_Gemeinsam."""
		for rule in self.rules:
			if rule.context is context and (rule.name == field_rule or rule.name.endswith(f"_{field_rule}")):
				return rule
		raise KeyError(f"{context} has no rule {field_rule}")


DF = Context.DAUERFRISTVERLAENGERUNG
SVZ = Context.UMSATZSTEUERSONDERVORAUSZAHLUNG

# Both contexts start with these fields (JD sheet "Anmeldungssteuern - Felder").
_FIELDS_OF_THE_FILER_2026 = (
	Field("Jahr", "Jahr", Format.GENERAL, r"\d\d\d\d", None, 4),
	Field("Steuernummer", "Steuernummer", Format.STEUERNUMMER, "([0-9]{4})0[0-9]{8}", 13, 13),
	Field("WIdNr", "Wirtschafts-Identifikationsnummer", Format.GENERAL, "DE[0-9]{9}", 11, 11, line=2),
	Field(
		"Kz09",
		"Hersteller-ID",
		Format.GENERAL,
		r"^(?=.{5,95}$)([0-9]{5})|([0-9]{5}\*.{0,85}\*.{0,85}\*.{0,85}\*.{0,85}\*.{0,85})",
		5,
		95,
		line=6,
	),
)
_SUPPLEMENTARY_FIELDS_2026 = (
	Field("Kz500", "In dieser Steueranmeldung", Format.LIST, r"\Q1\E|\Q2\E|\Q3\E|\Q4\E", None, None, line=12),
	Field(
		"Kz500_Begruendung",
		"Ergänzende Angaben zur Steueranmeldung",
		Format.GENERAL,
		".{1,180}",
		1,
		180,
		line=12,
	),
)
_SONDERVORAUSZAHLUNG_FIELDS_2026 = (
	Field("Kz10", "Berichtigte Anmeldung", Format.YES, "1", None, None, line=7),
	Field(
		"Kz26",
		"Das SEPA-Lastschriftmandat soll ausnahmsweise (z. B. wegen Verrechnungswünschen) für die "
		"Sondervorauszahlung dieses Jahres nicht verwendet werden",
		Format.YES,
		"1",
		None,
		None,
		line=11,
	),
	Field(
		"Kz29",
		"Verrechnung des Erstattungsbetrags erwünscht / Erstattungsbetrag ist abgetreten",
		Format.YES,
		"1",
		None,
		None,
		line=10,
	),
	Field(
		"Kz38",
		"Davon 1/11 = Sondervorauszahlung 2026",
		Format.WHOLE_EUROS,
		r"^(?=.{1,13}$)(?!0\d)\d{1,13}$",
		1,
		13,
		line=9,
	),
)

# Form USt 1 H 2025 words Kz 26 and Kz 38 for its year.
_SONDERVORAUSZAHLUNG_LABELS_2025 = {
	"Kz26": "Das SEPA-Lastschriftmandat wird ausnahmsweise (z. B. wegen Verrechnungswünschen) für die "
	"Sondervorauszahlung dieses Jahres widerrufen",
	"Kz38": "Davon 1/11 = Sondervorauszahlung 2025",
}

# The rules of the JD sheet "Anmeldungssteuern - Regeln" on the two contexts, in its order.
_RULES_2026 = (
	Rule("110085099", "UStVA_Df_oder_Svz", Severity.ERROR),
	Rule("110085046", "Df_Kz09_Laenge", Severity.ERROR),
	Rule("110085046", "Svz_Kz09_Laenge", Severity.ERROR),
	Rule("110085044", "Steuernummer_Pflichtfeld", Severity.ERROR, DF),
	Rule("110085045", "Df_Kz09_Pflichtfeld", Severity.ERROR, DF),
	Rule("110085130", "Df_Jahr_gleich_VZ", Severity.ERROR, DF),
	Rule("110085048", "Df_Jahr_Pflichtfeld", Severity.ERROR, DF),
	Rule("11085154", "WIdNr_Hinweis", Severity.HINT, DF),
	Rule("11085137", "Kz500_Begr_Gemeinsam", Severity.ERROR, DF),
	Rule("110085049", "Kz500_Hinweis", Severity.HINT, DF),
	Rule("110085044", "Steuernummer_Pflichtfeld", Severity.ERROR, SVZ),
	Rule("110085045", "Svz_Kz09_Pflichtfeld", Severity.ERROR, SVZ),
	Rule("110085143", "Svz_Kz38_Pflichtfeld", Severity.ERROR, SVZ),
	Rule("110085131", "Svz_Jahr_gleich_VZ", Severity.ERROR, SVZ),
	Rule("110085048", "Svz_Jahr_Pflichtfeld", Severity.ERROR, SVZ),
	Rule("11085150", "Svz_Kz29_ohne_Kz10", Severity.ERROR, SVZ),
	Rule("11085154", "WIdNr_Hinweis", Severity.HINT, SVZ),
	Rule("11085155", "Kz26_Hinweis", Severity.HINT, SVZ),
	Rule("11085137", "Kz500_Begr_Gemeinsam", Severity.ERROR, SVZ),
	Rule("110085049", "Kz500_Hinweis", Severity.HINT, SVZ),
)

_LAYOUT_2026 = Layout(
	year=2026,
	fields={
		DF: (*_FIELDS_OF_THE_FILER_2026, *_SUPPLEMENTARY_FIELDS_2026),
		SVZ: (*_FIELDS_OF_THE_FILER_2026, *_SONDERVORAUSZAHLUNG_FIELDS_2026, *_SUPPLEMENTARY_FIELDS_2026),
	},
	rules=_RULES_2026,
)

_FIELDS_OF_THE_FILER_2025 = tuple(
	replace(field, format=Format.DIGITS) if field.element == "Jahr" else field
	for field in _FIELDS_OF_THE_FILER_2026
)
_SUPPLEMENTARY_FIELDS_2025 = (
	Field(
		"Kz23",
		"Über die Angaben in der Steueranmeldung hinaus sind weitere oder abweichende Angaben oder Sachverhalte zu "
		"berücksichtigen.",
		Format.YES,
		"1",
		None,
		None,
		line=12,
	),
	replace(_SUPPLEMENTARY_FIELDS_2026[1], element="Kz23_Begruendung"),
)
_SONDERVORAUSZAHLUNG_FIELDS_2025 = tuple(
	replace(field, label=_SONDERVORAUSZAHLUNG_LABELS_2025[field.element])
	if field.element in _SONDERVORAUSZAHLUNG_LABELS_2025
	else field
	for field in _SONDERVORAUSZAHLUNG_FIELDS_2026
)
_RULES_2025 = (
	Rule("110085099", "UStVA_Df_oder_Svz", Severity.ERROR),
	Rule("110085046", "Df_Kz09_Laenge", Severity.ERROR),
	Rule("110085046", "Svz_Kz09_Laenge", Severity.ERROR),
	Rule("110085044", "Steuernummer_Pflichtfeld", Severity.ERROR, DF),
	Rule("110085045", "Df_Kz09_Pflichtfeld", Severity.ERROR, DF),
	Rule("110085130", "Df_Jahr_gleich_VZ", Severity.ERROR, DF),
	Rule("110085048", "Df_Jahr_Pflichtfeld", Severity.ERROR, DF),
	Rule("11085137", "Df_Kz23_Begr_Gemeinsam", Severity.ERROR, DF),
	Rule("110085049", "Df_Kz23_Hinweis", Severity.HINT, DF),
	Rule("110085044", "Steuernummer_Pflichtfeld", Severity.ERROR, SVZ),
	Rule("110085045", "Svz_Kz09_Pflichtfeld", Severity.ERROR, SVZ),
	Rule("110085143", "Svz_Kz38_Pflichtfeld", Severity.ERROR, SVZ),
	Rule("110085131", "Svz_Jahr_gleich_VZ", Severity.ERROR, SVZ),
	Rule("110085048", "Svz_Jahr_Pflichtfeld", Severity.ERROR, SVZ),
	Rule("11085137", "Svz_Kz23_Begr_Gemeinsam", Severity.ERROR, SVZ),
	Rule("110085049", "Svz_Kz23_Hinweis", Severity.HINT, SVZ),
	Rule("11085150", "Svz_Kz29_ohne_Kz10", Severity.ERROR, SVZ),
)

_LAYOUT_2025 = Layout(
	year=2025,
	fields={
		DF: (*_FIELDS_OF_THE_FILER_2025, *_SUPPLEMENTARY_FIELDS_2025),
		SVZ: (
			*_FIELDS_OF_THE_FILER_2025,
			_SONDERVORAUSZAHLUNG_FIELDS_2025[0],
			*_SUPPLEMENTARY_FIELDS_2025,
			*_SONDERVORAUSZAHLUNG_FIELDS_2025[1:],
		),
	},
	rules=_RULES_2025,
)

_HERSTELLER_ID_2027 = Field("Kz09", "Hersteller-ID", Format.GENERAL, r"^(?=.{5,5}$)[0-9]+", 5, 5, line=6)
_WID_NR_2027 = Field(
	"WIdNr",
	"Wirtschafts-Identifikationsnummer",
	Format.GENERAL,
	"DE[0-9]{9}-(0000[1-9]|000[1-9][0-9]|00[1-9][0-9]{2}|0[1-9][0-9]{3}|[1-9][0-9]{4})",
	17,
	17,
	line=2,
)
_FIELDS_OF_THE_FILER_2027 = tuple(
	{"Kz09": _HERSTELLER_ID_2027, "WIdNr": _WID_NR_2027}.get(field.element, field)
	for field in _FIELDS_OF_THE_FILER_2026
)
_SONDERVORAUSZAHLUNG_FIELDS_2027 = tuple(
	replace(field, label="Davon 1/11 = Sondervorauszahlung 2027") if field.element == "Kz38" else field
	for field in _SONDERVORAUSZAHLUNG_FIELDS_2026
)
_RULES_2027 = tuple(rule for rule in _RULES_2026 if rule.name not in ("Df_Kz09_Laenge", "Svz_Kz09_Laenge"))

_LAYOUT_2027 = Layout(
	year=2027,
	fields={
		DF: (*_FIELDS_OF_THE_FILER_2027, *_SUPPLEMENTARY_FIELDS_2026),
		SVZ: (*_FIELDS_OF_THE_FILER_2027, *_SONDERVORAUSZAHLUNG_FIELDS_2027, *_SUPPLEMENTARY_FIELDS_2026),
	},
	rules=_RULES_2027,
)

# Each layout under the year it names, so that a year cannot carry the layout of another.
LAYOUTS: MappingProxyType[int, Layout] = MappingProxyType(
	{layout.year: layout for layout in (_LAYOUT_2025, _LAYOUT_2026, _LAYOUT_2027)}
)
LATEST_YEAR = max(LAYOUTS)


class FormError(ValueError):
	"""Form USt 1 H cannot be filed as it is.

	``template`` and ``values`` make the message, so that a caller can translate the template before formatting
	it; ``rule`` is the rule of the JD that the form breaks, if the error is one.
	"""

	def __init__(self, template: str, *values: object, rule: Rule | None = None) -> None:
		super().__init__(template.format(*values))
		self.template = template
		self.values = values
		self.rule = rule


def layout_for(year: int) -> Layout:
	"""The layout of the form of ``year``.

	ELSTER takes form USt 1 H only in the schema of its own year (JD 110085130 and 110085131).
	"""
	if not isinstance(year, int) or isinstance(year, bool):
		raise TypeError(f"year must be an int, not {type(year).__name__}")
	try:
		return LAYOUTS[year]
	except KeyError:
		raise FormError(NO_LAYOUT, year) from None


@dataclass(frozen=True, slots=True)
class Ust1H:
	"""One form USt 1 H as filed: the Antrag of a quarterly filer or the Anmeldung of a monthly one.

	``sondervorauszahlung`` is Kz 38 in whole euros, which the Anmeldung needs, 0 if need be (JD 110085143).
	``corrected``, ``no_sepa_mandate`` and ``offset_requested`` are the yes fields Kz 10, Kz 26 and Kz 29; Kz 29
	goes only with Kz 10 (JD 11085150). The Antrag alone carries none of these four. ``supplementary_code`` and
	``begruendung`` are Kz 500 and its Begründung, which both contexts take and which go together (JD
	11085137); the Begründung is kept on one line without blanks at either end, and an empty key or Begründung
	counts as none.
	"""

	year: int
	context: Context
	sondervorauszahlung: Decimal | None = None
	corrected: bool = False
	no_sepa_mandate: bool = False
	offset_requested: bool = False
	supplementary_code: str | None = None
	begruendung: str | None = None

	def __post_init__(self) -> None:
		layout = layout_for(self.year)
		context = Context(self.context)
		object.__setattr__(self, "context", context)
		for name in ("corrected", "no_sepa_mandate", "offset_requested"):
			if not isinstance(getattr(self, name), bool):
				raise TypeError(f"{name} must be a bool, not {type(getattr(self, name)).__name__}")
		elements = layout.elements(context)
		for element, given in (
			("Kz10", self.corrected),
			("Kz26", self.no_sepa_mandate),
			("Kz29", self.offset_requested),
			("Kz38", self.sondervorauszahlung is not None),
		):
			if given and element not in elements:
				raise FormError(NOT_IN_CONTEXT, context.value, element.removeprefix("Kz"))
		if "Kz38" in elements:
			object.__setattr__(self, "sondervorauszahlung", _kz38(layout, context, self.sondervorauszahlung))
		if self.offset_requested and not self.corrected:
			raise FormError(OFFSET_WITHOUT_CORRECTION, rule=layout.rule(context, "Svz_Kz29_ohne_Kz10"))
		code, begruendung = _supplementary(layout, context, self.supplementary_code, self.begruendung)
		object.__setattr__(self, "supplementary_code", code)
		object.__setattr__(self, "begruendung", begruendung)

	def texts(self) -> dict[str, str]:
		"""What the form fills itself, by element and as ELSTER takes it, in the order of the schema.

		Steuernummer, WIdNr and Kz 09 come from the filer and the Hersteller-ID; the XML writer adds them.
		"""
		layout = layout_for(self.year)
		supplementary = layout.supplementary
		values = {
			"Jahr": str(self.year),
			"Kz10": YES if self.corrected else None,
			"Kz26": YES if self.no_sepa_mandate else None,
			"Kz29": YES if self.offset_requested else None,
			"Kz38": None if self.sondervorauszahlung is None else format(self.sondervorauszahlung, "f"),
			supplementary: _supplementary_text(supplementary, self.supplementary_code),
			supplementary + BEGRUENDUNG: _supplementary_begruendung(
				supplementary, self.supplementary_code, self.begruendung
			),
		}
		elements = layout.elements(self.context)
		return {element: text for element in elements if (text := values.get(element)) is not None}

	@property
	def hints(self) -> tuple[Rule, ...]:
		"""The rules of kind Hinweis that the form sets off in ERiC.

		The hint on a missing Wirtschafts-Identifikationsnummer (JD 11085154) depends on the filer.
		"""
		layout = layout_for(self.year)
		triggered = {
			"Kz26_Hinweis": self.no_sepa_mandate,
			f"{layout.supplementary}_Hinweis": self.supplementary_code is not None,
		}
		return tuple(
			rule
			for rule in layout.rules
			if rule.context is self.context
			and any(
				(rule.name == name or rule.name.endswith(f"_{name}")) and given
				for name, given in triggered.items()
			)
		)


def _kz38(layout: Layout, context: Context, amount: Decimal | None) -> Decimal:
	if amount is None:
		raise FormError(SONDERVORAUSZAHLUNG_MISSING, rule=layout.rule(context, "Svz_Kz38_Pflichtfeld"))
	if not require_decimal(amount).is_finite():
		raise ValueError(f"Kennzahl 38 is not an amount: {amount}")
	euros = to_full_euros(amount)
	if euros != amount:
		raise FormError(NOT_WHOLE_EUROS, format(amount, "f"))
	if euros < ZERO:
		raise FormError(NEGATIVE, "38", format(euros, "f"))
	if not layout.field(context, "Kz38").accepts(format(euros, "f")):
		raise FormError(TOO_MANY_DIGITS, "38", format(euros, "f"))
	return euros


def _supplementary(
	layout: Layout, context: Context, code: str | None, begruendung: str | None
) -> tuple[str | None, str | None]:
	key = _text(code, "Kennzahl 500") or None
	text = " ".join(_text(begruendung, "The Begründung of Kennzahl 500").split()) or None
	supplementary = layout.supplementary
	together = layout.rule_of(context, f"{supplementary}_Begr_Gemeinsam")
	if key is None:
		if text is not None:
			raise FormError(BEGRUENDUNG_WITHOUT_CODE, rule=together)
		return None, None
	if key not in SUPPLEMENTARY_CODES or not layout.field(context, supplementary).accepts(
		_supplementary_text(supplementary, key)
	):
		raise FormError(UNKNOWN_CODE, key)
	if text is None:
		raise FormError(CODE_WITHOUT_BEGRUENDUNG, rule=together)
	field = layout.field(context, supplementary + BEGRUENDUNG)
	try:
		# Counted as the XML writes it (ustva_xml.elster_text): transliterated into the character set of ELSTER.
		filed = " ".join(transliterate(_supplementary_begruendung(supplementary, key, text)).split())
	except CharsetError as error:
		raise FormError(BEGRUENDUNG_CHARACTERS, ", ".join(describe(c) for c in error.characters)) from None
	if not field.accepts(filed):
		too_long = BEGRUENDUNG_TOO_LONG if supplementary == "Kz500" else REASON_TOO_LONG
		raise FormError(too_long, len(filed), field.max_length)
	return key, text


def _supplementary_begruendung(element: str, code: str | None, begruendung: str | None) -> str | None:
	"""The Begründung as filed: as entered for Kz 500, with the reason of the code in front for Kz 23 of 2025."""
	if begruendung is None or code is None or element == "Kz500":
		return begruendung
	return with_reason(code, begruendung)


def _supplementary_text(element: str, code: str | None) -> str | None:
	"""What the element of the ergänzende Angaben takes for the code of Kz 500: the code itself, or 1 for Kz 23 of 2025."""
	if code is None or element == "Kz500":
		return code
	return YES


def _text(value: str | None, name: str) -> str:
	if value is None:
		return ""
	if not isinstance(value, str):
		raise TypeError(f"{name} must be text, not {type(value).__name__}")
	return value


def _python_regex(regex: str) -> str:
	return _JAVA_QUOTE.sub(lambda match: re.escape(match.group(1)), regex)
