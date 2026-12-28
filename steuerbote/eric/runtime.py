"""The ERiC runtime an operator installs: one directory per version, described by a manifest.

ERiC comes per platform as a signed JAR file, a ZIP archive, from the ELSTER developer area after login
and acceptance of the licence (ERiC-Entwicklerhandbuch 44.3.6.0, Kap. 3 and 3.1; ERiC-Tutorial, Kap. 2.5).
Unpacked, it holds ERiC-<version>/<os>/ with the libraries in lib and the plugins below it (Kap. 3.1.4,
Tabellen 3-2 and 3-3; the include path C:\\Eric\\ERiC-<version>\\Windows-x86\\include in Kap. 4.3), so
Linux-x86_64/lib is all steuerbote needs. Steuerbote never downloads ERiC: the operator provides the
archive and its SHA-256, and the checksum is verified before anything is unpacked. The handbook names jarsigner
to check the signature of the JAR (Kap. 3.1) but no certificate it has to carry, so the operator checks the
signature before naming the archive and its SHA-256.

Each version gets a directory of its own, because libraries of different packages must not be mixed
(Kap. 3.1.6.2), with its manifest steuerbote-runtime.json: the hashes of archive and files, the years of
its UStVA plugins, whether it is a beta and the product version of each library as EricVersion() reports it
when the probe loads the runtime. Those versions can differ from the version of the release (Kap. 4.3, the
example of ERiC-37.1.3.0), and the Mindestversion is set per library (Kap. 5.4.2, steuerbote.eric.releases).
EricVersion of ERiC 44.3.6.0 names every library but gives the product version only of those ERiC loaded, so
the manifest also records the product version of every library as the Versionsinformationen of the package list
it (Kap. 4.3, footnote 21), once steuerbote.eric.releases has read them; that rewrites the manifest in one step.
A version directory appears only complete, by renaming it into place, and a run takes it only while its files
are those of the manifest. The plugin commonData is
always required (Kap. 3.1.6.1), and EricInitialisiere searches the library directory for plugins
recursively (Kap. 4.1.1). Each Datenart has its plugin (steuerbote.eric.datenart,
from Datenartversionmatrix.ods): the UStVA of a year checkUStVA_<Jahr>, as the year table
steuerbote/ustva/years.py names it, the Zusammenfassende Meldung checkZMDO for every year, the Erklärungen of a year
checkUSt_<Jahr>, checkKSt_<Jahr> and checkGewSt_<Jahr>, the E-Bilanz checkBilanz_<major>_<minor> of its taxonomy.
ERiC for Linux runs on Intel 64 and AMD64 (Tabelle 2-1) with glibc 2.28 or newer (Kap. 2.4.4.5), and ELSTER ships a
package for each platform, ERiC-<version>-<os>.jar with the directory <os> (Kap. 3.1.2 and 3.1.4, Tabellen 3-1 and
3-2). platform_refusal decides for the status page and the installation alike, and the installation refuses a site and
a package of another platform before it unpacks a file: the probe would fail there only once the libraries are unpacked.

A main release in November starts with a beta, from which no real case can be sent; its major number is
odd and the beta is its first delivery, <major>.1 (Kap. 2.3 with the graphic of the release cycle, and
Kap. 3.1.1). A beta checks and sends test cases, only a real send is refused (Kap. 5.4.3). Each April the
Mindestversion rises and older releases are rejected (Kap. 5.4.2), so a Datenart uses the newest released
runtime with its plugin, and a beta only for a check or a test send that no released runtime serves yet, such
as one of a year that only the beta knows.

Messages are German, for the operator; a refusal of the platform is an English template that the installation job
translates (UnsupportedPlatform). This module is pure Python and never imports Frappe.
"""

import hashlib
import hmac
import json
import os
import platform
import re
import shutil
import stat
import sys
import tempfile
import zipfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from types import MappingProxyType

from steuerbote.eric.datenart import ZMDO, Datenart, bilanz, gewst, kst, ust, ustva
from steuerbote.eric.header import ILLUSTRATION_HERSTELLER_ID
from steuerbote.ustva.years import plugin_year

