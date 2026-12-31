"""What a release needs to know about this repository, read from its files.

Nothing here is a second copy of a fact. The version is the one in
`app/build.gradle.kts`, the notes are the section of `CHANGELOG.md`, and the
signing certificate is the one `README.md` tells people to check an APK
against. A release that disagrees with any of them is the thing to catch.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent

PACKAGE = "app.anoterm"
BUILD_FILE = "app/build.gradle.kts"
CHANGELOG = "CHANGELOG.md"
READMES = ("README.md", "README.en.md", "README.zh.md", "README.ko.md")
STORE_METADATA = "fastlane/metadata/android"

HEADING = re.compile(r"^## (\d+\.\d+\.\d+) — (\d{4}-\d{2}-\d{2})\s*$", re.M)
CERTIFICATE = re.compile(r"^SHA-256: ([0-9a-f]{64})\s*$", re.M)
NO_DEPENDENCY_LIST = re.compile(r"\bdependenciesInfo\s*\{[^}]*\bincludeInApk\s*=\s*false\b")
BOLD_LEAD = re.compile(r"^- \*\*(.+?)\*\*", re.S)


class ProjectError(Exception):
    """Something in the repository is not what a release expects."""


def read(relative, root=ROOT):
    return (Path(root) / relative).read_text(encoding="utf-8")


def version(root=ROOT):
    """(version name, version code) from the build file."""
    text = read(BUILD_FILE, root)
    names = re.findall(r'^\s*versionName\s*=\s*"([^"]+)"\s*$', text, re.M)
    codes = re.findall(r"^\s*versionCode\s*=\s*(\d+)\s*$", text, re.M)
    if len(names) != 1 or len(codes) != 1:
        raise ProjectError(
            f"{BUILD_FILE}: expected one versionName and one versionCode, "
            f"found {len(names)} and {len(codes)}"
        )
    return names[0], int(codes[0])


def leaves_out_dependency_list(root=ROOT):
    """Whether the build file keeps the build tools' list of dependencies out of the APK.

    The releases up to 0.22.1 were built without that setting and carry the list.
    """
    code = re.sub(r"//[^\n]*", "", read(BUILD_FILE, root))
    return bool(NO_DEPENDENCY_LIST.search(code))


def changelog_sections(root=ROOT):
    """[(version, date, body)] in the order the file has them, newest first."""
    text = read(CHANGELOG, root)
    found = list(HEADING.finditer(text))
    sections = []
    for index, match in enumerate(found):
        end = found[index + 1].start() if index + 1 < len(found) else len(text)
        sections.append((match.group(1), match.group(2), text[match.end():end].strip()))
    return sections


def changelog_entry(name, root=ROOT):
    """(date, body) of the section for this version, which has to be the first."""
    sections = changelog_sections(root)
    if not sections:
        raise ProjectError(f"{CHANGELOG}: no section of the form '## 1.2.3 — 2026-01-31'")
    first, date, body = sections[0]
    if first != name:
        raise ProjectError(
            f"{CHANGELOG} starts with {first}, but {BUILD_FILE} says {name}. "
            "The version being released needs its section at the top."
        )
    if not body:
        raise ProjectError(f"{CHANGELOG}: the section for {name} is empty")
    return date, body


def certificate(root=ROOT):
    """SHA-256 of the signing certificate, as README.md publishes it."""
    found = CERTIFICATE.findall(read(READMES[0], root))
    if len(found) != 1:
        raise ProjectError(
            f"{READMES[0]}: expected one line 'SHA-256: <64 hex digits>' "
            f"for the signing certificate, found {len(found)}"
        )
    return found[0]


def headline(body):
    """The bold lead of a changelog section's first item, for a release title."""
    match = BOLD_LEAD.match(body)
    if not match:
        return None
    text = " ".join(match.group(1).split()).rstrip("。.")
    return text if 0 < len(text) <= 60 else None


def release_title(name, body):
    lead = headline(body)
    return f"{name} — {lead}" if lead else f"v{name}"


def colons(fingerprint):
    return ":".join(fingerprint[i:i + 2] for i in range(0, len(fingerprint), 2))


def release_notes(name, root=ROOT):
    """The text of the release: the changelog section, then how to check the APK."""
    _, body = changelog_entry(name, root)
    return (
        f"{body}\n\n---\n\n"
        "APK 署名の SHA-256 指紋:\n\n"
        f"```\n{colons(certificate(root))}\n```\n\n"
        "確認:\n\n"
        f"```\napksigner verify --print-certs anoterm-{name}.apk\n```\n"
    )


def apk_name(name):
    return f"anoterm-{name}.apk"


def tag(name):
    return f"v{name}"
