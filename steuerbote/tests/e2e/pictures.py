"""The pictures of the printouts: a page of a PDF of the site as a PNG in grey, as it comes out of the printer.

pdftoppm of Poppler renders the page, which the job of the CI installs before the browser tests. The module imports
neither pytest nor Playwright, see conftest.py.
"""

import shutil
import subprocess
from pathlib import Path

# An A4 page 1240 pixels wide, which stays readable when the documentation shows it at about 900.
RESOLUTION_DPI = 150


def picture_of_page(pdf: bytes, path: Path, page: int) -> None:
	"""Save the page of the PDF, counted from 1, as the PNG at path."""
	if path.suffix != ".png":
		raise ValueError(f"{path} is not a PNG")
	subprocess.run(  # noqa: S603 - Poppler on a PDF of the site
		[
			shutil.which("pdftoppm") or "pdftoppm",
			"-png",
			"-gray",
			"-r",
			str(RESOLUTION_DPI),
			"-f",
			str(page),
			"-l",
			str(page),
			"-singlefile",
			"-",
			str(path.with_suffix("")),
		],
		input=pdf,
		capture_output=True,
		check=True,
	)
	if not path.is_file():
		raise FileNotFoundError(f"pdftoppm wrote no {path}")
