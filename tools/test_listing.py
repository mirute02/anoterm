"""Tests for check-listing.py. Run: python3 -m unittest discover -s tools"""
import importlib.util
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("check_listing", str(HERE / "check-listing.py"))
listing = importlib.util.module_from_spec(spec)
spec.loader.exec_module(listing)

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + (540).to_bytes(4, "big") + (1200).to_bytes(4, "big")
CERTIFICATE = "SHA-256: " + "ab" * 32 + "\n"


class ListingTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.write("app/build.gradle.kts", 'versionCode = 38\nversionName = "0.22.1"\n')
        for name in listing.project.READMES:
            self.write(name, "# AnoTerm\n\n" + CERTIFICATE)
        for number, name in enumerate(listing.SCREENSHOTS, start=1):
            self.write(f"docs/images/{name}", PNG + bytes([number]))
            self.write(f"{listing.LISTING}/en-US/images/phoneScreenshots/{number}.png", PNG + bytes([number]))
        self.text("en-US", "title.txt", "AnoTerm\n")
        self.text("en-US", "short_description.txt", "An SSH terminal\n")
        self.text("en-US", "full_description.txt", "It connects.\n\n* one\n* two\n")
        self.text("en-US", "changelogs/38.txt", "- fixed\n")

    def write(self, name, data):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(data, str):
            path.write_text(data, encoding="utf-8")
        else:
            path.write_bytes(data)

    def text(self, locale, name, data):
        self.write(f"{listing.LISTING}/{locale}/{name}", data)

    def problems(self, **options):
        return listing.check(self.root, **options)

    def test_a_complete_listing_passes(self):
        self.assertEqual(self.problems(), [])

    def test_the_real_one_passes(self):
        self.assertEqual(listing.check(), [])

    def test_texts_longer_than_the_catalogs_take_are_named(self):
        self.text("en-US", "short_description.txt", "x" * 81 + "\n")
        self.text("ja-JP", "full_description.txt", "あ" * 4001)
        self.text("ja-JP", "changelogs/38.txt", "あ" * 167)  # 501 bytes
        found = self.problems()
        self.assertEqual(len(found), 3)
        self.assertIn("en-US/short_description.txt has 81 characters, and the catalogs take 80", found[0])
        self.assertIn("ja-JP/full_description.txt has 4001 characters", found[1])
        self.assertIn("ja-JP/changelogs/38.txt has 501 bytes, and the catalogs take 500", found[2])

    def test_a_summary_is_one_line_without_a_full_stop(self):
        self.text("en-US", "short_description.txt", "An SSH terminal.\n")
        self.text("ja-JP", "short_description.txt", "SSH ターミナル\n二行目\n")
        found = self.problems()
        self.assertEqual(len(found), 2)
        self.assertIn("ends with a full stop", found[0])
        self.assertIn("more than one line", found[1])

    def test_only_the_fallback_language_has_to_be_complete(self):
        self.text("ko-KR", "title.txt", "AnoTerm\n")
        self.assertEqual(self.problems(), [])
        (self.root / listing.LISTING / "en-US" / "full_description.txt").unlink()
        self.assertIn("en-US/full_description.txt is missing", self.problems()[0])

    def test_a_new_version_needs_its_whats_new_text(self):
        self.write("app/build.gradle.kts", 'versionCode = 39\nversionName = "0.22.2"\n')
        found = self.problems()
        self.assertEqual(len(found), 1)
        self.assertIn("en-US/changelogs/39.txt is missing", found[0])

    def test_a_retaken_screenshot_has_to_be_copied(self):
        self.write("docs/images/page.png", PNG + b"retaken")
        found = self.problems()
        self.assertEqual(len(found), 1)
        self.assertIn("phoneScreenshots/3.png is not the same picture as docs/images/page.png", found[0])
        self.assertEqual(self.problems(sync=True), [])
        self.assertEqual(self.problems(), [])

    def test_a_picture_that_is_not_listed_is_named(self):
        self.text("en-US", "images/phoneScreenshots/5.png", "")
        self.assertIn("5.png is not one of the 4 screenshots", self.problems()[0])

    def test_graphics_have_to_be_a_size_the_catalogs_take(self):
        self.write(f"{listing.LISTING}/en-US/images/featureGraphic.png", PNG)
        self.assertIn("featureGraphic.png is (540, 1200)", self.problems()[0])

    def test_every_readme_gives_the_same_certificate_once(self):
        self.write("README.ko.md", "# AnoTerm\n\nSHA-256: " + "cd" * 32 + "\n")
        self.assertIn("the READMEs give different signing certificates", self.problems()[0])
        self.write("README.ko.md", "# AnoTerm\n")
        self.assertIn("README.ko.md should give the signing certificate once", self.problems()[0])


if __name__ == "__main__":
    unittest.main()
