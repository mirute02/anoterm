"""Tests for ondevice.py, against a device that exists only here.

Run: python3 -m unittest discover -s tools/release
"""
import hashlib
import io
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import apkcheck
import ondevice
from test_release import FILES, archive, signature, with_block

PACKAGE = "app.anoterm"
KEY, OTHER_KEY = ["a" * 64], ["b" * 64]


def apk(name, code, version, key=KEY, min_sdk=24):
    """What describe() gives for an APK, without the APK."""
    return {"path": f"/somewhere/{name}", "package": PACKAGE, "name": version, "code": code,
            "min_sdk": min_sdk, "certificates": key, "label": f"{version} ({code})"}


OLD = apk("old.apk", 37, "0.22.0")
NEW = apk("new.apk", 38, "0.22.1")
FOREIGN = apk("foreign.apk", 38, "0.22.1", key=OTHER_KEY)


class Emulated(ondevice.Device):
    """Answers adb's commands the way a device does, from what it has been told.

    `known` maps an APK's file name to what describe() says about it, plus
    optionally "refuse" (Android's reason not to install it), "crashes" (which
    of its starts crash: 1 is the first) and "dies" (starts and is then gone).
    """

    def __init__(self, *known, sdk=34, release="14", pidof=True, resolves=True, lax=False, unstoppable=False):
        super().__init__("adb", sleep=self.sleeping)
        self.known = {Path(k["path"]).name: k for k in known}
        self.sdk, self.release, self.pidof, self.resolves, self.lax = sdk, release, pidof, resolves, lax
        self.unstoppable = unstoppable
        self.app = None
        self.is_running = False
        self.crashes = []
        self.clock = 0
        self.slept = 0
        self.calls = []

    def sleeping(self, seconds):
        self.slept += seconds

    def adb(self, *args, timeout=300):
        self.calls.append(" ".join(args))
        if args[0] == "wait-for-device":
            return 0, ""
        if args[0] == "uninstall":
            self.app, self.is_running = None, False
            return 0, "Success\n"
        if args[0] == "install":
            return self.install_command(args[1:-1], Path(args[-1]).name)
        if args[0] == "logcat":
            if "-c" in args:
                self.crashes = []
                return 0, ""
            return 0, "\n".join(self.crashes) + "\n"
        if args[0] == "shell":
            return 0, self.shell_command(args[1])
        raise AssertionError(f"adb {args} is not something the script should ask for")

    def install_command(self, flags, name):
        new = self.known[name]
        refuse = new.get("refuse")
        if not refuse and self.app:
            if "-r" not in flags:
                refuse = f"INSTALL_FAILED_ALREADY_EXISTS: Attempt to re-install {PACKAGE} without first uninstalling."
            elif self.app["certificates"] != new["certificates"] and not self.lax:
                refuse = (f"INSTALL_FAILED_UPDATE_INCOMPATIBLE: Existing package {PACKAGE} signatures do not "
                          "match newer version; ignoring!")
            elif new["code"] < self.app["code"]:
                refuse = "INSTALL_FAILED_VERSION_DOWNGRADE"
        if refuse:
            return 1, f"Performing Streamed Install\nadb: failed to install {name}: Failure [{refuse}]\n"
        self.clock += 1
        first = self.app["first"] if self.app else self.clock
        self.app = dict(new, first=first, updated=self.clock, starts=0)
        self.is_running = False
        return 0, "Performing Streamed Install\nSuccess\n"

    def start_command(self):
        app = self.app
        app["starts"] += 1
        self.is_running = True
        if app["starts"] in app.get("crashes", ()):
            self.is_running = False
            self.crashes += [
                "12-24 09:41:00.000  4242  4242 E AndroidRuntime: FATAL EXCEPTION: main",
                f"12-24 09:41:00.000  4242  4242 E AndroidRuntime: Process: {PACKAGE}, PID: 4242",
                "12-24 09:41:00.000  4242  4242 E AndroidRuntime: java.lang.NoSuchMethodError: no method a.b.c()",
                "12-24 09:41:00.000  4242  4242 E AndroidRuntime: \tat app.anoterm.MainActivity.onCreate(SourceFile:3)",
            ]
        if app.get("dies"):
            self.is_running = False

    def shell_command(self, command):
        if command.startswith("getprop "):
            return {"sys.boot_completed": "1", "ro.build.version.release": self.release,
                    "ro.build.version.sdk": str(self.sdk), "ro.product.model": "sdk_gphone64_x86_64"}[command[8:]] + "\n"
        if command == f"dumpsys package {PACKAGE}":
            if not self.app:
                return f"Unable to find package: {PACKAGE}\n"
            app = self.app
            return ("Packages:\n"
                    f"  Package [{PACKAGE}] (1a2b3c):\n"
                    f"    versionCode={app['code']} minSdk=24 targetSdk=36\n"
                    f"    versionName={app['name']}\n"
                    f"    firstInstallTime=2026-12-24 09:40:0{app['first']}\n"
                    f"    lastUpdateTime=2026-12-24 09:40:0{app['updated']}\n")
        if command.startswith("cmd package resolve-activity"):
            if not self.resolves:
                return "cmd: Can't find service: package\n"
            if not self.app:
                return "No activity found\n"
            return f"priority=0 preferredOrder=0 match=0x108000 specificIndex=-1 isDefault=true\n{PACKAGE}/.MainActivity\n"
        if command.startswith("am start -W -n "):
            self.start_command()
            return f"Starting: Intent {{ cmp={PACKAGE}/.MainActivity }}\nStatus: ok\nActivity: {PACKAGE}/.MainActivity\nComplete\n"
        if command.startswith("monkey -p "):
            self.start_command()
            return "  bash arg: -p\nEvents injected: 1\n## Network stats: elapsed time=20ms\n"
        if command.startswith("am force-stop "):
            self.is_running = self.is_running and self.unstoppable
            return ""
        if command.startswith("pidof "):
            if not self.pidof:
                return "/system/bin/sh: pidof: not found\n"
            return "4242\n" if self.is_running else ""
        if command in ("ps -A", "ps"):
            head = "USER  PID  PPID  VSIZE  RSS  WCHAN  PC  NAME\n"
            if command == "ps -A" and self.sdk < 26:
                return head  # the old ps takes -A for a name to look for
            if command == "ps" and self.sdk >= 26:
                return head + "shell  9000  1  1000  100  0  0  R ps\n"
            return head + (f"u0_a100  4242  300  1000  100  0  0  S {PACKAGE}\n" if self.is_running else "")
        if command == "dumpsys activity activities":
            who = f"{PACKAGE}/.MainActivity" if self.is_running else "com.android.launcher3/.Launcher"
            key = "  topResumedActivity=" if self.sdk >= 29 else "    mResumedActivity: "
            return f"ACTIVITY MANAGER ACTIVITIES\n{key}ActivityRecord{{c0ffee u0 {who} t12}}\n"
        raise AssertionError(f"adb shell {command!r} is not something the script should ask for")


