"""Checks of a printout as PDF, on the words and their boxes that `pdftotext -bbox` of Poppler reads from each page.

A print format can look right in the preview of the browser and still break badly on paper: a heading alone at the
foot of a page, a code that runs into the message beside it, an amount cut off at the edge, a last page with one line.
These checks find what can be found without eyes, on the PDF that wkhtmltopdf made. The module imports no Frappe; the
proof in CI (print_proof.py) renders the printouts and hands their words to it.
"""

import html
import itertools
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser

# 1 mm in PDF points.
MM = 72 / 25.4
# Words whose baselines differ by less than this many points stand on the same line.
SAME_LINE = 2.0
# Two words on a line may touch; overlapping by more than this many points, one is printed over the other.
OVERPRINT = 0.8
# How far a word may reach into the margin before it counts as cut off or bleeding, in points.
BLEED = 1.0
# How far apart the same line may stand in the printouts of the two generators, in points.
SAME_PLACE = 1 * MM

# The headings of the print formats, none of which may end a page.
HEADINGS = (
	"Befunde",
	"Berechnung",
	"Anmerkungen",
	"Bemerkungen",
	"Abgabe",
	"Offene Punkte",
	"Bilanz",
	"Kontennachweis",
	"Überleitungsrechnung",
	"Anlagenspiegel (brutto)",
	"Steuerlicher Betriebsvermögensvergleich",
	"Gewinn- und Verlustrechnung (Gesamtkostenverfahren)",
	"Korrekturen gegenüber dem Hauptbuch",
	"Korrekturen und Zeilen von Hand",
	"Vorauszahlungssoll und Abschlusszahlung",
	"Abgleich je Voranmeldungszeitraum",
	"Abgleich je Kennzahl",
	"Vordruck USt 1 H",
	"Grundlage von Hand",
	"Ergebnisverwendung",
	"Angaben unter der Bilanz",
	"Anhang",
	"Feststellung und Unterzeichnung",
	"Upload zum Unternehmensregister",
)

PAGE = re.compile(r'<page width="([\d.]+)" height="([\d.]+)">(.*?)</page>', re.DOTALL)
WORD = re.compile(
	r'<word xMin="([\d.]+)" yMin="([\d.]+)" xMax="([\d.]+)" yMax="([\d.]+)">(.*?)</word>', re.DOTALL
)


@dataclass(frozen=True)
class Word:
	x0: float
	y0: float
	x1: float
	y1: float
	text: str


@dataclass(frozen=True)
class Page:
	width: float
	height: float
	words: tuple[Word, ...]


@dataclass(frozen=True)
class Margins:
	"""The margins of the body of a page in millimetres; the running head and foot stand in top and bottom."""

	top: float
	bottom: float
	left: float
	right: float


@dataclass(frozen=True)
class Expectations:
	"""What a printout must hold: its pages, the texts on every page, the headings that must not end a page, the
	pairs of texts that must stand on the same page, the least number of lines of the body of a last page, texts it
	must hold somewhere, such as one in the language it is printed in, and texts it must not hold anywhere; the words
	of its HTML (words_of), where it is known, which every word on its pages must be or be a part of."""

	pages: tuple[int, int]
	on_every_page: tuple[str, ...] = ()
	headings: tuple[str, ...] = ()
	together: tuple[tuple[str, str], ...] = ()
	last_page_lines: int = 4
	somewhere: tuple[str, ...] = ()
	nowhere: tuple[str, ...] = ()
	margins: Margins = field(default_factory=lambda: Margins(top=28, bottom=18, left=20, right=15))
	words: frozenset[str] = frozenset()


def read_bbox(xhtml: str) -> list[Page]:
	"""The pages of the output of `pdftotext -bbox` with their words in reading order."""
	pages = []
	for width, height, content in PAGE.findall(xhtml):
		words = tuple(
			Word(float(x0), float(y0), float(x1), float(y1), html.unescape(text).strip())
			for x0, y0, x1, y1, text in WORD.findall(content)
		)
		pages.append(Page(float(width), float(height), words))
	return pages