MANIFEST = "steuerbote-runtime.json"
PLATFORM = "Linux-x86_64"
PLATFORMS = (
	"AIX-ppc64",
	"Darwin-universal",
	"Linux-ppc64le",
	"Linux-x86_64",
	"Windows-x86",
	"Windows-x86_64",
)
"""The platform of each package of ERiC, in its name and as its directory (Tabellen 3-1 and 3-2)."""
LIBRARY = "libericapi.so"
COMMON_DATA = "libcommonData.so"
LOG_DIRECTORY = "log"
MIN_GLIBC = (2, 28)
MAX_ARCHIVE_BYTES = 1 << 30
MAX_EXTRACTED_BYTES = 4 << 30
"""Guards against an archive that unpacks to far more than the libraries of ERiC take."""
UNSUPPORTED_SITE = "ERiC runs on Linux x86_64 only; this site runs on {0} {1}."
NO_GLIBC = "ERiC needs glibc 2.28 or newer; this site has no glibc."
OLD_GLIBC = "ERiC needs glibc 2.28 or newer; this site has {0}."
OTHER_PACKAGE = "{0} is the ERiC package for {1}; Steuerbote installs only the one for Linux x86_64."
PLATFORM_MESSAGES = (UNSUPPORTED_SITE, NO_GLIBC, OLD_GLIBC, OTHER_PACKAGE)
"""The refusals of a platform, which the installation job translates (translations/de.csv)."""

_CHUNK = 1 << 20
_LIBRARY_MODE = 0o644
_VERSION = re.compile(r"\d+\.\d+\.\d+\.\d+")
_PACKAGE = re.compile(r"ERiC-(?P<version>\d+\.\d+\.\d+\.\d+)(?:-(?P<platform>.*))?")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_GLIBC = re.compile(r"glibc (?P<major>\d+)\.(?P<minor>\d+)")
# The status page shows its checks in German, as written for the operator; only the installation job translates.
_PLATFORM_DETAILS = {
	UNSUPPORTED_SITE: "ERiC läuft nur unter Linux x86_64, nicht unter {0} {1}.",
	NO_GLIBC: "Keine glibc gefunden; ERiC braucht glibc 2.28 oder neuer.",
	OLD_GLIBC: "ERiC braucht glibc 2.28 oder neuer, hier ist {0}.",
}


class RuntimeInstallError(Exception):
	pass


class UnsupportedPlatform(RuntimeInstallError):
	"""A site or a package of a platform other than Linux x86_64; ``template`` and ``values`` make the message, so that
	the installation job can translate it."""

	def __init__(self, template: str, *values: str) -> None:
		super().__init__(template.format(*values))
		self.template = template
		self.values = values


class RuntimeIntegrityError(Exception):
	"""The files of the installation a run would take differ from its manifest, so ERiC is not loaded."""

	def __init__(self, version: str, problems: tuple[str, ...]):
		super().__init__(
			f"Die Bibliotheken von ERiC {version} weichen vom Manifest ab ({', '.join(problems)}); Steuerbote "
			"lädt sie nicht. Das Verzeichnis der Version entfernen und sie neu einrichten."
		)
		self.version = version
		self.problems = problems


@dataclass(frozen=True, slots=True)
class RuntimeInfo:
	"""What the worker needs to run ERiC once."""

	version: str
	lib_dir: Path
	"""The directory with libericapi.so."""
	plugin_dir: Path
	"""The pluginPfad of EricInitialisiere, searched recursively."""
	log_dir: Path
	"""Where ERiC writes eric.log."""
	hersteller_id: str
	confirmed_privacy_notice: bool = False
	"""Whether the ERiC Settings record that the privacy notices of the tax administration were confirmed,
	which the licence requires before ERiC is used (Lizenzvertrag, § 5 Abs. 1 und 2)."""

	def to_dict(self) -> dict[str, str | bool]:
		return {
			"version": self.version,
			"lib_dir": str(self.lib_dir),
			"plugin_dir": str(self.plugin_dir),
			"log_dir": str(self.log_dir),
			"hersteller_id": self.hersteller_id,
			"confirmed_privacy_notice": self.confirmed_privacy_notice,
		}

	@classmethod
	def from_dict(cls, data: object) -> RuntimeInfo:
		if not isinstance(data, Mapping):
			raise ValueError("a runtime is a JSON object")
		values = {
			name: data.get(name) for name in ("version", "lib_dir", "plugin_dir", "log_dir", "hersteller_id")
		}
		wrong = sorted(name for name, value in values.items() if not isinstance(value, str))
		if wrong:
			raise ValueError(f"the runtime needs text in {', '.join(wrong)}")
		confirmed = data.get("confirmed_privacy_notice", False)
		if not isinstance(confirmed, bool):
			raise ValueError("confirmed_privacy_notice of the runtime is true or false")
		return cls(
			values["version"],
			Path(values["lib_dir"]),
			Path(values["plugin_dir"]),
			Path(values["log_dir"]),
			values["hersteller_id"],
			confirmed,
		)