class RehearseTest(unittest.TestCase):
    def failures(self, results):
        return [text for passed, text in results if not passed]

    def test_an_update_over_the_last_release(self):
        device = Emulated(OLD, NEW, FOREIGN)
        results = ondevice.rehearse(device, NEW, old=OLD, foreign=FOREIGN, wait=15)
        self.assertEqual(results, [
            (True, "the last release, 0.22.0 (37), installs and starts"),
            (True, "0.22.1 (38) installs over it, as an update that keeps the app's data, "
                   "and Android reports that version"),
            (True, "it starts, is still running after 15 s, and starts again after being stopped"),
            (True, "the same app signed with another key is refused by Android: "
                   "INSTALL_FAILED_UPDATE_INCOMPATIBLE: Existing package app.anoterm signatures do not match "
                   "newer version; ignoring!"),
        ])
        self.assertEqual(device.calls[0], f"shell getprop ro.build.version.release")
        self.assertIn(f"uninstall {PACKAGE}", device.calls)  # a clean device first
        self.assertEqual(device.slept, 45)  # three starts were given their time
        self.assertEqual(device.app["code"], 38)

    def test_without_a_last_release_it_is_a_clean_install(self):
        results = ondevice.rehearse(Emulated(NEW), NEW, wait=6)
        self.assertEqual(results, [
            (True, "0.22.1 (38) installs on a clean device, and Android reports that version"),
            (True, "it starts, is still running after 6 s, and starts again after being stopped"),
        ])

    def test_another_key_than_the_last_release_is_the_failure_it_would_be_for_everybody(self):
        new = apk("new.apk", 38, "0.22.1", key=OTHER_KEY)
        results = ondevice.rehearse(Emulated(OLD, new), new, old=OLD, wait=0)
        failed = self.failures(results)
        self.assertEqual(len(failed), 1)
        self.assertIn(f"the last release is signed with the certificate {'a' * 64}, and this APK with {'b' * 64}", failed[0])
        self.assertIn((True, "0.22.1 (38) installs on a clean device, and Android reports that version"), results)

    def test_a_build_older_than_the_last_release_is_tried_alone(self):
        newer = apk("old.apk", 40, "0.23.0")
        results = ondevice.rehearse(Emulated(newer, NEW), NEW, old=newer, wait=0)
        self.assertEqual(self.failures(results), [])
        self.assertIn("(not tried as an update: the last release, 0.23.0 (40), is newer than this build", results[0][1])
        self.assertIn("installs on a clean device", results[1][1])

    def test_the_same_version_goes_over_itself(self):
        again = apk("old.apk", 38, "0.22.1")
        results = ondevice.rehearse(Emulated(again, NEW), NEW, old=again, wait=0)
        self.assertEqual(self.failures(results), [])

    def test_a_build_that_crashes_when_it_starts(self):
        new = dict(NEW, crashes=[1])
        failed = self.failures(ondevice.rehearse(Emulated(OLD, new), new, old=OLD, wait=15))
        self.assertEqual(failed, [
            "it does not start: it crashed: AndroidRuntime: FATAL EXCEPTION: main | "
            "AndroidRuntime: Process: app.anoterm, PID: 4242 | "
            "AndroidRuntime: java.lang.NoSuchMethodError: no method a.b.c() | "
            "AndroidRuntime: at app.anoterm.MainActivity.onCreate(SourceFile:3)"
        ])

    def test_a_crash_is_seen_without_waiting_out_the_time(self):
        new = dict(NEW, crashes=[1])
        device = Emulated(new)
        ondevice.rehearse(device, new, wait=600)
        self.assertEqual(device.slept, 0)

    def test_a_build_that_only_starts_once(self):
        new = dict(NEW, crashes=[2])
        failed = self.failures(ondevice.rehearse(Emulated(new), new, wait=0))
        self.assertEqual(len(failed), 1)
        self.assertTrue(failed[0].startswith("it starts once, but not again after being stopped: it crashed: "))

    def test_a_process_that_is_gone_without_a_crash(self):
        new = dict(NEW, dies=True)
        failed = self.failures(ondevice.rehearse(Emulated(new), new, wait=3))
        self.assertEqual(failed, ["it does not start: its process is gone, and the system recorded no crash"])

    def test_a_device_on_which_nothing_ever_stops_running_shows_nothing(self):
        device = Emulated(NEW, unstoppable=True)
        failed = self.failures(ondevice.rehearse(device, NEW, wait=3))
        self.assertEqual(failed, ["it starts and is listed as running after 3 s, but also after being stopped: "
                                  "what this device says about running processes shows nothing"])
        self.assertEqual(device.slept, 3 + 6)  # its time to start, and its moment to end

    def test_a_last_release_that_does_not_start_here_is_not_held_against_the_build(self):
        old = dict(OLD, crashes=[1])
        results = ondevice.rehearse(Emulated(old, NEW), NEW, old=old, wait=0)
        self.assertEqual(self.failures(results), [])
        self.assertIn("the last release, 0.22.0 (37), installs (it did not start here, which is no fault of this build",
                      results[0][1])
        # the old version's crash is not taken for the new one's
        self.assertIn("it starts, is still running after 0 s", results[2][1])

    def test_an_apk_android_does_not_install(self):
        new = dict(NEW, refuse="INSTALL_PARSE_FAILED_NO_CERTIFICATES: Failed to collect certificates")
        results = ondevice.rehearse(Emulated(OLD, new), new, old=OLD, wait=0)
        self.assertEqual(self.failures(results), [
            "0.22.1 (38) does not install over it: INSTALL_PARSE_FAILED_NO_CERTIFICATES: Failed to collect certificates"
        ])
        self.assertEqual(len(results), 2)  # nothing is started after that

    def test_a_last_release_that_does_not_install_is_said(self):
        old = dict(OLD, refuse="INSTALL_FAILED_NO_MATCHING_ABIS")
        results = ondevice.rehearse(Emulated(old, NEW), NEW, old=old, wait=0)
        self.assertEqual(self.failures(results), ["the last release, 0.22.0 (37), does not install here: "
                                                  "INSTALL_FAILED_NO_MATCHING_ABIS"])

    def test_a_device_that_takes_any_key_shows_nothing(self):
        results = ondevice.rehearse(Emulated(NEW, FOREIGN, lax=True), NEW, foreign=FOREIGN, wait=0)
        self.assertEqual(self.failures(results), ["Android took an APK signed with another key over the app, "
                                                  "which no phone would do"])

    def test_a_foreign_apk_with_the_same_key_shows_nothing(self):
        same = apk("foreign.apk", 38, "0.22.1")
        results = ondevice.rehearse(Emulated(NEW, same), NEW, foreign=same, wait=0)
        self.assertEqual(self.failures(results), ["foreign.apk is signed with the same key, so it shows nothing"])

    def test_a_device_older_than_the_app_needs(self):
        results = ondevice.rehearse(Emulated(NEW, sdk=23, release="6.0"), NEW, wait=0)
        self.assertEqual(results, [(False, "the device has API level 23, and the app needs 24: nothing was tried")])

    def test_android_7_has_neither_the_new_ps_nor_always_pidof(self):
        for pidof in (True, False):
            device = Emulated(OLD, NEW, sdk=24, release="7.0", pidof=pidof)
            self.assertEqual(self.failures(ondevice.rehearse(device, NEW, old=OLD, wait=0)), [], pidof)
        gone = dict(NEW, dies=True)
        device = Emulated(gone, sdk=24, release="7.0", pidof=False)
        self.assertEqual(len(self.failures(ondevice.rehearse(device, gone, wait=0))), 1)
        device = Emulated(gone, sdk=34, pidof=False)
        self.assertEqual(len(self.failures(ondevice.rehearse(device, gone, wait=0))), 1)

    def test_without_resolve_activity_the_monkey_starts_it(self):
        device = Emulated(NEW, resolves=False)
        self.assertEqual(self.failures(ondevice.rehearse(device, NEW, wait=0)), [])
        self.assertTrue(any(call.startswith("shell monkey -p app.anoterm") for call in device.calls))

    def test_another_app_is_not_installed_over(self):
        other = dict(apk("old.apk", 5, "1.0"), package="org.example.other")
        results = ondevice.rehearse(Emulated(other, NEW), NEW, old=other, wait=0)
        self.assertEqual(self.failures(results), ["old.apk is org.example.other, another app than app.anoterm: "
                                                  "it was left out"])