def lines(words) -> list[list[Word]]:
	"""The words grouped into lines by their baseline, top to bottom, each line left to right."""
	result: list[list[Word]] = []
	for word in sorted(words, key=lambda word: (word.y1, word.x0)):
		if result and abs(result[-1][0].y1 - word.y1) < SAME_LINE:
			result[-1].append(word)
		else:
			result.append([word])
	return [sorted(line, key=lambda word: word.x0) for line in result]


def text_of(line) -> str:
	return " ".join(word.text for word in line)


def body(page: Page, margins: Margins) -> list[Word]:
	"""The words between the running head and the running foot."""
	top, bottom = margins.top * MM, page.height - margins.bottom * MM
	return [word for word in page.words if word.y0 >= top - BLEED and word.y1 <= bottom + BLEED]


def page_text(page: Page) -> str:
	return " ".join(text_of(line) for line in lines(page.words))


def page_count(pages, low: int, high: int) -> list[str]:
	if low <= len(pages) <= high:
		return []
	return [f"{len(pages)} Seiten statt {low} bis {high}"]


def page_numbers(pages) -> list[str]:
	"""Each page names itself as „Seite n von N“."""
	total = len(pages)
	return [
		f"Seite {number}: keine Seitenzahl „Seite {number} von {total}“"
		for number, page in enumerate(pages, start=1)
		if f"Seite {number} von {total}" not in page_text(page)
	]


def on_every_page(pages, texts) -> list[str]:
	return [
		f"Seite {number}: „{text}“ fehlt"
		for number, page in enumerate(pages, start=1)
		for text in texts
		if " ".join(text.split()) not in page_text(page)
	]


def bleed(pages, margins: Margins) -> list[str]:
	"""No word starts left of the left margin or ends right of the right margin, where the paper or a printer cuts it."""
	problems = []
	for number, page in enumerate(pages, start=1):
		left, right = margins.left * MM - BLEED, page.width - margins.right * MM + BLEED
		problems += [
			f"Seite {number}: „{word.text}“ läuft über den Rand"
			for word in page.words
			if word.x0 < left or word.x1 > right
		]
	return problems


def overprint(pages) -> list[str]:
	"""No word on a line overlaps the next one, as a code that runs into the message beside it does."""
	problems = []
	for number, page in enumerate(pages, start=1):
		for line in lines(page.words):
			problems += [
				f"Seite {number}: „{first.text}“ und „{second.text}“ überdecken sich"
				for first, second in itertools.pairwise(line)
				if second.x0 < first.x1 - OVERPRINT
			]
	return problems


def last_page(pages, margins: Margins, least: int) -> list[str]:
	"""A printout of more than one page does not end on a page with almost nothing on it."""
	if len(pages) < 2:
		return []
	count = len(lines(body(pages[-1], margins)))
	return [] if count >= least else [f"letzte Seite mit nur {count} Zeilen"]


def lonely_headings(pages, margins: Margins, headings) -> list[str]:
	"""No page but the last ends with a heading whose table or text begins on the next page."""
	problems = []
	for number, page in enumerate(pages[:-1], start=1):
		page_lines = lines(body(page, margins))
		if page_lines and text_of(page_lines[-1]) in headings:
			problems.append(f"Seite {number}: Überschrift „{text_of(page_lines[-1])}“ allein am Seitenende")
	return problems


def foot_fragments(pages, margins: Margins) -> list[str]:
	"""Nothing stands between the content and the line of the running foot, such as the dots of an Ü that Chromium
	paints there from the first line of the next page."""
	problems = []
	for number, page in enumerate(pages, start=1):
		bottom = page.height - margins.bottom * MM
		below = [word for word in page.words if word.y1 > bottom + BLEED]
		foot = [word for word in below if word.text == "Seite"]
		problems += [
			f"Seite {number}: „{word.text}“ unter dem Inhalt über dem Fuß"
			for word in below
			if foot and word.y1 < min(line.y1 for line in foot) - SAME_LINE
		]
	return problems


def lonely_table_heads(pages, margins: Margins) -> list[str]:
	"""No page ends with the head of a table whose rows begin on the next page, which opens with the same lines."""
	problems = []
	for number, (page, following) in enumerate(itertools.pairwise(pages), start=1):
		ending = [text_of(line) for line in lines(body(page, margins))]
		opening = [text_of(line) for line in lines(body(following, margins))][:2]
		if ending and (ending[-1:] == opening[:1] or (len(ending) > 1 and ending[-2:] == opening)):
			problems.append(f"Seite {number}: Kopf der Tabelle „{ending[-1]}“ allein am Seitenende")
	return problems


