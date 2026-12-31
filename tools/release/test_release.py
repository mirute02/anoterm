"""Tests for the release tools. Run: python3 -m unittest discover -s tools/release"""
import contextlib
import datetime
import hashlib
import io
import os
import stat
import struct
import subprocess
import tempfile
import unittest
import zipfile
from unittest import mock
from pathlib import Path

import apkcheck
import project
import release

HERE = Path(__file__).resolve().parent
MANIFEST = (HERE / "testdata" / "AndroidManifest-0.22.0.bin").read_bytes()
PINNED = "7e1677c2e1094ca36b9584990beabb2fb1668b327417ead3b0993ec1b99bbbdb"
TODAY = datetime.date(2026, 12, 24)

BUILD_FILE = '''android {
  defaultConfig {
    applicationId = "app.anoterm"
    versionCode = 38
    versionName = "0.22.1"
  }
}
'''
CHANGELOG = '''# 更新履歴

## 0.22.1 — 2026-12-24

- **時計が読めなかったのを直した。** 続きの
  説明
- もう 1 つ

## 0.22.0 — 2026-09-14

- 前の版
'''
README = f'''# AnoTerm

```
CN=AnoTerm, OU=AnoTerm, O=AnoTerm, C=JP
SHA-256: {PINNED}
```
'''


def tree(folder, build=BUILD_FILE, changelog=CHANGELOG, readme=README):
    root = Path(folder)
    (root / "app").mkdir(parents=True, exist_ok=True)
    (root / "app/build.gradle.kts").write_text(build, encoding="utf-8")
    (root / "CHANGELOG.md").write_text(changelog, encoding="utf-8")
    (root / "README.md").write_text(readme, encoding="utf-8")
    return root


class ProjectTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)

    def test_version_is_read_from_the_build_file(self):
        self.assertEqual(project.version(tree(self.folder.name)), ("0.22.1", 38))

    def test_a_build_file_without_one_version_is_refused(self):
        for build in ("android {}", BUILD_FILE + BUILD_FILE):
            with self.assertRaises(project.ProjectError):
                project.version(tree(self.folder.name, build=build))

    def test_the_changelog_has_to_start_with_the_version(self):
        root = tree(self.folder.name)
        date, body = project.changelog_entry("0.22.1", root)
        self.assertEqual(date, "2026-12-24")
        self.assertTrue(body.startswith("- **時計が読めなかったのを直した。**"))
        self.assertNotIn("前の版", body)
        with self.assertRaises(project.ProjectError) as raised:
            project.changelog_entry("0.23.0", root)
        self.assertIn("starts with 0.22.1", str(raised.exception))

    def test_an_empty_section_is_refused(self):
        root = tree(self.folder.name, changelog="## 0.22.1 — 2026-12-24\n\n## 0.22.0 — 2026-09-14\n\n- x\n")
        with self.assertRaises(project.ProjectError):
            project.changelog_entry("0.22.1", root)

    def test_the_certificate_is_the_one_line_in_the_readme(self):
        self.assertEqual(project.certificate(tree(self.folder.name)), PINNED)
        for readme in ("# AnoTerm\n", README + README):
            with self.assertRaises(project.ProjectError):
                project.certificate(tree(self.folder.name, readme=readme))

    def test_the_build_file_says_whether_the_dependency_list_is_left_out(self):
        block = "android {\n  dependenciesInfo {\n    %s\n  }\n}\n"
        self.assertFalse(project.leaves_out_dependency_list(tree(self.folder.name)))
        for line, left_out in (("includeInApk = false", True), ("includeInApk = true", False),
                               ("// includeInApk = false", False), ("includeInBundle = false", False)):
            root = tree(self.folder.name, build=BUILD_FILE + block % line)
            self.assertEqual(project.leaves_out_dependency_list(root), left_out, line)

    def test_this_repository_leaves_the_dependency_list_out(self):
        # apkcheck.py refuses a release that carries it, so the build file has to say so.
        self.assertTrue(project.leaves_out_dependency_list())

    def test_the_title_takes_the_bold_lead_when_it_is_short(self):
        self.assertEqual(project.release_title("0.22.1", "- **直した。** 続き"), "0.22.1 — 直した")
        self.assertEqual(project.release_title("0.22.1", "- ただの項目"), "v0.22.1")
        self.assertEqual(project.release_title("0.22.1", "- **" + "長" * 61 + "**"), "v0.22.1")

    def test_the_notes_end_with_how_to_check_the_apk(self):
        notes = project.release_notes("0.22.1", tree(self.folder.name))
        self.assertTrue(notes.startswith("- **時計が読めなかったのを直した。**"))
        self.assertIn("7e:16:77:c2:", notes)
        self.assertIn("apksigner verify --print-certs anoterm-0.22.1.apk", notes)


