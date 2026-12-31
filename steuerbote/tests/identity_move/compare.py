"""Compare the captures before and after the move of the identity (capture.py):

	python -m steuerbote.tests.identity_move.compare <before.json> <after.json>

A document built before must give the same envelope header (apart from the version of the product, which a release
changes) and Nutzdaten after, one that failed before must fail after
with the same error and message; a fresh Berechnen of each draft must give the same status and codes of hints and
findings, and the check before a transmission the same outcome; the data of each Jahresabschluss and the deadline of
each draft VAT Return must be equal. The facts of the companies are not compared here: verify.py checks them against
values written down there. One company is meant to change: the one that never stated its Kleinunternehmer status
(REFUSED), whose regime is unknown after the move. A fresh Berechnen of its draft must name the code of REFUSED after
the move and not before, and its other parts are not compared; without a draft of it the comparison proves nothing
of that and fails. The year 2025 has a catalogue of Kennzahlen now and had none in 0.16.3, so the hint on the comparison
with it changes from NO_CATALOGUE to MAPPING_UNFIT where the mapping names a Kennzahl the form of 2025 lacks; every
other code must stay. Each difference is named by its document and key, never by its values, which hold
Steuernummern. The exit code is 1 on a difference or when nothing was built before, which would prove nothing.
"""

import json
import sys
from pathlib import Path

SECTIONS = ("documents", "calculations", "deadlines")
NO_CATALOGUE = "KEIN-KATALOG"
MAPPING_UNFIT = "ZUORDNUNG-JAHRGANG"
REFUSED = {"Steuerbote E2E Ohne Status GmbH": "BESTEUERUNG-UNBEKANNT"}


def _codes(entry: dict) -> set[str]:
	codes = entry.get("codes") or {}
	return {code for value in codes.values() if isinstance(value, list) for code in value}


def _same_but_the_catalogue_of_2025(old: object, new: object) -> bool:
	"""Whether the codes of a draft differ only in the hint on the comparison with 2025, one for one."""
	if not isinstance(old, dict) or not isinstance(new, dict) or old.keys() != new.keys():
		return False
	return all(
		new[key] == value
		or (
			isinstance(value, list)
			and isinstance(new[key], list)
			and sorted(MAPPING_UNFIT if code == NO_CATALOGUE else code for code in value) == sorted(new[key])
		)
		for key, value in old.items()
	)


def differences(before: dict, after: dict, require_refused: bool = False) -> tuple[list[str], int]:
	found, built = [], 0
	companies = {**before.get("companies_of", {}), **after.get("companies_of", {})}
	refused_drafts = set()
	for section in SECTIONS:
		old, new = before.get(section, {}), after.get(section, {})
		for key in sorted(set(old) | set(new)):
			name = f"{section}/{key}"
			code = REFUSED.get(companies.get(key, ""))
			if code is not None:
				if section == "calculations":
					refused_drafts.add(companies[key])
					if code in _codes(old.get(key, {})) or code not in _codes(new.get(key, {})):
						found.append(f"{name}: refusal {code} missing after the move")
				continue
			if key not in new or key not in old:
				found.append(f"{name}: only {'before' if key in old else 'after'}")
				continue
			parts = old[key] if section != "deadlines" else {"value": old[key]}
			changed = new[key] if section != "deadlines" else {"value": new[key]}
			if "error" in parts or "error" in changed:
				if parts.get("error") != changed.get("error"):
					found.append(f"{name}: built {'after' if 'error' in parts else 'before'} only")
				elif parts.get("message") != changed.get("message"):
					found.append(f"{name}: message")
				continue
			for part in sorted(set(parts) | set(changed)):
				old_part, new_part = parts.get(part), changed.get(part)
				if part == "header" and isinstance(old_part, dict) and isinstance(new_part, dict):
					old_part, new_part = (
						{key: value for key, value in header.items() if key != "produkt_version"}
						for header in (old_part, new_part)
					)
				if isinstance(old_part, dict) and "error" in old_part:
					if not isinstance(new_part, dict) or new_part.get("error") != old_part["error"]:
						found.append(f"{name}: {part} built after only")
					elif new_part.get("message") != old_part.get("message"):
						found.append(f"{name}: {part} message")
				elif old_part != new_part and not (
					part == "codes" and _same_but_the_catalogue_of_2025(old_part, new_part)
				):
					found.append(f"{name}: {part}")
				elif section == "documents":
					built += 1
	if require_refused:
		found += [f"calculations: no draft of {company}" for company in sorted(set(REFUSED) - refused_drafts)]
	return found, built


def main(arguments: list[str]) -> int:
	before, after = (json.loads(Path(path).read_text(encoding="utf-8")) for path in arguments)
	found, built = differences(before, after, require_refused=True)
	sys.stdout.writelines(f"differs: {line}\n" for line in found)
	sys.stdout.write(f"{built} parts of documents equal, {len(found)} differences\n")
	return 1 if found or not built else 0


if __name__ == "__main__":
	sys.exit(main(sys.argv[1:]))