def first_page_of(pages, text: str) -> int | None:
	wanted = " ".join(text.split())
	for number, page in enumerate(pages, start=1):
		if wanted in page_text(page):
			return number
	return None


def together(pages, pairs) -> list[str]:
	"""Each pair of texts, such as a heading and the total of its block, stands on the same page."""
	problems = []
	for first, second in pairs:
		one, other = first_page_of(pages, first), first_page_of(pages, second)
		if one is None or other is None:
			problems.append(f"„{first}“ oder „{second}“ fehlt")
		elif one != other:
			problems.append(f"„{first}“ auf Seite {one}, „{second}“ auf Seite {other}")
	return problems


def somewhere(pages, texts) -> list[str]:
	"""Each text stands on some page, such as a text in the language the printout is meant to be in."""
	return [f"„{text}“ fehlt im Ausdruck" for text in texts if first_page_of(pages, text) is None]


def nowhere(pages, texts) -> list[str]:
	"""No text stands on any page as whole words, such as a word of the source language a missing translation falls
	back to."""
	return [
		f"Seite {number}: „{text}“ im Ausdruck"
		for text in texts
		for number, page in enumerate(pages, start=1)
		if f" {' '.join(text.split())} " in f" {page_text(page)} "
	]


def foot_in_margin(pages, margins: Margins) -> list[str]:
	"""The running foot with „Seite n von N“ stands in the bottom margin, where the stylesheet puts it; a generator
	that adds the margin of the page to the foot instead moves it, and the head with it, into the body."""
	problems = []
	total = len(pages)
	for number, page in enumerate(pages, start=1):
		bottom = page.height - margins.bottom * MM
		foot = [line for line in lines(page.words) if f"Seite {number} von {total}" in text_of(line)]
		if foot and min(word.y0 for word in foot[-1]) < bottom - BLEED:
			problems.append(
				f"Seite {number}: Fuß bei {_mm(min(word.y0 for word in foot[-1]))} über dem unteren Rand "
				f"bei {_mm(bottom)}"
			)
	return problems


# Where a line may break inside a word of the HTML: after a hyphen or a slash, at a soft hyphen, which prints a
# hyphen there, and at a <wbr>.
SOFT_HYPHEN = "\xad"
BREAK_HERE = "\x00"
BREAKS_AFTER = "-/\u2010\u2011\u2013"
# What the generators print for a soft hyphen at the end of a line, and the zero-width space wkhtmltopdf puts before
# it, which pdftotext reads with the word.
PRINTED_HYPHENS = str.maketrans({"\u2010": "-", "\u2011": "-", "\xad": None, "\u200b": None})
# The elements whose text is no word of the page, and those that stand inside a word without breaking it.
UNPRINTED = {"style", "script", "title"}
INLINE = {"a", "abbr", "b", "code", "em", "i", "small", "span", "strong", "sub", "sup", "u"}


class _Text(HTMLParser):
	"""The text of an HTML page: a space for every element that ends a word, BREAK_HERE for a <wbr>."""

	def __init__(self):
		super().__init__(convert_charrefs=True)
		self.parts: list[str] = []
		self.skipped = 0

	def handle_starttag(self, tag, attrs):
		if tag in UNPRINTED:
			self.skipped += 1
		self.parts.append(BREAK_HERE if tag == "wbr" else "" if tag in INLINE else " ")

	def handle_endtag(self, tag):
		if tag in UNPRINTED:
			self.skipped = max(self.skipped - 1, 0)
		self.parts.append("" if tag in INLINE or tag == "wbr" else " ")

	def handle_data(self, data):
		if not self.skipped:
			self.parts.append(data)


