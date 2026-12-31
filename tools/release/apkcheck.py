#!/usr/bin/env python3
"""Check an APK before it is released.

A release cannot be taken back. Android only installs an update over a build
signed with the same key, and a file somebody has downloaded stays downloaded.
So what a release has to satisfy is read from the APK itself, not assumed from
the build that made it:

  - it is the app it claims to be: package, version name, version code
  - it is not debuggable and not test-only
  - it is signed by one signer, with schemes v1, v2 and v3 as the build file
    asks, and the certificate is the project's, the one README.md publishes
  - its signing block holds signatures and padding and nothing else. The
    Android Gradle plugin would otherwise add a list of the app's dependencies
    there, encrypted so that only Google can read it
    (a release made before the build file left that list out is checked
    against its own source with --built-from, and the list is then only named)
  - it can be the update of the last release: the same certificate as that
    APK, and a higher version code (--updates, given the last release's APK)
  - the commit recorded in it is the commit being released
  - what it stores uncompressed sits where Android wants it, so that it installs
  - no path below somebody's home directory ended up inside

Usage:

    apkcheck.py APK --certificate project --version-name 0.22.1 --version-code 38
    apkcheck.py APK --certificate project --updates anoterm-0.22.0.apk
    apkcheck.py APK --unsigned
    apkcheck.py APK --certificate <64 hex digits>     (a rehearsal's own key)
    apkcheck.py APK --certificate project --built-from CHECKOUT --revision COMMIT
                                    (a published release, against its own source)
    apkcheck.py APK --compare OTHER.apk      (the files inside, signatures apart)

Only the standard library is used. Verifying the signature needs `apksigner`,
which is part of the Android SDK's build tools.
"""
import argparse
import hashlib
import os
import re
import shutil
import struct
import subprocess
import sys
import zipfile
from pathlib import Path

import project

V2, V3, V3_1, PADDING = 0x7109871A, 0xF05368C0, 0x1B93AD61, 0x42726577
DEPENDENCIES = 0x504B4453
BLOCKS = {
    V2: "signature, scheme v2",
    V3: "signature, scheme v3",
    V3_1: "signature, scheme v3.1",
    PADDING: "padding",
    DEPENDENCIES: "the app's dependencies, encrypted for Google Play",
    0x2146444E: "Google Play's own metadata",
    0x6DFF800D: "source stamp",
    0x2B09189E: "source stamp",
}
ALLOWED_BLOCKS = {V2, V3, V3_1, PADDING}

RES_STRING_POOL, RES_XML, RES_XML_START_ELEMENT, RES_XML_RESOURCE_MAP = 0x0001, 0x0003, 0x0102, 0x0180
TYPE_STRING = 0x03
ATTR_NAME, ATTR_DEBUGGABLE, ATTR_MIN_SDK = 0x01010003, 0x0101000F, 0x0101020C
ATTR_VERSION_CODE, ATTR_VERSION_NAME = 0x0101021B, 0x0101021C
ATTR_TARGET_SDK, ATTR_TEST_ONLY = 0x01010270, 0x01010272

VCS_INFO = "META-INF/version-control-info.textproto"
ANDROID_VERSIONS = {24: "7.0", 26: "8.0", 28: "9", 29: "10", 30: "11", 31: "12", 33: "13", 34: "14", 35: "15", 36: "16"}


class ApkError(Exception):
    """The file cannot be read as an APK."""


# --- the signing block -------------------------------------------------------


def signing_block(data):
    """[(id, value)] of the APK signing block; [] when the file has none."""
    end = data.rfind(b"PK\x05\x06")
    if end < 0:
        raise ApkError("not a zip file: it has no end-of-central-directory record")
    directory = struct.unpack_from("<I", data, end + 16)[0]
    if directory < 32 or data[directory - 16:directory] != b"APK Sig Block 42":
        return []
    size = struct.unpack_from("<Q", data, directory - 24)[0]
    start = directory - size - 8
    if start < 0 or struct.unpack_from("<Q", data, start)[0] != size:
        raise ApkError("the signing block's two size fields disagree")
    entries, at, stop = [], start + 8, directory - 24
    while at < stop:
        length = struct.unpack_from("<Q", data, at)[0]
        ident = struct.unpack_from("<I", data, at + 8)[0]
        entries.append((ident, data[at + 12:at + 8 + length]))
        at += 8 + length
    return entries