@dataclass(frozen=True, slots=True)
class Installation:
	"""An installed version as its manifest describes it."""

	version: str
	path: Path
	archive_sha256: str
	files: Mapping[str, str]
	"""SHA-256 of each file, by its path below lib."""
	years: tuple[int, ...]
	beta: bool
	installed_at: str
	installed_by: str
	library_versions: Mapping[str, str]
	"""The product version of each library by its file name, as EricVersion reported it to the probe of the
	installation (EricVersion.xsd, element Produktversion); empty where nothing was reported."""
	listed_versions: Mapping[str, str] = MappingProxyType({})
	"""The product version of each library by its file name, as the Versionsinformationen of the package list it;
	empty until they are read (record_listed_versions)."""
	listed_versions_source: str = ""
	"""Where the Versionsinformationen came from: their address on the download server or the copy the operator
	named."""

	@property
	def lib_dir(self) -> Path:
		return self.path / "lib"

	def has_plugin(self, library: str) -> bool:
		"""Whether the installation holds the plugin file, in any directory below lib."""
		return any(PurePosixPath(name).name == library for name in self.files)

	def runtime(
		self, *, log_dir: Path, hersteller_id: str, confirmed_privacy_notice: bool = False
	) -> RuntimeInfo:
		return RuntimeInfo(
			self.version, self.lib_dir, self.lib_dir, log_dir, hersteller_id, confirmed_privacy_notice
		)


@dataclass(frozen=True, slots=True)
class Check:
	name: str
	ok: bool
	detail: str
	notice: str = ""
	"""While the check fails, what the weekly check of the versions tells the System Managers once
	(steuerbote.eric.releases.due); empty for a check that sends no notice."""


def is_beta(version: str) -> bool:
	"""True for the first delivery of a main release, the beta that sends test cases only."""
	if not _VERSION.fullmatch(version):
		raise ValueError(f"{version!r} is no ERiC version <major>.<minor>.<build>.<doc>")
	major, minor = (int(part) for part in version.split(".")[:2])
	return major % 2 == 1 and minor == 1


def install_from_archive(
	archive_path: Path,
	sha256: str,
	target_root: Path,
	*,
	installed_by: str = "",
	probe: Callable[[RuntimeInfo], object] | None = None,
) -> RuntimeInfo:
	"""Install the Linux x86_64 libraries of an ERiC archive into target_root/<version>.

	A site of another platform and a package named for one are refused first, before the archive is read, and a
	package that holds another platform before anything is unpacked (UnsupportedPlatform). Then the checksum is
	verified. probe, given the unpacked runtime, may load it before it is activated; any exception it raises cancels
	the installation. Installing the same archive again returns the installed runtime; another archive of an installed
	version is refused.
	"""
	_refuse_other_platforms(archive_path.name)
	expected = sha256.strip().lower()
	if not _SHA256.fullmatch(expected):
		raise RuntimeInstallError("Die SHA-256-Summe besteht aus 64 Hexadezimalziffern.")
	try:
		archive_file = archive_path.open("rb")
	except OSError as error:
		raise RuntimeInstallError(f"Das Archiv {archive_path} lässt sich nicht lesen: {error}") from error
	with archive_file:
		if os.fstat(archive_file.fileno()).st_size > MAX_ARCHIVE_BYTES:
			raise RuntimeInstallError(f"Das Archiv ist größer als {MAX_ARCHIVE_BYTES >> 20} MiB.")
		digest = hashlib.sha256()
		while chunk := archive_file.read(_CHUNK):
			digest.update(chunk)
		if not hmac.compare_digest(digest.hexdigest(), expected):
			raise RuntimeInstallError(
				f"Die SHA-256-Summe des Archivs ist {digest.hexdigest()}, erwartet war {expected}."
			)
		archive_file.seek(0)
		try:
			archive = zipfile.ZipFile(archive_file)
		except zipfile.BadZipFile as error:
			raise RuntimeInstallError(f"Das Archiv ist kein ZIP-Archiv (JAR): {error}") from error
		with archive:
			return _install(archive, archive_path.name, expected, target_root, installed_by, probe)