class ReportTest(unittest.TestCase):
    ON = {"release": "14", "sdk": 34, "model": "sdk_gphone64_x86_64"}

    def test_the_lines_and_the_verdict(self):
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "false"}):
            self.assertTrue(ondevice.report(self.ON, [(True, "it starts")], out=out))
            self.assertFalse(ondevice.report(self.ON, [(True, "one"), (False, "two")], out=out))
        self.assertEqual(out.getvalue().splitlines()[:2],
                         ["Android 14 (API level 34), sdk_gphone64_x86_64:", "  ok    it starts"])
        self.assertIn("  FAIL  two", out.getvalue())

    def test_on_github_it_is_also_an_annotation(self):
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}):
            ondevice.report({"release": "7.0", "sdk": 24, "model": ""}, [(False, "it does not start: x, y")], out=out)
        self.assertEqual(out.getvalue().splitlines()[-1],
                         "::error title=Tried on Android 7.0 (API level 24)::Android 7.0 (API level 24)%2C a device%3A"
                         .replace("%2C", ",").replace("%3A", ":") + "%0A  FAIL  it does not start: x, y")


class DescribeTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)

    def test_what_an_apk_says_about_itself(self):
        path = Path(self.folder.name) / "anoterm-0.22.0.apk"
        path.write_bytes(with_block(archive(FILES), [(apkcheck.V2, signature(b"a certificate")),
                                                     (apkcheck.V3, signature(b"a certificate"))]))
        about = ondevice.describe(path)
        self.assertEqual((about["package"], about["label"], about["min_sdk"]), ("app.anoterm", "0.22.0 (37)", 24))
        self.assertEqual(about["certificates"], [hashlib.sha256(b"a certificate").hexdigest()])

    def test_a_file_that_is_no_apk(self):
        path = Path(self.folder.name) / "notes.apk"
        path.write_text("not an APK")
        with self.assertRaisesRegex(ondevice.DeviceError, "notes.apk cannot be read as an APK"):
            ondevice.describe(path)