def _pieces(token: str) -> list[tuple[str, bool]]:
	"""The parts of a word between the places a line may break it, each with whether it ends at a soft hyphen."""
	pieces, current = [], ""
	for char in token:
		if char in (SOFT_HYPHEN, BREAK_HERE):
			pieces.append((current, char == SOFT_HYPHEN))
			current = ""
		else:
			current += char
			if char in BREAKS_AFTER:
				pieces.append((current, False))
				current = ""
	pieces.append((current, False))
	return [(text, soft) for text, soft in pieces if text]


def words_of(page_html: str) -> frozenset[str]:
	"""Every word of the HTML of a printout and every part of it that a line may end or begin with."""
	parser = _Text()
	parser.feed(page_html)
	parser.close()
	words = set()
	for token in "".join(parser.parts).split():
		pieces = _pieces(token)
		for start in range(len(pieces)):
			for end in range(start, len(pieces)):
				text = "".join(text for text, _soft in pieces[start : end + 1])
				words.add(text)
				if pieces[end][1] and end < len(pieces) - 1:
					words.add(text + "-")
	return frozenset(words)


def broken_words(pages, words: frozenset[str]) -> list[str]:
	"""No word on a page is anything but a word of the HTML or a part of one where a line may break it: a column head
	broken into „Kont“ and „o“, or a code broken where it has no hyphen, prints parts that are no words. Numbers,
	page numbers and the time of the printout are left alone."""
	problems = []
	for number, page in enumerate(pages, start=1):
		for word in page.words:
			text = word.text.translate(PRINTED_HYPHENS)
			if any(char.isalpha() for char in text) and text not in words:
				problems.append(f"Seite {number}: „{text}“ ist ein Wort, das ohne Trennstrich bricht")
	return problems


@dataclass(frozen=True)
class Frame:
	"""Where on a page the running head ends, the content begins and the running foot begins, in points from the top
	edge; None where the page has nothing there."""

	head: float | None
	first: float | None
	foot: float | None


def frame(page: Page, margins: Margins) -> Frame:
	top, bottom = margins.top * MM, page.height - margins.bottom * MM
	return Frame(
		head=max((word.y1 for word in page.words if word.y1 < top - BLEED), default=None),
		first=min((word.y0 for word in body(page, margins)), default=None),
		foot=min((word.y0 for word in page.words if word.y0 > bottom + BLEED), default=None),
	)


def _mm(points: float | None) -> str:
	return "keins" if points is None else f"{points / MM:.1f} mm".replace(".", ",")


def alike(wkhtmltopdf, chromium, margins: Margins) -> list[str]:
	"""The printout of one document with both generators: the same number of pages, the head and the foot of each
	page and the first line of the first page at the same place, so that it does not matter which generator a site
	prints with. A later page begins with the row its break leaves, which the two may choose differently."""
	if len(wkhtmltopdf) != len(chromium):
		return [f"wkhtmltopdf {len(wkhtmltopdf)} Seiten, Chromium {len(chromium)} Seiten"]
	problems = []
	for number, (one, other) in enumerate(zip(wkhtmltopdf, chromium, strict=True), start=1):
		first, second = frame(one, margins), frame(other, margins)
		for label, here, there in (
			("Ende des Kopfs", first.head, second.head),
			("erste Zeile", first.first if number == 1 else None, second.first if number == 1 else None),
			("Fuß", first.foot, second.foot),
		):
			if (here is None) != (there is None) or (
				here is not None and there is not None and abs(here - there) > SAME_PLACE
			):
				problems.append(
					f"Seite {number}: {label} mit wkhtmltopdf {_mm(here)}, mit Chromium {_mm(there)}"
				)
	return problems


def check(pages, expected: Expectations) -> list[str]:
	"""Every problem of a printout, empty when it is clean."""
	margins = expected.margins
	return [
		*page_count(pages, *expected.pages),
		*page_numbers(pages),
		*on_every_page(pages, expected.on_every_page),
		*bleed(pages, margins),
		*overprint(pages),
		*last_page(pages, margins, expected.last_page_lines),
		*lonely_headings(pages, margins, expected.headings),
		*lonely_table_heads(pages, margins),
		*foot_fragments(pages, margins),
		*foot_in_margin(pages, margins),
		*(broken_words(pages, expected.words) if expected.words else ()),
		*together(pages, expected.together),
		*somewhere(pages, expected.somewhere),
		*nowhere(pages, expected.nowhere),
	]