def installations(target_root: Path) -> tuple[Installation, ...]:
	"""The complete installations below target_root, newest version first."""
	if not target_root.is_dir():
		return ()
	found = [
		installation
		for path in target_root.iterdir()
		if _VERSION.fullmatch(path.name) and (installation := _read_manifest(path)) is not None
	]
	return tuple(sorted(found, key=lambda installation: _version_key(installation.version), reverse=True))


def detect(
	target_root: Path,
	*,
	datenart: Datenart | None = None,
	allow_beta: bool = False,
	log_dir: Path | None = None,
	hersteller_id: str = "",
	confirmed_privacy_notice: bool = False,
) -> RuntimeInfo | None:
	"""The runtime for the Datenart: the newest released installation with its plugin, else, if allow_beta, the
	newest beta with it.

	A beta refuses real cases only (Kap. 5.4.3), so Prüfen and Testsenden pass allow_beta=True and Senden
	passes False. Prüfen and Testsenden still get the released runtime whenever one has the plugin, the one
	that Senden uses. RuntimeIntegrityError when the files of that installation differ from its manifest.
	"""
	with_plugin = [
		installation
		for installation in installations(target_root)
		if datenart is None or installation.has_plugin(datenart.plugin_library)
	]
	chosen = next((installation for installation in with_plugin if not installation.beta), None)
	if chosen is None and allow_beta and with_plugin:
		chosen = with_plugin[0]
	if chosen is None:
		return None
	problems = verify(chosen)
	if problems:
		raise RuntimeIntegrityError(chosen.version, problems)
	return chosen.runtime(
		log_dir=log_dir or target_root / LOG_DIRECTORY,
		hersteller_id=hersteller_id,
		confirmed_privacy_notice=confirmed_privacy_notice,
	)


def verify(installation: Installation) -> tuple[str, ...]:
	"""What differs from the manifest: changed, missing and unknown files below lib, and every link there.

	The installation writes regular files and directories only, so a link, to a library or to a directory of
	plugins, is foreign whatever it points to. Links are never followed, and nothing but a regular file is read.
	"""
	files: dict[str, Path] = {}
	others: list[str] = []
	links: list[str] = []
	for directory, subdirectories, names in os.walk(installation.lib_dir):
		for name in (*subdirectories, *names):
			path = Path(directory, name)
			relative = path.relative_to(installation.lib_dir).as_posix()
			mode = path.lstat().st_mode
			if stat.S_ISLNK(mode):
				links.append(relative)
			elif stat.S_ISREG(mode):
				files[relative] = path
			elif not stat.S_ISDIR(mode):
				others.append(relative)
	expected = installation.files
	changed = [
		name for name in sorted(expected) if name in files and _file_sha256(files[name]) != expected[name]
	]
	missing = [name for name in sorted(expected) if name not in files]
	unknown = sorted((files.keys() - expected.keys()) | set(others))
	return (
		*(f"verändert: {name}" for name in changed),
		*(f"fehlt: {name}" for name in missing),
		*(f"unbekannt: {name}" for name in unknown),
		*(f"Link: {name}" for name in sorted(links)),
	)