class CommandTest(unittest.TestCase):
    """The parts that run a real program: a stand-in for adb that is a shell script."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)

    def adb(self, body):
        path = Path(self.folder.name) / "adb"
        path.write_text("#!/bin/sh\n" + body)
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
        return str(path)

    def test_what_adb_prints_and_how_it_ends_are_both_kept(self):
        device = ondevice.Device(self.adb('echo "asked: $*"\necho "to stderr" >&2\nexit 3\n'))
        self.assertEqual(device.adb("shell", "getprop x"), (3, "asked: shell getprop x\nto stderr\n"))

    def test_a_refused_install_gives_androids_reason(self):
        device = ondevice.Device(self.adb(
            'echo "Performing Streamed Install"\n'
            'echo "adb: failed to install x.apk: Failure [INSTALL_FAILED_UPDATE_INCOMPATIBLE: Package app.anoterm '
            'signatures do not match previously installed version; ignoring!]"\nexit 1\n'))
        self.assertEqual(device.install("x.apk", replace=True),
                         "INSTALL_FAILED_UPDATE_INCOMPATIBLE: Package app.anoterm signatures do not match "
                         "previously installed version; ignoring!")
        self.assertIsNone(ondevice.Device(self.adb('echo "Performing Streamed Install"\necho Success\n')).install("x.apk"))
        self.assertEqual(ondevice.Device(self.adb("echo 'error: device offline'\nexit 1\n")).install("x.apk"),
                         "error: device offline")

    def test_an_adb_that_hangs_is_given_up_on(self):
        device = ondevice.Device(self.adb("sleep 5\n"))
        status, said = device.adb("wait-for-device", timeout=1)
        self.assertEqual(status, 124)
        self.assertIn("did not finish in 1 s", said)

    def test_a_device_that_never_finishes_starting(self):
        waited = []
        device = ondevice.Device(self.adb("echo 0\n"), sleep=waited.append)
        with self.assertRaisesRegex(ondevice.DeviceError, "had not finished starting after 9 s"):
            device.wait_until_booted(patience=9)
        self.assertEqual(waited, [3, 3, 3])

    def test_nothing_is_tried_without_adb_or_without_an_apk(self):
        missing = str(Path(self.folder.name) / "no-such.apk")
        with mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "false"}), mock.patch("sys.stderr", io.StringIO()) as err:
            with mock.patch.object(ondevice, "find_adb", return_value=None):
                self.assertEqual(ondevice.main([missing]), 2)
            self.assertIn("adb was not found", err.getvalue())


if __name__ == "__main__":
    unittest.main()