def _prefixed(data, at):
    size = struct.unpack_from("<I", data, at)[0]
    return data[at + 4:at + 4 + size], at + 4 + size


def certificates(value):
    """SHA-256 of each signer's certificate in a v2 or v3 signature."""
    found = []
    signers, _ = _prefixed(value, 0)
    at = 0
    while at < len(signers):
        signer, at = _prefixed(signers, at)
        signed, _ = _prefixed(signer, 0)
        _digests, after = _prefixed(signed, 0)
        chain, _ = _prefixed(signed, after)
        first, _ = _prefixed(chain, 0)
        found.append(hashlib.sha256(first).hexdigest())
    return found


# --- AndroidManifest.xml -----------------------------------------------------


def _strings(chunk):
    header = struct.unpack_from("<H", chunk, 2)[0]
    count, _styles, flags, start = struct.unpack_from("<IIII", chunk, 8)
    out = []
    for offset in struct.unpack_from(f"<{count}I", chunk, header):
        at = start + offset
        if flags & 0x100:  # UTF-8: the length in characters, then in bytes
            at += 2 if chunk[at] & 0x80 else 1
            size = chunk[at]
            at += 1
            if size & 0x80:
                size = ((size & 0x7F) << 8) | chunk[at]
                at += 1
            out.append(chunk[at:at + size].decode("utf-8", "replace"))
        else:
            size = struct.unpack_from("<H", chunk, at)[0]
            at += 2
            if size & 0x8000:
                size = ((size & 0x7FFF) << 16) | struct.unpack_from("<H", chunk, at)[0]
                at += 2
            out.append(chunk[at:at + size * 2].decode("utf-16-le", "replace"))
    return out


def manifest(data):
    """What the binary AndroidManifest.xml says about the app."""
    if len(data) < 8 or struct.unpack_from("<H", data, 0)[0] != RES_XML:
        raise ApkError("AndroidManifest.xml is not in the binary XML format")
    out = {
        "package": None, "version_code": None, "version_name": None,
        "min_sdk": None, "target_sdk": None,
        "debuggable": False, "test_only": False, "permissions": [],
    }
    strings, ids = [], []
    at = struct.unpack_from("<H", data, 2)[0]
    while at + 8 <= len(data):
        kind, header, size = struct.unpack_from("<HHI", data, at)
        if size < 8:
            break
        chunk = data[at:at + size]
        at += size
        if kind == RES_STRING_POOL:
            strings = _strings(chunk)
        elif kind == RES_XML_RESOURCE_MAP:
            ids = list(struct.unpack_from(f"<{(size - header) // 4}I", chunk, header))
        elif kind == RES_XML_START_ELEMENT:
            element = strings[struct.unpack_from("<I", chunk, header + 4)[0]]
            first, each, count = struct.unpack_from("<HHH", chunk, header + 8)
            for index in range(count):
                _ns, name, raw, _size, _zero, kind_of, value = struct.unpack_from(
                    "<IIIHBBI", chunk, header + first + index * each
                )
                ident = ids[name] if name < len(ids) else None
                text = None
                if raw != 0xFFFFFFFF and raw < len(strings):
                    text = strings[raw]
                elif kind_of == TYPE_STRING and value < len(strings):
                    text = strings[value]
                if element == "manifest":
                    if ident == ATTR_VERSION_CODE:
                        out["version_code"] = value
                    elif ident == ATTR_VERSION_NAME:
                        out["version_name"] = text
                    elif ident is None and strings[name] == "package":
                        out["package"] = text
                elif element == "uses-sdk":
                    if ident == ATTR_MIN_SDK:
                        out["min_sdk"] = value
                    elif ident == ATTR_TARGET_SDK:
                        out["target_sdk"] = value
                elif element == "application":
                    if ident == ATTR_DEBUGGABLE:
                        out["debuggable"] = value != 0
                    elif ident == ATTR_TEST_ONLY:
                        out["test_only"] = value != 0
                elif element == "uses-permission" and ident == ATTR_NAME and text:
                    out["permissions"].append(text)
    return out