def record_listed_versions(
	installation: Installation, versions: Mapping[str, str], source: str
) -> Installation:
	"""Record in the manifest of the installation the product version of each library, by its file name, as the
	Versionsinformationen of its package from ``source`` list it, and return the installation with them.

	The manifest is replaced in one step and keeps its permissions, so a run that reads it meanwhile sees it whole.
	OSError when it cannot be read or written; it then stays as it was.
	"""
	path = installation.path / MANIFEST
	manifest = json.loads(path.read_text(encoding="utf-8"))
	listed = dict(versions)
	manifest |= {"listed_versions": listed, "listed_versions_source": source}
	descriptor, partial = tempfile.mkstemp(prefix=f".{MANIFEST}-", dir=installation.path)
	try:
		with os.fdopen(descriptor, "w", encoding="utf-8") as file:
			file.write(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
		os.chmod(partial, stat.S_IMODE(path.stat().st_mode))
		os.replace(partial, path)
	except BaseException:
		Path(partial).unlink(missing_ok=True)
		raise
	return replace(installation, listed_versions=MappingProxyType(listed), listed_versions_source=source)


def platform_refusal(system: str, machine: str, libc: str | None) -> UnsupportedPlatform | None:
	"""Why ERiC for Linux x86_64 cannot run on the platform, None where it can: system as sys.platform names it, libc
	as os.confstr("CS_GNU_LIBC_VERSION") does."""
	if system != "linux" or machine != "x86_64":
		return UnsupportedPlatform(UNSUPPORTED_SITE, system, machine)
	match = _GLIBC.fullmatch(libc or "")
	if match is None:
		return UnsupportedPlatform(NO_GLIBC)
	if (int(match["major"]), int(match["minor"])) < MIN_GLIBC:
		return UnsupportedPlatform(OLD_GLIBC, match[0])
	return None


def platform_check(system: str, machine: str, libc: str | None) -> Check:
	"""Whether ERiC for Linux x86_64 can run on the platform, as platform_refusal decides for the installation."""
	refusal = platform_refusal(system, machine, libc)
	if refusal is None:
		return Check("platform", True, f"Linux x86_64 mit {libc}.")
	return Check("platform", False, _PLATFORM_DETAILS[refusal.template].format(*refusal.values))


def status(target_root: Path, *, year: int | None = None, hersteller_id: str = "") -> tuple[Check, ...]:
	"""The checks of the status page: platform, runtime, libraries, the plugin of the year, the plugin of the
	Zusammenfassende Meldung and the Hersteller-ID."""
	checks = [platform_check(*_platform())]
	installed = installations(target_root)
	newest = next((installation for installation in installed if not installation.beta), None)
	if newest is None:
		checks.append(
			Check("runtime", False, "Keine ERiC-Laufzeit eingerichtet, die echte Fälle senden darf.")
		)
		checks.append(Check("libraries", False, "Ohne ERiC-Laufzeit gibt es keine Bibliotheken zu prüfen."))
	else:
		checks.append(Check("runtime", True, f"ERiC {newest.version} ist eingerichtet."))
		problems = verify(newest)
		checks.append(
			Check("libraries", False, f"ERiC {newest.version}: {', '.join(problems)}")
			if problems
			else Check(
				"libraries",
				True,
				f"Alle {len(newest.files)} Bibliotheken von ERiC {newest.version} sind unverändert.",
			)
		)
	if year is not None:
		checks.append(year_check(installed, year))
	checks.append(plugin_check(installed, ZMDO, "zmdo", "die Zusammenfassende Meldung (ZMDO)"))
	checks.append(_hersteller_id_check(hersteller_id))
	return tuple(checks)


def _refuse_other_platforms(archive_name: str) -> None:
	"""Refuse a site ERiC does not run on and a package whose name ERiC-<version>-<os>.jar (Kap. 3.1) names another
	platform."""
	refusal = platform_refusal(*_platform())
	if refusal is not None:
		raise refusal
	named = _named_platform(archive_name)
	if named not in (None, PLATFORM):
		raise UnsupportedPlatform(OTHER_PACKAGE, archive_name, named)


def _install(
	archive: zipfile.ZipFile,
	archive_name: str,
	archive_sha256: str,
	target_root: Path,
	installed_by: str,
	probe: Callable[[RuntimeInfo], object] | None,
) -> RuntimeInfo:
	members, prefix = _library_members(archive, archive_name)
	version = _version(prefix, archive_name)
	names = {path.as_posix() for path in members.values()}
	if LIBRARY not in names:
		raise RuntimeInstallError(f"Im Archiv fehlt die Basisbibliothek {PLATFORM}/lib/{LIBRARY}.")
	if not any(PurePosixPath(name).name == COMMON_DATA for name in names):
		raise RuntimeInstallError(f"Im Archiv fehlt das Plugin {COMMON_DATA}, das ERiC immer braucht.")
	if sum(info.file_size for info in members) > MAX_EXTRACTED_BYTES:
		raise RuntimeInstallError(
			f"Die Bibliotheken im Archiv sind entpackt größer als {MAX_EXTRACTED_BYTES >> 30} GiB."
		)

	target = target_root / version
	installed = _read_manifest(target)
	if installed is not None and installed.archive_sha256 == archive_sha256:
		problems = verify(installed)
		if problems:
			raise RuntimeInstallError(
				f"ERiC {version} ist aus diesem Archiv eingerichtet, aber seine Bibliotheken weichen vom Manifest "
				f"ab ({', '.join(problems)}). Das Verzeichnis {target} entfernen und neu einrichten."
			)
		return installed.runtime(log_dir=target_root / LOG_DIRECTORY, hersteller_id="")
	if target.exists():
		raise RuntimeInstallError(f"ERiC {version} ist bereits aus einem anderen Archiv eingerichtet.")

	target_root.mkdir(parents=True, exist_ok=True)
	partial = Path(tempfile.mkdtemp(prefix=f".{version}-", dir=target_root))
	try:
		files = {
			path.as_posix(): _extract(archive, info, partial / "lib" / path) for info, path in members.items()
		}
		reported = None
		if probe is not None:
			with tempfile.TemporaryDirectory(prefix="steuerbote-eric-probe-") as log_dir:
				reported = probe(RuntimeInfo(version, partial / "lib", partial / "lib", Path(log_dir), ""))
		manifest = {
			"version": version,
			"archive": archive_name,
			"archive_sha256": archive_sha256,
			"beta": is_beta(version),
			"years": sorted(
				year for name in files if (year := plugin_year(PurePosixPath(name).name)) is not None
			),
			"files": files,
			"installed_at": datetime.now(UTC).isoformat(timespec="seconds"),
			"installed_by": installed_by,
			"library_versions": _library_versions(reported),
		}
		(partial / MANIFEST).write_text(
			json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
		)
		partial.rename(target)
	except RuntimeInstallError:
		shutil.rmtree(partial, ignore_errors=True)
		raise
	except Exception as error:
		shutil.rmtree(partial, ignore_errors=True)
		raise RuntimeInstallError(
			f"Die Einrichtung von ERiC {version} ist fehlgeschlagen: {error}"
		) from error
	return RuntimeInfo(version, target / "lib", target / "lib", target_root / LOG_DIRECTORY, "")


def _library_members(
	archive: zipfile.ZipFile, archive_name: str
) -> tuple[dict[zipfile.ZipInfo, PurePosixPath], tuple[str, ...]]:
	"""The entries below <prefix>/Linux-x86_64/lib with their paths below lib, and the prefix; UnsupportedPlatform
	for a package whose directories are those of another platform only."""
	members: dict[zipfile.ZipInfo, PurePosixPath] = {}
	seen: set[str] = set()
	prefixes = set()
	platforms: set[str] = set()
	for info in archive.infolist():
		parts = info.filename.split("/")
		platforms.update(part for part in parts[:-1] if part in PLATFORMS)
		start = next(
			(
				index
				for index in range(len(parts) - 2)
				if parts[index] == PLATFORM and parts[index + 1] == "lib"
			),
			None,
		)
		if start is None or info.is_dir():
			continue
		inside = parts[start + 2 :]
		if any(part in ("", ".", "..") or "\\" in part for part in inside):
			raise RuntimeInstallError(f"Unzulässiger Pfad im Archiv: {info.filename}")
		if stat.S_IFMT(info.external_attr >> 16) not in (0, stat.S_IFREG):
			raise RuntimeInstallError(f"Das Archiv enthält einen Link oder eine Sonderdatei: {info.filename}")
		if info.filename in seen:
			raise RuntimeInstallError(f"Das Archiv enthält {info.filename} doppelt.")
		seen.add(info.filename)
		prefixes.add(tuple(parts[:start]))
		members[info] = PurePosixPath(*inside)
	if not members:
		if platforms and PLATFORM not in platforms:
			raise UnsupportedPlatform(OTHER_PACKAGE, archive_name, ", ".join(sorted(platforms)))
		raise RuntimeInstallError(
			f"Das Archiv enthält keine ERiC-Bibliotheken für Linux x86_64 ({PLATFORM}/lib)."
		)
	if len(prefixes) > 1:
		raise RuntimeInstallError(
			"Das Archiv enthält Bibliotheken mehrerer Pakete; ERiC-Versionen dürfen nicht gemischt werden."
		)
	return members, prefixes.pop()


def _version(prefix: tuple[str, ...], archive_name: str) -> str:
	for candidate in (*reversed(prefix), Path(archive_name).stem):
		match = _PACKAGE.fullmatch(candidate)
		if match:
			return match["version"]
	raise RuntimeInstallError(
		f"Die Version von ERiC steht weder im Archiv (ERiC-<version>/) noch im Dateinamen {archive_name}."
	)


def _named_platform(archive_name: str) -> str | None:
	"""The platform of Tabelle 3-1 that the name of a package names, None for a name that names none."""
	match = _PACKAGE.fullmatch(Path(archive_name).stem)
	named = match["platform"] if match else None
	return named if named in PLATFORMS else None


def _extract(archive: zipfile.ZipFile, info: zipfile.ZipInfo, destination: Path) -> str:
	destination.parent.mkdir(parents=True, exist_ok=True)
	digest = hashlib.sha256()
	try:
		with (
			archive.open(info) as source,
			os.fdopen(
				os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, _LIBRARY_MODE), "wb"
			) as target,
		):
			# On a network file system (NFS), a change of attributes after writing drops the cached pages of the
			# file, and the probe would read every library from the server again; the mode is set while it is empty.
			os.fchmod(target.fileno(), _LIBRARY_MODE)
			while chunk := source.read(_CHUNK):
				digest.update(chunk)
				target.write(chunk)
	except zipfile.BadZipFile as error:
		raise RuntimeInstallError(f"Der Eintrag {info.filename} im Archiv ist beschädigt: {error}") from error
	return digest.hexdigest()


