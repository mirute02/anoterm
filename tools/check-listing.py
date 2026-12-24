#!/usr/bin/env python3
"""Check what app catalogs read from this repository.

F-Droid, IzzyOnDroid and others take an app's name, description, what's-new
text and screenshots from fastlane/metadata/android/ in the app's own
repository. Nothing in the build reads those files, so a mistake in them only
shows once a catalog has copied it:

  - a text longer than the catalogs accept is cut off, or the entry is refused
  - a release without a what's-new text shows none
  - the screenshots here are copies of the ones in docs/images, which the
    READMEs show; retaken pictures would leave the old ones in the catalogs

It also checks the one fact every README states about the signing key: that
all four give the same certificate. People compare an APK against whichever
language they read.

    python3 tools/check-listing.py          check
    python3 tools/check-listing.py --sync   copy the screenshots from docs/images
"""
import argparse
import re
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent / "release"))
import project  # noqa: E402

LISTING = project.STORE_METADATA
FALLBACK = "en-US"  # shown wherever a language has no text or picture of its own
# In the order the catalogs show them: N.png under images/phoneScreenshots.
SCREENSHOTS = ["terminal.png", "image.png", "page.png", "windows.png"]
LIMITS = {"title.txt": 50, "short_description.txt": 80, "full_description.txt": 4000}
CHANGELOG_BYTES = 500
SIZES = {"icon.png": [(n, n) for n in range(48, 513)], "featureGraphic.png": [(512, 250), (1024, 500)]}
CERTIFICATE = re.compile(r"^SHA-256: ([0-9a-f]{64})$", re.M)


def png_size(path):
    data = path.read_bytes()[:24]
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    return struct.unpack(">II", data[16:24])


def check_locale(folder, problems):
    where = folder.relative_to(folder.parents[3])
    for name, limit in LIMITS.items():
        path = folder / name
        if not path.is_file():
            if folder.name == FALLBACK:
                problems.append(f"{where}/{name} is missing: {FALLBACK} is what every other language falls back to")
            continue
        text = path.read_text(encoding="utf-8")
        if not text.strip():
            problems.append(f"{where}/{name} is empty")
        elif len(text.strip()) > limit:
            problems.append(f"{where}/{name} has {len(text.strip())} characters, and the catalogs take {limit}")
        if name != "full_description.txt":
            if "\n" in text.strip():
                problems.append(f"{where}/{name} has more than one line")
            if text.strip().endswith((".", "。")):
                problems.append(f"{where}/{name} ends with a full stop, which the catalogs ask to leave out")
    for path in sorted((folder / "changelogs").glob("*")):
        if not re.fullmatch(r"\d+\.txt", path.name):
            problems.append(f"{where}/changelogs/{path.name} is not named after a version code")
        elif len(path.read_bytes()) > CHANGELOG_BYTES:
            problems.append(f"{where}/changelogs/{path.name} has {len(path.read_bytes())} bytes, "
                            f"and the catalogs take {CHANGELOG_BYTES}")
        elif not path.read_text(encoding="utf-8").strip():
            problems.append(f"{where}/changelogs/{path.name} is empty")
    for name, sizes in SIZES.items():
        path = folder / "images" / name
        if path.is_file() and png_size(path) not in sizes:
            problems.append(f"{where}/images/{name} is {png_size(path)}, which is not a size the catalogs take")


def check(root=ROOT, sync=False):
    """The problems found below `root`, as sentences."""
    root = Path(root)
    problems = []
    listing = root / LISTING
    if not (listing / FALLBACK).is_dir():
        return [f"{LISTING}/{FALLBACK} is missing"]
    for folder in sorted(p for p in listing.iterdir() if p.is_dir()):
        check_locale(folder, problems)

    try:
        _, code = project.version(root)
        whats_new = listing / FALLBACK / "changelogs" / f"{code}.txt"
        if not whats_new.is_file():
            problems.append(f"{whats_new.relative_to(root)} is missing: it is what the catalogs show as new in "
                            f"version code {code}, the one in {project.BUILD_FILE}")
    except project.ProjectError as error:
        problems.append(str(error))

    shots = listing / FALLBACK / "images" / "phoneScreenshots"
    for number, name in enumerate(SCREENSHOTS, start=1):
        source, copy = root / "docs/images" / name, shots / f"{number}.png"
        if not source.is_file():
            problems.append(f"docs/images/{name} is missing")
        elif not copy.is_file() or copy.read_bytes() != source.read_bytes():
            if sync:
                shots.mkdir(parents=True, exist_ok=True)
                copy.write_bytes(source.read_bytes())
                print(f"copied docs/images/{name} to {copy.relative_to(root)}")
            else:
                problems.append(f"{copy.relative_to(root)} is not the same picture as docs/images/{name}: "
                                "run tools/check-listing.py --sync")
    for path in sorted(shots.glob("*")):
        if not re.fullmatch(r"\d+\.png", path.name) or not 1 <= int(path.stem) <= len(SCREENSHOTS):
            problems.append(f"{path.relative_to(root)} is not one of the {len(SCREENSHOTS)} screenshots listed in "
                            "tools/check-listing.py")

    stated = {}
    for name in project.READMES:
        found = CERTIFICATE.findall((root / name).read_text(encoding="utf-8")) if (root / name).is_file() else []
        if len(found) != 1:
            problems.append(f"{name} should give the signing certificate once, on a line starting "
                            f"\"SHA-256: \", and gives it {len(found)} times")
        else:
            stated[name] = found[0]
    if len(set(stated.values())) > 1:
        problems.append("the READMEs give different signing certificates: "
                        + ", ".join(f"{name} {digest[:16]}…" for name, digest in stated.items()))
    return problems


def main(argv=None):
    parser = argparse.ArgumentParser(description="Check what app catalogs read from this repository.")
    parser.add_argument("--sync", action="store_true", help="copy the screenshots from docs/images first")
    parser.add_argument("--root", default=str(ROOT), help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    problems = check(args.root, sync=args.sync)
    for problem in problems:
        print(f"  {problem}", file=sys.stderr)
    if problems:
        print(f"\n{len(problems)} problem(s) in what the app catalogs read", file=sys.stderr)
        return 1
    locales = sorted(p.name for p in (Path(args.root) / LISTING).iterdir() if p.is_dir())
    print(f"the catalog listing is consistent ({', '.join(locales)}; {len(SCREENSHOTS)} screenshots)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