# --- apksigner ---------------------------------------------------------------


def _build_tools(sdk):
    def number(path):
        return tuple(int(part) for part in re.findall(r"\d+", path.name))

    folder = Path(sdk) / "build-tools"
    return sorted((p for p in folder.glob("*") if (p / "apksigner").is_file()), key=number)


def find_apksigner(explicit=None, root=project.ROOT):
    """The apksigner to use: the one named, the one on PATH, or the SDK's newest."""
    for candidate in (explicit, os.environ.get("APKSIGNER")):
        if candidate:
            return candidate
    sdks = [os.environ.get("ANDROID_HOME"), os.environ.get("ANDROID_SDK_ROOT")]
    local = Path(root) / "local.properties"
    if local.is_file():
        match = re.search(r"^sdk\.dir=(.+)$", local.read_text(encoding="utf-8", errors="replace"), re.M)
        if match:
            sdks.append(match.group(1).strip())
    sdks += [str(Path.home() / "Android/Sdk"), str(Path.home() / "Library/Android/sdk")]
    for sdk in sdks:
        if sdk and Path(sdk).is_dir():
            found = _build_tools(sdk)
            if found:
                return str(found[-1] / "apksigner")
    return shutil.which("apksigner")


def apksigner_report(tool, path, as_for_api=None):
    """What `apksigner verify` says about an APK.

    Only its verdict is relied on. Who signed is read from the APK's signing
    block (certificates() above), because the wording of the report has changed
    with every few versions of the tool: "Signer #1", "V3.0 Signer:",
    "Signer (minSdkVersion=24, ...)". Where the report can be read, its
    certificate is compared with the signing block's as a second opinion.

    The tool only looks at the schemes that the oldest Android the app runs on
    can use, so v1 is skipped for an app that needs Android 7.0. `as_for_api`
    makes it verify as for an older Android, which brings v1 in.
    """
    older = ["--min-sdk-version", str(as_for_api)] if as_for_api else []
    done = subprocess.run(
        [tool, "verify", "--verbose", "--print-certs", *older, str(path)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
    )
    said = done.stdout.splitlines() + done.stderr.splitlines()
    report = {
        "verifies": done.returncode == 0, "dn": None, "certificates": [],
        "errors": [l for l in said if l.startswith("ERROR")]
        or [l for l in done.stderr.splitlines() if l and not l.startswith(("Picked up ", "WARNING"))],
    }
    for line in done.stdout.splitlines():
        signer = re.match(r"(?!Source Stamp)[^:]*Signer.*? ?certificate (DN|SHA-256 digest): (.+)$", line)
        if signer and signer.group(1) == "DN":
            report["dn"] = report["dn"] or signer.group(2)
        elif signer and signer.group(2).strip().lower() not in report["certificates"]:
            report["certificates"].append(signer.group(2).strip().lower())
    return report


# --- what is inside ----------------------------------------------------------


def _wide(text):
    """A pattern for `text` as UTF-8 or as UTF-16: resources hold both."""
    return b"".join(re.escape(bytes([byte])) + b"\\x00?" for byte in text)


HOME_PATH = re.compile(
    b"(?<![A-Za-z0-9._~-])(?:" + _wide(b"/home/") + b"|" + _wide(b"/Users/") + b"|[A-Za-z]\\x00?"
    + _wide(b":\\Users\\") + b")(?:[A-Za-z0-9._-]\\x00?){1,40}"
)


def home_paths(archive):
    """[(file in the APK, path)] for every path below a home directory."""
    found = []
    for name in archive.namelist():
        for match in HOME_PATH.finditer(archive.read(name)):
            found.append((name, match.group(0).replace(b"\x00", b"").decode("ascii", "replace")))
    return found


def misplaced(path, archive):
    """Sentences about entries stored where Android cannot use them.

    Android maps uncompressed entries straight from the file. They have to start
    on a multiple of 4 bytes, native libraries on a multiple of the page size
    (16 KB on the newest devices), and from Android 11 on resources.arsc may not
    be compressed at all. Signing an APK after the build can move entries.
    """
    data = Path(path).read_bytes()
    found = []
    for info in archive.infolist():
        if info.filename == "resources.arsc" and info.compress_type != zipfile.ZIP_STORED:
            found.append("resources.arsc is compressed, and Android 11 and later refuse to install that")
        if info.compress_type != zipfile.ZIP_STORED:
            continue
        name_size, extra_size = struct.unpack_from("<HH", data, info.header_offset + 26)
        start = info.header_offset + 30 + name_size + extra_size
        library = info.filename.startswith("lib/") and info.filename.endswith(".so")
        if library and start % 16384:
            found.append(f"{info.filename} does not start on a multiple of 16384 bytes, "
                         "so phones with 16 KB memory pages cannot load it")
        elif start % 4:
            found.append(f"{info.filename} does not start on a multiple of 4 bytes, "
                         "and Android 11 and later refuse to install that")
    return found


SIGNATURE_FILE = re.compile(r"META-INF/([^/]+\.(SF|RSA|DSA|EC)|MANIFEST\.MF)$")


def entries(path):
    """{name: SHA-256} of every file in the APK, the signature's own files apart."""
    with zipfile.ZipFile(path) as archive:
        return {name: hashlib.sha256(archive.read(name)).hexdigest()
                for name in archive.namelist() if not SIGNATURE_FILE.match(name)}


def contents(path):
    """One SHA-256 over every file in the APK, the signature's own files apart.

    Two APKs built from the same source with the same tools give the same
    value, whichever key signed them and however they were signed. It is how
    a build made elsewhere is compared with a published one.
    """
    total = hashlib.sha256()
    for name, digest in sorted(entries(path).items()):
        total.update(name.encode("utf-8") + b"\0" + bytes.fromhex(digest))
    return total.hexdigest()


def compare(path, other, shown=12):
    """(same, sentences): the files inside two APKs, their signatures apart."""
    mine, theirs = entries(path), entries(other)
    changed = sorted(name for name in mine.keys() & theirs.keys() if mine[name] != theirs[name])
    found = []
    for what, names in ((f"{len(changed)} of {len(mine)} files differ", changed),
                        (f"only in {Path(path).name}", sorted(mine.keys() - theirs.keys())),
                        (f"only in {Path(other).name}", sorted(theirs.keys() - mine.keys()))):
        if names:
            more = f", and {len(names) - shown} more" if len(names) > shown else ""
            found.append(f"{what}: {', '.join(names[:shown])}{more}")
    if found:
        return False, found
    return True, [f"the same {len(mine)} files with the same contents: SHA-256 {contents(path)}"]


def describe(path):
    """What an APK says about itself: the app, the version, whose certificate signed it."""
    data = Path(path).read_bytes()
    try:
        with zipfile.ZipFile(path) as archive:
            about = manifest(archive.read("AndroidManifest.xml"))
        signers = {
            digest for ident, value in signing_block(data) if ident in (V2, V3) for digest in certificates(value)
        }
    except (ApkError, zipfile.BadZipFile, KeyError, struct.error, IndexError) as error:
        raise ApkError(f"{Path(path).name} cannot be read as an APK: {error}") from None
    return {
        "path": str(path), "package": about["package"], "name": about["version_name"],
        "code": about["version_code"], "min_sdk": about["min_sdk"], "certificates": sorted(signers),
        "label": f"{about['version_name']} ({about['version_code']})",
    }


def as_update(new, last):
    """[(passed, sentence)]: can `new` go out as the update of `last`? Both are from describe()."""
    if last["package"] != new["package"]:
        return [(False, f"{Path(last['path']).name} is {last['package']}, another app, so it is no last release of this one")]
    found = []
    if not last["certificates"] or last["certificates"] != new["certificates"]:
        found.append((False, f"the last release, {last['label']}, is signed with the certificate "
                             f"{', '.join(last['certificates']) or 'none'}, and this APK with "
                             f"{', '.join(new['certificates']) or 'none'}: nobody who has the app could "
                             "install it as an update"))
    if new["code"] is None or last["code"] is None or new["code"] <= last["code"]:
        found.append((False, f"its version code, {new['code']}, is not higher than that of the last release, "
                             f"{last['label']}: neither Android nor an app catalog would take it for an update. "
                             f"Raise versionCode in {project.BUILD_FILE}"))
    return found or [(True, f"an update of the last release, {last['label']}: the same certificate "
                            "and a higher version code")]


def forbidden(archive, words):
    """[(file in the APK, word)] for every given word found, in either encoding."""
    found = []
    for name in archive.namelist():
        data = archive.read(name)
        for word in words:
            if word.encode("utf-8") in data or word.encode("utf-16-le") in data:
                found.append((name, word))
    return found


# --- the checks --------------------------------------------------------------


def inspect(path, unsigned=False, certificate=None, version_name=None, version_code=None,
            revision=None, apksigner=None, forbid=(), package=project.PACKAGE, updates=None,
            tolerate=()):
    """[(passed, sentence)] for one APK.

    `updates` is the path of the last release's APK. `tolerate` names what the
    signing block may hold beside signatures, for a release whose own build
    file did not leave it out.
    """
    results = []

    def say(passed, text):
        results.append((bool(passed), text))

    data = Path(path).read_bytes()
    try:
        archive = zipfile.ZipFile(path)
        names = set(archive.namelist())
        if "AndroidManifest.xml" not in names or "classes.dex" not in names:
            raise ApkError("it has no AndroidManifest.xml or no classes.dex")
        about = manifest(archive.read("AndroidManifest.xml"))
        blocks = signing_block(data)
    except (ApkError, zipfile.BadZipFile, struct.error, IndexError) as error:
        say(False, f"cannot be read as an APK: {error}")
        return results

    identity = f"{about['package']} {about['version_name']} ({about['version_code']})"
    wrong = []
    if about["package"] != package:
        wrong.append(f"the package should be {package}")
    if version_name is not None and about["version_name"] != version_name:
        wrong.append(f"the version name should be {version_name}")
    if version_code is not None and about["version_code"] != version_code:
        wrong.append(f"the version code should be {version_code}")
    android = ANDROID_VERSIONS.get(about["min_sdk"])
    runs_on = f"Android {android} or later" if android else f"API {about['min_sdk']} or later"
    say(not wrong, identity + (": " + "; ".join(wrong) if wrong else f", for {runs_on}"))

    flags = [name for name, key in (("debuggable", "debuggable"), ("test-only", "test_only")) if about[key]]
    say(not flags, "it is " + " and ".join(flags) if flags else "not debuggable, not test-only")

    signature_files = sorted(n for n in names if SIGNATURE_FILE.match(n) and not n.endswith(".MF"))
    if unsigned:
        signed = bool(blocks) or bool(signature_files)
        say(not signed, "it carries a signature, and should not yet" if signed else "unsigned, as expected here")
    else:
        try:
            signers = {ident: certificates(value) for ident, value in blocks if ident in (V2, V3)}
        except (struct.error, IndexError):
            signers = None
        tool = apksigner or find_apksigner()
        if signers is None:
            say(False, "the signatures in the signing block cannot be read")
        elif not tool:
            say(False, "apksigner was not found, so the signature could not be verified. "
                       "It is in the Android SDK's build-tools folder: pass --apksigner PATH")
        else:
            report = apksigner_report(tool, path)
            if not report["verifies"]:
                detail = "; ".join(report["errors"][:3]) or "apksigner gave no reason"
                say(False, f"the signature does not verify: {detail}")
            else:
                wrong = []
                for ident, name in ((V2, "v2"), (V3, "v3")):
                    if ident not in signers:
                        wrong.append(f"scheme {name} is missing")
                    elif len(signers[ident]) != 1:
                        wrong.append(f"scheme {name} has {len(signers[ident])} signers instead of one")
                # The app needs Android 7.0, which reads v2, so the tool has not looked at
                # v1 yet. The build file asks for v1 all the same, for installers that
                # still read it, and every published release carries it.
                older = apksigner_report(tool, path, as_for_api=21)
                if not signature_files or not older["verifies"]:
                    wrong.append("scheme v1, which app/build.gradle.kts asks for beside v2 and v3, is missing "
                                 "or does not verify" + (": " + older["errors"][0] if older["errors"] else ""))
                who = f": {report['dn']}" if report["dn"] else ""
                say(not wrong, "; ".join(wrong) if wrong else f"signed by one signer, schemes v1, v2 and v3{who}")

                inside = sorted({digest for found in signers.values() for digest in found})
                if len(inside) != 1:
                    say(False, "no certificate is in the signing block" if not inside else
                        f"the signing block holds {len(inside)} different certificates, and a release has one")
                elif report["certificates"] and report["certificates"] != inside:
                    say(False, f"apksigner reports the certificate {', '.join(report['certificates'])}, "
                               f"and the signing block holds {inside[0]}")
                elif certificate is not None:
                    same = inside[0] == certificate
                    say(same, f"the certificate is the expected one: {certificate}" if same else
                        f"the certificate is {inside[0]}, not the expected {certificate}. "
                        "An update signed with another key cannot be installed over the app people have")
                else:
                    say(True, f"certificate {inside[0]} (not compared with anything)")

    if updates and not unsigned:
        try:
            results.extend(as_update(describe(path), describe(updates)))
        except (ApkError, OSError) as error:
            say(False, f"could not be compared with the last release: {error}")

    extra = [ident for ident, _ in blocks if ident not in ALLOWED_BLOCKS]
    if blocks or not unsigned:
        refused = [ident for ident in extra if ident not in tolerate]
        named = ", ".join(BLOCKS.get(i, f"an unknown entry 0x{i:08x}") for i in refused or extra)
        if refused:
            say(False, "the signing block also holds: " + named)
        elif extra:
            say(True, f"(the signing block also holds {named}: the build file of this version "
                      "did not leave that out)")
        else:
            say(True, "the signing block holds signatures and padding only")

    recorded = None
    if VCS_INFO in names:
        match = re.search(r'revision: "([0-9a-f]{40})"', archive.read(VCS_INFO).decode("utf-8", "replace"))
        recorded = match.group(1) if match else None
    if revision is not None:
        if recorded is None:
            say(True, "no commit is recorded in it, so that could not be compared")
        else:
            say(recorded == revision, f"built from commit {recorded}" if recorded == revision else
                f"it records commit {recorded}, but {revision} is being released. Build again from that commit")
    elif recorded:
        say(True, f"records commit {recorded}")

    astray = misplaced(path, archive)
    say(not astray, "; ".join(astray[:4]) if astray else "what is stored uncompressed is aligned")

    paths = home_paths(archive)
    words = forbidden(archive, [w for w in forbid if w])
    if paths or words:
        shown = [f"{path} in {name}" for name, path in paths[:5]] + [f"a forbidden word in {name}" for name, _ in words[:5]]
        say(False, "something personal is inside: " + "; ".join(shown))
    else:
        say(True, f"no home-directory path inside ({len(names)} files looked at)")
    return results


def annotation(level, title, text):
    """A line that makes GitHub Actions show `text` on the run's page."""
    text = text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    title = title.replace("%", "%25").replace(":", "%3A").replace(",", "%2C")
    return f"::{level} title={title}::{text}"


def report(path, results, out=None):
    out = out or sys.stdout
    data = Path(path).read_bytes()
    lines = [f"{Path(path).name}: {len(data):,} bytes, SHA-256 {hashlib.sha256(data).hexdigest()}"]
    try:
        lines.append(f"  the files inside, signature apart: SHA-256 {contents(path)}")
    except (zipfile.BadZipFile, KeyError, OSError):
        pass
    lines += [f"  {'ok  ' if passed else 'FAIL'}  {text}" for passed, text in results]
    print("\n".join(lines), file=out)
    passed = all(ok for ok, _ in results)
    if os.environ.get("GITHUB_ACTIONS") == "true":
        print(annotation("notice" if passed else "error", "The APK, checked", "\n".join(lines)), file=out)
    return passed


def main(argv=None):
    parser = argparse.ArgumentParser(description="Check an APK before it is released.")
    parser.add_argument("apk")
    parser.add_argument("--unsigned", action="store_true", help="the APK must not be signed yet")
    parser.add_argument("--certificate", help="'project' for the one in README.md, or 64 hex digits")
    parser.add_argument("--version-name")
    parser.add_argument("--version-code", type=int)
    parser.add_argument("--revision", help="the commit the APK must have been built from")
    parser.add_argument("--updates", metavar="LAST-RELEASE.apk",
                        help="the APK of the last release: this one must be signed with the same "
                             "certificate and have a higher version code")
    parser.add_argument("--built-from", metavar="CHECKOUT",
                        help="a folder with the build file of the commit the APK was built from: the "
                             "version is read from it, and whether the dependency list is left out")
    parser.add_argument("--compare", metavar="OTHER.apk",
                        help="only compare the files inside with those of another APK, signatures apart")
    parser.add_argument("--apksigner", help="path of apksigner, if it is not found by itself")
    parser.add_argument("--forbid", action="append", default=[],
                        help="a word that must not occur inside (may be given more than once)")
    args = parser.parse_args(argv)

    if args.compare:
        try:
            same, found = compare(args.apk, args.compare)
        except (zipfile.BadZipFile, OSError) as error:
            print(f"The two could not be compared: {error}", file=sys.stderr)
            return 2
        text = "\n".join([f"{Path(args.apk).name} and {Path(args.compare).name}, "
                          "the files inside, signatures apart:"] + ["  " + line for line in found])
        print(text)
        if os.environ.get("GITHUB_ACTIONS") == "true":
            print(annotation("notice" if same else "warning", "Two APKs, compared", text))
        return 0 if same else 1

    name, code, tolerate = args.version_name, args.version_code, ()
    if args.built_from:
        try:
            at_name, at_code = project.version(args.built_from)
            if not project.leaves_out_dependency_list(args.built_from):
                tolerate = (DEPENDENCIES,)
        except (project.ProjectError, OSError) as error:
            parser.error(f"--built-from {args.built_from}: {error}")
        name = name or at_name
        code = at_code if code is None else code

    certificate = args.certificate
    if certificate == "project":
        certificate = project.certificate()
    elif certificate:
        certificate = certificate.replace(":", "").lower()
        if not re.fullmatch(r"[0-9a-f]{64}", certificate):
            parser.error("--certificate takes 'project' or the 64 hex digits of a SHA-256")
    forbid = args.forbid + [w for w in os.environ.get("ANOTERM_RELEASE_FORBID", "").split(",") if w.strip()]

    results = inspect(
        args.apk, unsigned=args.unsigned, certificate=certificate,
        version_name=name, version_code=code, revision=args.revision,
        apksigner=args.apksigner, forbid=forbid, updates=args.updates, tolerate=tolerate,
    )
    return 0 if report(args.apk, results) else 1


if __name__ == "__main__":
    sys.exit(main())