def _read_manifest(path: Path) -> Installation | None:
	try:
		data = json.loads((path / MANIFEST).read_text(encoding="utf-8"))
		installation = Installation(
			version=data["version"],
			path=path,
			archive_sha256=data["archive_sha256"],
			files=MappingProxyType(dict(data["files"])),
			years=tuple(data["years"]),
			beta=data["beta"],
			installed_at=data["installed_at"],
			installed_by=data["installed_by"],
			library_versions=MappingProxyType(_library_versions(data.get("library_versions"))),
			listed_versions=MappingProxyType(_library_versions(data.get("listed_versions"))),
			listed_versions_source=_text(data.get("listed_versions_source")),
		)
	except OSError, ValueError, KeyError, TypeError:
		return None
	return installation if installation.version == path.name else None


def _library_versions(reported: object) -> dict[str, str]:
	"""Product versions by file name, as a probe reported them or the manifest keeps them; anything else is left
	out."""
	if not isinstance(reported, Mapping):
		return {}
	return {
		PurePosixPath(name).name: version
		for name, version in reported.items()
		if isinstance(name, str) and isinstance(version, str)
	}


def _text(value: object) -> str:
	return value if isinstance(value, str) else ""


def year_check(installed: tuple[Installation, ...], year: int) -> Check:
	"""Whether a released runtime has the plugin of the UStVA of the year, noticed once a year while it fails."""
	return plugin_check(installed, ustva(year), "plugin", f"das Jahr {year}", notice=f"year {year}")