def prefixed(data):
    return struct.pack("<I", len(data)) + data


def signature(*certificates):
    """A v2 or v3 signature with one signer for each certificate given."""
    signers = b""
    for certificate in certificates:
        signed = prefixed(b"") + prefixed(prefixed(certificate)) + prefixed(b"")
        signers += prefixed(prefixed(signed) + prefixed(b"") + prefixed(b"key"))
    return prefixed(signers)


def archive(files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as out:
        for name, data in files.items():
            out.writestr(name, data)
    return buffer.getvalue()


def with_block(data, entries, lie_about_size=False):
    end = data.rfind(b"PK\x05\x06")
    directory = struct.unpack_from("<I", data, end + 16)[0]
    pairs = b"".join(struct.pack("<QI", len(value) + 4, ident) + value for ident, value in entries)
    size = len(pairs) + 24
    block = struct.pack("<Q", size + lie_about_size) + pairs + struct.pack("<Q", size) + b"APK Sig Block 42"
    out = bytearray(data[:directory] + block + data[directory:])
    struct.pack_into("<I", out, end + len(block) + 16, directory + len(block))
    return bytes(out)


def vcs_info(revision):
    return 'repositories {\n  system: GIT\n  local_root_path: "$PROJECT_DIR"\n  revision: "%s"\n}\n' % revision


FILES = {"AndroidManifest.xml": MANIFEST, "classes.dex": b"dex\n035\x00" + b"\x00" * 64}


def manifest_with_code(code):
    """The published manifest, saying another version code than its 37."""
    as_stored = struct.pack("<HBBI", 8, 0, 0x10, 37)  # a decimal integer, in the binary XML
    assert MANIFEST.count(as_stored) == 1
    return MANIFEST.replace(as_stored, struct.pack("<HBBI", 8, 0, 0x10, code))
COMMIT = "a1b2f78f1a03d1b8dcc08a20e5fa1aa3aeb16604"


class SigningBlockTest(unittest.TestCase):
    def test_a_plain_zip_has_none(self):
        self.assertEqual(apkcheck.signing_block(archive(FILES)), [])

    def test_entries_are_listed_in_order(self):
        data = with_block(archive(FILES), [(apkcheck.V2, b"two"), (0x504B4453, b"dependencies")])
        self.assertEqual(apkcheck.signing_block(data), [(apkcheck.V2, b"two"), (0x504B4453, b"dependencies")])
        self.assertEqual(zipfile.ZipFile(io.BytesIO(data)).read("classes.dex"), FILES["classes.dex"])

    def test_a_damaged_block_is_an_error(self):
        with self.assertRaises(apkcheck.ApkError):
            apkcheck.signing_block(with_block(archive(FILES), [(apkcheck.V2, b"two")], lie_about_size=True))
        with self.assertRaises(apkcheck.ApkError):
            apkcheck.signing_block(b"this is not a zip file")

    def test_the_certificate_of_each_signer_is_found(self):
        self.assertEqual(apkcheck.certificates(signature(b"certificate")), [hashlib.sha256(b"certificate").hexdigest()])


class ManifestTest(unittest.TestCase):
    def test_the_published_manifest_is_read(self):
        about = apkcheck.manifest(MANIFEST)
        self.assertEqual(about["package"], "app.anoterm")
        self.assertEqual((about["version_name"], about["version_code"]), ("0.22.0", 37))
        self.assertEqual((about["min_sdk"], about["target_sdk"]), (24, 36))
        self.assertFalse(about["debuggable"] or about["test_only"])
        self.assertIn("android.permission.INTERNET", about["permissions"])
        self.assertEqual(len(about["permissions"]), 8)

    def test_text_is_not_a_manifest(self):
        with self.assertRaises(apkcheck.ApkError):
            apkcheck.manifest(b"<manifest/>")


class HomePathTest(unittest.TestCase):
    def found(self, data):
        return [m.group(0).replace(b"\x00", b"").decode() for m in apkcheck.HOME_PATH.finditer(data)]

    def test_paths_below_a_home_directory_are_found(self):
        self.assertEqual(self.found(b'root: "/home/alice/work/app"'), ["/home/alice"])
        self.assertEqual(self.found(b"at /Users/bob.smith/src"), ["/Users/bob.smith"])
        self.assertEqual(self.found(b"C:\\Users\\carol\\AppData"), ["C:\\Users\\carol"])
        self.assertEqual(self.found("x /home/dave/y".encode("utf-16-le")), ["/home/dave"])

    def test_addresses_and_other_words_are_left_alone(self):
        self.assertEqual(self.found(b"https://example.com/home/index.html"), [])
        self.assertEqual(self.found(b"see /homepage and ~/home/ and /home/"), [])
        self.assertEqual(self.found(b"chacha20-poly1305@openssh.com"), [])


class InspectTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)

    def apk(self, data):
        path = Path(self.folder.name) / "app.apk"
        path.write_bytes(data)
        return path

    def apksigner(self, certificate, verifies=True, v1=True, name="Signer #1"):
        """A stand-in for the real tool: its exit status, and a report in one of its wordings.

        With v1=False it refuses, as the real one does, once it is asked to
        verify as for an Android that only reads v1.
        """
        path = Path(self.folder.name) / "apksigner"
        lines = [
            "Verifies",
            "Verified using v2 scheme (APK Signature Scheme v2): true",
            "Number of signers: 1",
            f"{name} certificate DN: CN=AnoTerm, OU=AnoTerm, O=AnoTerm, L=Unknown, ST=Unknown, C=JP",
            f"{name} certificate SHA-256 digest: {certificate}",
            f"{name} certificate SHA-1 digest: 0123456789abcdef0123456789abcdef01234567",
            f"{name} key algorithm: RSA",
            f"{name} public key SHA-256 digest: " + "9" * 64,
        ]
        refuse = "echo DOES NOT VERIFY\necho 'ERROR: %s' >&2\nexit 1\n"
        body = "#!/bin/sh\n"
        if not verifies:
            body += refuse % "no signature"
        if not v1:
            body += 'case " $* " in *" --min-sdk-version 21 "*)\n' + refuse % "Missing META-INF/MANIFEST.MF" + ";; esac\n"
        path.write_text(body + "cat <<'REPORT'\n" + "\n".join(lines) + "\nREPORT\n")
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
        return str(path)

    def failures(self, results):
        return [text for passed, text in results if not passed]

    def signed(self, certificate=b"the project's certificate", extra=(), revision=COMMIT,
               v1=True, v3=True, second=None):
        """(an APK signed the way the releases are, the SHA-256 of its certificate)"""
        files = dict(FILES, **{apkcheck.VCS_INFO: vcs_info(revision)})
        if v1:
            files.update({"META-INF/MANIFEST.MF": b"Manifest-Version: 1.0\n",
                          "META-INF/CERT.SF": b"sf", "META-INF/CERT.RSA": b"rsa"})
        certificates = [certificate] + ([second] if second else [])
        blocks = [(apkcheck.V2, signature(*certificates))]
        if v3:
            blocks.append((apkcheck.V3, signature(*certificates)))
        blocks += [(apkcheck.PADDING, b"\x00" * 16)] + list(extra)
        return self.apk(with_block(archive(files), blocks)), hashlib.sha256(certificate).hexdigest()

    def test_an_unsigned_build_passes_as_unsigned(self):
        files = dict(FILES, **{apkcheck.VCS_INFO: vcs_info(COMMIT)})
        results = apkcheck.inspect(self.apk(archive(files)), unsigned=True, version_name="0.22.0",
                                   version_code=37, revision=COMMIT)
        self.assertEqual(self.failures(results), [])

    def test_a_signed_build_is_not_unsigned(self):
        path, _ = self.signed()
        self.assertIn("it carries a signature, and should not yet", self.failures(apkcheck.inspect(path, unsigned=True)))

    def test_the_release_that_is_expected_passes(self):
        path, digest = self.signed()
        results = apkcheck.inspect(path, certificate=digest, version_name="0.22.0", version_code=37,
                                   revision=COMMIT, apksigner=self.apksigner(digest))
        self.assertEqual(self.failures(results), [])
        self.assertEqual(len(results), 8)

    def test_another_version_is_refused(self):
        path, digest = self.signed()
        failed = self.failures(apkcheck.inspect(path, certificate=digest, version_name="0.22.1",
                                                version_code=38, apksigner=self.apksigner(digest)))
        self.assertEqual(len(failed), 1)
        self.assertIn("the version name should be 0.22.1; the version code should be 38", failed[0])

    def test_newer_tools_name_the_signer_differently(self):
        path, digest = self.signed()
        # "V3.0 Signer:" is what the build tools on GitHub's machines print (December 2026)
        for name in ("V3.0 Signer:", "Signer (minSdkVersion=24, maxSdkVersion=2147483647)", "V2 Signer #1"):
            results = apkcheck.inspect(path, certificate=digest, apksigner=self.apksigner(digest, name=name))
            self.assertEqual(self.failures(results), [], name)
            self.assertIn((True, f"the certificate is the expected one: {digest}"), results)
            self.assertIn((True, "signed by one signer, schemes v1, v2 and v3: CN=AnoTerm, OU=AnoTerm, "
                                 "O=AnoTerm, L=Unknown, ST=Unknown, C=JP"), results)

    def test_a_source_stamp_is_not_taken_for_the_signer(self):
        path, digest = self.signed()
        tool = Path(self.apksigner(digest))
        stamp = "Source Stamp Signer certificate SHA-256 digest: " + "5" * 64
        tool.write_text(tool.read_text().replace("\nREPORT\n", "\n" + stamp + "\nREPORT\n", 1))
        self.assertEqual(self.failures(apkcheck.inspect(path, certificate=digest, apksigner=str(tool))), [])

    def test_a_wording_of_the_report_that_is_not_known_does_not_matter(self):
        # who signed is read from the APK; the tool is only asked whether it verifies
        path, digest = self.signed()
        results = apkcheck.inspect(path, certificate=digest, apksigner=self.apksigner(digest, name="Unterzeichner 1"))
        self.assertEqual(self.failures(results), [])
        self.assertIn((True, "signed by one signer, schemes v1, v2 and v3"), results)
        self.assertIn((True, f"the certificate is the expected one: {digest}"), results)

    def test_another_key_is_refused(self):
        path, digest = self.signed(certificate=b"somebody else's")
        failed = self.failures(apkcheck.inspect(path, certificate=PINNED, apksigner=self.apksigner(digest)))
        self.assertEqual(len(failed), 1)
        self.assertIn(f"the certificate is {digest}, not the expected {PINNED}", failed[0])

    def test_the_tool_and_the_signing_block_have_to_name_the_same_certificate(self):
        path, digest = self.signed(certificate=b"somebody else's")
        failed = self.failures(apkcheck.inspect(path, certificate=PINNED, apksigner=self.apksigner(PINNED)))
        self.assertEqual(failed, [f"apksigner reports the certificate {PINNED}, and the signing block holds {digest}"])

    def test_a_signature_that_does_not_verify_is_refused(self):
        path, digest = self.signed()
        failed = self.failures(apkcheck.inspect(path, certificate=digest, apksigner=self.apksigner(digest, verifies=False)))
        self.assertEqual(failed, ["the signature does not verify: ERROR: no signature"])

    def test_a_missing_scheme_is_refused(self):
        path, digest = self.signed(v3=False)
        failed = self.failures(apkcheck.inspect(path, certificate=digest, apksigner=self.apksigner(digest)))
        self.assertEqual(failed, ["scheme v3 is missing"])

    def test_two_signers_are_refused(self):
        path, digest = self.signed(second=b"a second signer")
        failed = self.failures(apkcheck.inspect(path, certificate=digest, apksigner=self.apksigner(digest)))
        self.assertEqual(failed, [
            "scheme v2 has 2 signers instead of one; scheme v3 has 2 signers instead of one",
            "the signing block holds 2 different certificates, and a release has one",
        ])

    def test_the_v1_signature_the_build_file_asks_for_has_to_be_there(self):
        path, digest = self.signed()
        passed = apkcheck.inspect(path, certificate=digest, apksigner=self.apksigner(digest))
        self.assertIn((True, "signed by one signer, schemes v1, v2 and v3: CN=AnoTerm, OU=AnoTerm, "
                             "O=AnoTerm, L=Unknown, ST=Unknown, C=JP"), passed)
        without, digest = self.signed(v1=False)
        for tool in (self.apksigner(digest, v1=False), self.apksigner(digest)):
            failed = self.failures(apkcheck.inspect(without, certificate=digest, apksigner=tool))
            self.assertEqual(len(failed), 1)
            self.assertIn("scheme v1, which app/build.gradle.kts asks for", failed[0])
        present, digest = self.signed()
        failed = self.failures(apkcheck.inspect(present, certificate=digest, apksigner=self.apksigner(digest, v1=False)))
        self.assertEqual(failed, ["scheme v1, which app/build.gradle.kts asks for beside v2 and v3, is missing or "
                                  "does not verify: ERROR: Missing META-INF/MANIFEST.MF"])

    def test_a_signing_block_that_cannot_be_read_is_refused(self):
        files = dict(FILES, **{"META-INF/CERT.SF": b"sf"})
        path = self.apk(with_block(archive(files), [(apkcheck.V2, b"\x05\x00\x00"), (apkcheck.V3, signature(b"c"))]))
        failed = self.failures(apkcheck.inspect(path, apksigner=self.apksigner("0" * 64)))
        self.assertEqual(failed, ["the signatures in the signing block cannot be read"])

    def release(self, name, code=37, certificate=b"the project's certificate"):
        files = dict(FILES, **{"AndroidManifest.xml": manifest_with_code(code), "META-INF/MANIFEST.MF": b"m",
                               "META-INF/CERT.SF": b"sf", "META-INF/CERT.RSA": b"rsa"})
        blocks = [(apkcheck.V2, signature(certificate)), (apkcheck.V3, signature(certificate))]
        path = Path(self.folder.name) / name
        path.write_bytes(with_block(archive(files), blocks))
        return path, hashlib.sha256(certificate).hexdigest()

    def test_an_update_of_the_last_release_has_its_certificate_and_a_higher_version_code(self):
        last, digest = self.release("anoterm-0.22.0.apk", code=37)
        new, _ = self.release("new.apk", code=38)
        results = apkcheck.inspect(new, certificate=digest, apksigner=self.apksigner(digest), updates=last)
        self.assertEqual(self.failures(results), [])
        self.assertIn((True, "an update of the last release, 0.22.0 (37): the same certificate "
                             "and a higher version code"), results)

    def test_a_version_code_that_was_not_raised_is_no_update(self):
        last, digest = self.release("anoterm-0.22.0.apk", code=38)
        for code in (38, 37):
            new, _ = self.release("new.apk", code=code)
            failed = self.failures(apkcheck.inspect(new, certificate=digest, apksigner=self.apksigner(digest), updates=last))
            self.assertEqual(failed, [f"its version code, {code}, is not higher than that of the last release, "
                                      "0.22.0 (38): neither Android nor an app catalog would take it for an update. "
                                      "Raise versionCode in app/build.gradle.kts"])

    def test_another_key_than_the_last_release_is_no_update(self):
        last, theirs = self.release("anoterm-0.22.0.apk", code=37, certificate=b"the key people have")
        new, mine = self.release("new.apk", code=38)
        failed = self.failures(apkcheck.inspect(new, certificate=mine, apksigner=self.apksigner(mine), updates=last))
        self.assertEqual(failed, [f"the last release, 0.22.0 (37), is signed with the certificate {theirs}, and this "
                                  f"APK with {mine}: nobody who has the app could install it as an update"])

    def test_a_last_release_that_cannot_be_read_is_said(self):
        new, digest = self.release("new.apk", code=38)
        notes = Path(self.folder.name) / "anoterm-0.22.0.apk"
        notes.write_text("not an APK")
        failed = self.failures(apkcheck.inspect(new, certificate=digest, apksigner=self.apksigner(digest), updates=notes))
        self.assertEqual(len(failed), 1)
        self.assertIn("could not be compared with the last release: anoterm-0.22.0.apk cannot be read as an APK", failed[0])
        missing = Path(self.folder.name) / "gone.apk"
        failed = self.failures(apkcheck.inspect(new, certificate=digest, apksigner=self.apksigner(digest), updates=missing))
        self.assertIn("could not be compared with the last release", failed[0])

    def test_another_app_is_no_last_release(self):
        new = dict(apkcheck.describe(self.release("new.apk", code=38)[0]))
        other = dict(new, package="org.example.other", path="/x/other.apk")
        self.assertEqual(apkcheck.as_update(new, other),
                         [(False, "other.apk is org.example.other, another app, so it is no last release of this one")])

    def test_the_dependency_list_for_google_is_refused(self):
        path, digest = self.signed(extra=[(0x504B4453, b"encrypted")])
        failed = self.failures(apkcheck.inspect(path, certificate=digest, apksigner=self.apksigner(digest)))
        self.assertEqual(failed, ["the signing block also holds: the app's dependencies, encrypted for Google Play"])

    def test_the_dependency_list_is_only_named_where_the_build_file_kept_it(self):
        path, digest = self.signed(extra=[(apkcheck.DEPENDENCIES, b"encrypted")])
        results = apkcheck.inspect(path, certificate=digest, apksigner=self.apksigner(digest),
                                   tolerate=(apkcheck.DEPENDENCIES,))
        self.assertEqual(self.failures(results), [])
        self.assertIn((True, "(the signing block also holds the app's dependencies, encrypted for Google Play: "
                             "the build file of this version did not leave that out)"), results)
        path, digest = self.signed(extra=[(apkcheck.DEPENDENCIES, b"encrypted"), (0x2146444E, b"play")])
        failed = self.failures(apkcheck.inspect(path, certificate=digest, apksigner=self.apksigner(digest),
                                                tolerate=(apkcheck.DEPENDENCIES,)))
        self.assertEqual(failed, ["the signing block also holds: Google Play's own metadata"])

    def command(self, *arguments):
        """(exit status, what was printed) of apkcheck.py with these arguments."""
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "false"}):
            status = apkcheck.main([str(argument) for argument in arguments])
        return status, out.getvalue()

    def test_a_published_release_is_checked_against_its_own_source(self):
        path, digest = self.signed(extra=[(apkcheck.DEPENDENCIES, b"encrypted")])
        ask = [path, "--certificate", digest, "--apksigner", self.apksigner(digest), "--built-from"]
        source = Path(self.folder.name) / "source"
        kept = BUILD_FILE.replace("0.22.1", "0.22.0").replace("38", "37")
        status, said = self.command(*ask, tree(source, build=kept))
        self.assertEqual(status, 0, said)
        self.assertIn("  ok    app.anoterm 0.22.0 (37), for Android 7.0 or later\n", said)
        self.assertIn("  ok    (the signing block also holds the app's dependencies", said)

        left_out = kept + "android {\n  dependenciesInfo {\n    includeInApk = false\n  }\n}\n"
        status, said = self.command(*ask, tree(source, build=left_out))
        self.assertEqual(status, 1)
        self.assertIn("  FAIL  the signing block also holds: the app's dependencies", said)

        status, said = self.command(*ask, tree(source))  # the source of another version
        self.assertEqual(status, 1)
        self.assertIn("the version name should be 0.22.1; the version code should be 38", said)

    def test_two_builds_are_compared_file_by_file(self):
        files = dict(FILES, **{apkcheck.VCS_INFO: vcs_info(COMMIT)})
        folder = Path(self.folder.name)
        published, rebuilt, other = folder / "published.apk", folder / "rebuilt.apk", folder / "other.apk"
        v1 = {"META-INF/MANIFEST.MF": b"Manifest-Version: 1.0\n", "META-INF/CERT.SF": b"sf", "META-INF/CERT.RSA": b"rsa"}
        published.write_bytes(with_block(archive(dict(files, **v1)), [(apkcheck.V2, signature(b"a key"))]))
        rebuilt.write_bytes(archive(files))
        self.assertEqual(apkcheck.compare(published, rebuilt), (True, [
            f"the same 3 files with the same contents: SHA-256 {apkcheck.contents(rebuilt)}"]))
        self.assertEqual(self.command(published, "--compare", rebuilt)[0], 0)

        other.write_bytes(archive(dict(FILES, **{"classes.dex": b"dex\n035\x00other", "assets/new.txt": b""})))
        self.assertEqual(apkcheck.compare(published, other), (False, [
            "1 of 3 files differ: classes.dex",
            "only in published.apk: META-INF/version-control-info.textproto",
            "only in other.apk: assets/new.txt"]))
        status, said = self.command(published, "--compare", other)
        self.assertEqual(status, 1)
        self.assertTrue(said.startswith("published.apk and other.apk, the files inside, signatures apart:\n"
                                        "  1 of 3 files differ: classes.dex\n"), said)
        many = dict(files, **{f"res/{n:02}.xml": b"x" for n in range(15)})
        rebuilt.write_bytes(archive(many))
        self.assertEqual(apkcheck.compare(published, rebuilt)[1], [
            "only in rebuilt.apk: " + ", ".join(f"res/{n:02}.xml" for n in range(12)) + ", and 3 more"])

    def test_a_build_from_another_commit_is_refused(self):
        path, digest = self.signed(revision="97bff5f911273953e5eaf7466758edca83465dbf")
        failed = self.failures(apkcheck.inspect(path, certificate=digest, revision=COMMIT, apksigner=self.apksigner(digest)))
        self.assertEqual(len(failed), 1)
        self.assertIn("Build again from that commit", failed[0])

    def test_a_home_path_or_a_forbidden_word_inside_is_refused(self):
        files = dict(FILES, **{"assets/info.txt": b"built in /home/alice/anoterm by Alice Example"})
        path = self.apk(archive(files))
        failed = self.failures(apkcheck.inspect(path, unsigned=True))
        self.assertEqual(failed, ["something personal is inside: /home/alice in assets/info.txt"])
        failed = self.failures(apkcheck.inspect(path, unsigned=True, forbid=["Alice Example"]))
        self.assertIn("a forbidden word in assets/info.txt", failed[0])

    def stored(self, files):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as out:
            for name, data in files:
                out.writestr(name, data)
        return self.apk(buffer.getvalue())

    def test_entries_stored_out_of_place_are_refused(self):
        # a local header is 30 bytes and then the name: "ab" puts its data on 32,
        # and a six-letter name after four bytes of data puts the next on 72
        good = self.stored([("ab", b"wxyz"), ("cdefgh", b"12345678"), ("ijklmn", b"1234")])
        self.assertEqual(apkcheck.misplaced(good, zipfile.ZipFile(good)), [])
        bad = self.stored([("ab", b"x"), ("resources.arsc", b"table"), ("lib/arm64-v8a/libx.so", b"elf")])
        found = apkcheck.misplaced(bad, zipfile.ZipFile(bad))
        self.assertEqual(len(found), 2)
        self.assertTrue(found[0].startswith("resources.arsc does not start on a multiple of 4 bytes"))
        self.assertTrue(found[1].startswith("lib/arm64-v8a/libx.so does not start on a multiple of 16384 bytes"))
        squeezed = self.apk(archive({"resources.arsc": b"table" * 50}))
        found = apkcheck.misplaced(squeezed, zipfile.ZipFile(squeezed))
        self.assertEqual(len(found), 1)
        self.assertTrue(found[0].startswith("resources.arsc is compressed"))

    def test_the_files_inside_compare_equal_however_the_apk_was_signed(self):
        files = dict(FILES, **{apkcheck.VCS_INFO: vcs_info(COMMIT)})
        unsigned = self.apk(archive(files))
        plain = apkcheck.contents(unsigned)
        v1 = {"META-INF/MANIFEST.MF": b"Manifest-Version: 1.0\n", "META-INF/CERT.SF": b"sf", "META-INF/CERT.RSA": b"rsa"}
        signed = self.apk(with_block(archive(dict(files, **v1)), [(apkcheck.V2, signature(b"a key"))]))
        self.assertEqual(apkcheck.contents(signed), plain)
        changed = self.apk(archive(dict(files, **{"classes.dex": FILES["classes.dex"] + b"\x01"})))
        self.assertNotEqual(apkcheck.contents(changed), plain)
        added = self.apk(archive(dict(files, **{"assets/extra.txt": b""})))
        self.assertNotEqual(apkcheck.contents(added), plain)

    def test_on_github_the_report_is_also_an_annotation(self):
        path, digest = self.signed()
        results = apkcheck.inspect(path, certificate=digest, apksigner=self.apksigner(digest))
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}):
            self.assertTrue(apkcheck.report(path, results, out=out))
        last = out.getvalue().splitlines()[-1]
        self.assertTrue(last.startswith("::notice title=The APK%2C checked::app.apk: "))
        self.assertIn("%0A  ok    not debuggable, not test-only%0A", last)
        self.assertIn("%0A  the files inside, signature apart: SHA-256 ", last)

    def test_a_file_that_is_not_an_apk_is_refused(self):
        for data in (b"not a zip", archive({"classes.dex": b""})):
            results = apkcheck.inspect(self.apk(data), unsigned=True)
            self.assertEqual(len(results), 1)
            self.assertIn("cannot be read as an APK", results[0][1])

    def test_without_apksigner_nothing_is_called_verified(self):
        path, digest = self.signed()
        with mock.patch.object(apkcheck, "find_apksigner", return_value=None):
            failed = self.failures(apkcheck.inspect(path, certificate=digest))
        self.assertEqual(len(failed), 1)
        self.assertIn("apksigner was not found", failed[0])

    def test_the_newest_build_tools_are_used(self):
        sdk = Path(self.folder.name) / "sdk"
        for version in ("34.0.0", "36.0.0", "9.0.0", "35.0.0-rc4"):
            (sdk / "build-tools" / version).mkdir(parents=True)
            (sdk / "build-tools" / version / "apksigner").write_text("#!/bin/sh\n")
        with mock.patch.dict(os.environ, {"ANDROID_HOME": str(sdk)}):
            os.environ.pop("APKSIGNER", None)
            self.assertEqual(apkcheck.find_apksigner(root=self.folder.name),
                             str(sdk / "build-tools" / "36.0.0" / "apksigner"))
            self.assertEqual(apkcheck.find_apksigner("/somewhere/apksigner"), "/somewhere/apksigner")


class ReadyTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        base = Path(self.folder.name)
        self.origin, self.root = base / "origin.git", tree(base / "work")
        self.git("init", "-q", "--bare", "-b", "main", str(self.origin), cwd=base)
        self.git("init", "-q", "-b", "main")
        self.git("add", "-A")
        self.commit("first")
        self.git("remote", "add", "origin", str(self.origin))
        self.git("push", "-q", "origin", "main")

    def git(self, *args, cwd=None):
        subprocess.run(["git", *args], cwd=str(cwd or self.root), check=True,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def commit(self, message):
        self.git("-c", "user.name=test", "-c", "user.email=test@example.invalid",
                 "commit", "-q", "--allow-empty", "-am", message)

    def failures(self, **options):
        results, _ = release.ready(self.root, options.pop("today", TODAY), **options)
        return [text for passed, text in results if not passed]

    def test_a_pushed_clean_main_is_ready(self):
        results, facts = release.ready(self.root, TODAY)
        self.assertEqual([text for passed, text in results if not passed], [])
        self.assertEqual((facts["name"], facts["code"]), ("0.22.1", 38))
        self.assertEqual(len(facts["commit"]), 40)

    def test_changes_are_named_in_full(self):
        (self.root / "README.md").write_text(README + "x\n", encoding="utf-8")
        (self.root / "notes.txt").write_text("x\n", encoding="utf-8")
        failed = self.failures()
        self.assertEqual(len(failed), 1)
        self.assertIn("uncommitted changes (README.md, notes.txt)", failed[0])

    def test_another_branch_is_not_main(self):
        self.git("checkout", "-q", "-b", "topic")
        self.assertIn("this is topic, and releases are built from main", self.failures()[0])

    def test_a_commit_github_does_not_have_stops_it(self):
        self.commit("local only")
        self.assertIn("push or pull first", self.failures()[0])

    def test_the_changelog_may_be_dated_before_the_release_but_not_after(self):
        day = datetime.timedelta(days=1)
        self.assertEqual(self.failures(today=TODAY + 30 * day), [])
        results, _ = release.ready(self.root, TODAY + 30 * day)
        self.assertTrue(any("dated 2026-12-24 (30 days ago" in text for _, text in results))
        # one day of slack, because a workflow's clock is UTC and the owner's is not
        self.assertEqual(self.failures(today=TODAY - day), [])
        self.assertIn("and today is only 2026-12-22", self.failures(today=TODAY - 2 * day)[0])

    def test_a_date_that_is_no_day_stops_it(self):
        (self.root / "CHANGELOG.md").write_text(CHANGELOG.replace("2026-12-24", "2026-02-30"), encoding="utf-8")
        self.commit("a day that does not exist")
        self.git("push", "-q", "origin", "main")
        self.assertIn("which is not a day", self.failures()[0])

    def test_a_workflow_checkout_is_not_asked_for_its_branch(self):
        self.git("checkout", "-q", "-b", "topic")
        self.assertEqual(len(self.failures()), 1)
        self.assertEqual(self.failures(ci=True), [])

    def test_a_version_that_was_released_stops_it(self):
        self.git("tag", "v0.22.1")
        self.git("push", "-q", "origin", "v0.22.1")
        self.assertIn("v0.22.1 has been released already", self.failures()[0])

    def test_the_changelog_has_to_lead_with_the_version(self):
        (self.root / "app/build.gradle.kts").write_text(BUILD_FILE.replace("0.22.1", "0.23.0"), encoding="utf-8")
        self.commit("bump")
        self.git("push", "-q", "origin", "main")
        self.assertIn("CHANGELOG.md starts with 0.22.1, but app/build.gradle.kts says 0.23.0", self.failures()[0])

    def test_the_catalogs_text_is_asked_for_once_there_is_store_metadata(self):
        folder = self.root / project.STORE_METADATA / "en-US" / "changelogs"
        folder.mkdir(parents=True)
        (folder / "37.txt").write_text("older\n", encoding="utf-8")
        self.git("add", "-A")
        self.commit("metadata")
        self.git("push", "-q", "origin", "main")
        self.assertIn("changelogs/38.txt is missing", self.failures()[0])
        (folder / "38.txt").write_text("newer\n", encoding="utf-8")
        self.git("add", "-A")
        self.commit("what's new")
        self.git("push", "-q", "origin", "main")
        self.assertEqual(self.failures(), [])


if __name__ == "__main__":
    unittest.main()