def annual_plugin_checks(
	installed: tuple[Installation, ...], year: int, taxonomy: str | None
) -> tuple[Check, ...]:
	"""Whether a released runtime serves the annual filings of the year, each noticed once while it fails: the
	Umsatzsteuererklärung, the Körperschaftsteuererklärung and the Gewerbesteuererklärung of the year and the E-Bilanz
	of the fiscal year in its taxonomy, None for a fiscal year whose taxonomy steuerbote does not know."""
	found = [
		plugin_check(installed, kind, name, f"{subject} {year}", notice=f"annual {kind.version}")
		for kind, name, subject in (
			(ust(year), "ust", "die Umsatzsteuererklärung"),
			(kst(year), "kst", "die Körperschaftsteuererklärung"),
			(gewst(year), "gewst", "die Gewerbesteuererklärung"),
		)
	]
	if taxonomy is None:
		found.append(
			Check(
				"bilanz",
				False,
				f"Für das Wirtschaftsjahr {year} kennt Steuerbote noch keine Taxonomie der E-Bilanz.",
			)
		)
	else:
		kind = bilanz(taxonomy)
		subject = f"die E-Bilanz des Wirtschaftsjahres {year} (Taxonomie {taxonomy})"
		found.append(plugin_check(installed, kind, "bilanz", subject, notice=f"annual {kind.version}"))
	return tuple(found)


def plugin_check(
	installed: tuple[Installation, ...], datenart: Datenart, name: str, subject: str, *, notice: str = ""
) -> Check:
	"""Whether a runtime serves the Datenart; ``subject`` names what it serves, in the accusative, and ``notice``
	is the notice of the check while it fails."""
	plugin = datenart.plugin_library
	with_plugin = [installation for installation in installed if installation.has_plugin(plugin)]
	released = next((installation for installation in with_plugin if not installation.beta), None)
	if released is not None:
		return Check(name, True, f"ERiC {released.version} prüft und sendet {subject}.")
	if with_plugin:
		beta = with_plugin[0].version
		capitalised = subject[:1].upper() + subject[1:]
		return Check(
			name,
			False,
			f"{capitalised} kennt nur die Beta ERiC {beta}: Prüfen und Testsenden, kein Senden.",
			notice,
		)
	return Check(name, False, f"Für {subject} fehlt ERiC mit dem Plugin {plugin}.", notice)


def _hersteller_id_check(hersteller_id: str) -> Check:
	if not re.fullmatch(r"\d{5}", hersteller_id):
		return Check("hersteller_id", False, "Die eigene Hersteller-ID (fünf Ziffern) ist nicht eingetragen.")
	if hersteller_id == ILLUSTRATION_HERSTELLER_ID:
		return Check(
			"hersteller_id",
			False,
			f"Die Hersteller-ID {hersteller_id} dient nur der Illustration und ist gesperrt.",
		)
	return Check("hersteller_id", True, f"Hersteller-ID {hersteller_id}.")


def copyright_check(value: str | None) -> Check:
	"""The copyright notice of the ERiC Settings, which the Vorsatz of every Erklärung carries (rules 10435 and 6;
	steuerbote/elster/vorsatz.py): without it no Umsatzsteuer-, Körperschaftsteuer- or Gewerbesteuererklärung runs with
	ERiC."""
	from steuerbote.elster.ustva_xml import XmlError
	from steuerbote.elster.vorsatz import copyright_text

	consequence = (
		"ohne ihn geht keine Umsatzsteuer-, Körperschaftsteuer- oder Gewerbesteuererklärung über ERiC."
	)
	if not (value or "").strip():
		return Check(
			"copyright", False, f"Der Copyrightvermerk fehlt in den ERiC-Einstellungen; {consequence}"
		)
	try:
		text = copyright_text(value)
	except XmlError:
		return Check(
			"copyright",
			False,
			"Den Copyrightvermerk nimmt ELSTER so nicht: höchstens 50 Zeichen, die ELSTER annimmt, das Zeichen © "
			f"gehört nicht dazu; {consequence}",
		)
	return Check("copyright", True, f"Copyrightvermerk „{text}“.")


def _platform() -> tuple[str, str, str | None]:
	"""The platform of the site: sys.platform, the machine and the glibc, None without one."""
	# musl knows the name but no value for it and raises OSError, as platform.libc_ver of the standard library expects;
	# a system without the name raises ValueError.
	try:
		libc = os.confstr("CS_GNU_LIBC_VERSION")
	except ValueError, OSError:
		libc = None
	return sys.platform, platform.machine(), libc


def _file_sha256(path: Path) -> str:
	digest = hashlib.sha256()
	with path.open("rb") as file:
		while chunk := file.read(_CHUNK):
			digest.update(chunk)
	return digest.hexdigest()


def _version_key(version: str) -> tuple[int, ...]:
	return tuple(int(part) for part in version.split("."))
