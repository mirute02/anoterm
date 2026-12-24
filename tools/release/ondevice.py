#!/usr/bin/env python3
"""Try a release APK on a device, as the update it is going to be.

apkcheck.py reads an APK: it is well-formed and signed by the right key. What
reading cannot show is that Android installs it over the version people have,
and that the release build starts. The release build is the minified one, and
nothing else in this repository ever runs it. So this script does, on whatever
device adb reaches, which in the release workflow is an emulator:

  1. installs the last release and starts it once, so that it leaves its data
  2. installs the new APK over it, as an update, and asks Android which version
     it now has
  3. starts it, looks after a while that it is still running and has not
     crashed, stops it and starts it once more from the data it left
  4. offers Android the same version signed with another key, which Android
     has to refuse. It is what would happen to everybody if a release were
     signed with the wrong key

Usage:

    ondevice.py NEW.apk --over LAST-RELEASE.apk --foreign OTHER-KEY.apk
    ondevice.py NEW.apk                      (a clean install, and it has to start)

The app is removed from the device first. Do not point this at a phone whose
copy of the app holds anything: use an emulator.

Only the standard library is used, and `adb` from the Android SDK's platform
tools.
"""
import argparse
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import apkcheck


class DeviceError(Exception):
    """adb or the device did not do what every later step needs."""


def describe(path):
    """What an APK says about itself: the app, the version, who signed it."""
    try:
        return apkcheck.describe(path)
    except (apkcheck.ApkError, OSError) as error:
        raise DeviceError(str(error)) from None


def find_adb(explicit=None):
    for candidate in (explicit, os.environ.get("ADB")):
        if candidate:
            return candidate
    found = shutil.which("adb")
    if found:
        return found
    for sdk in (os.environ.get("ANDROID_HOME"), os.environ.get("ANDROID_SDK_ROOT"),
                str(Path.home() / "Android/Sdk"), str(Path.home() / "Library/Android/sdk")):
        if sdk and (Path(sdk) / "platform-tools" / "adb").is_file():
            return str(Path(sdk) / "platform-tools" / "adb")
    return None


class Device:
    """The one device adb reaches (ANDROID_SERIAL picks one of several)."""

    def __init__(self, adb, sleep=time.sleep):
        self.adb_path = adb
        self.sleep = sleep

    def adb(self, *args, timeout=300):
        """(exit status, everything it printed)"""
        try:
            done = subprocess.run(
                [self.adb_path, *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                timeout=timeout, universal_newlines=True, errors="replace",
            )
        except subprocess.TimeoutExpired:
            return 124, f"adb {' '.join(args[:3])} did not finish in {timeout} s"
        except OSError as error:
            raise DeviceError(f"adb could not be run: {error}") from None
        return done.returncode, done.stdout

    def shell(self, command, timeout=120):
        return self.adb("shell", command, timeout=timeout)[1]

    def wait_until_booted(self, patience=180):
        status, said = self.adb("wait-for-device", timeout=patience)
        if status != 0:
            raise DeviceError(f"no device answered adb: {said.strip()[-300:]}")
        waited = 0
        while self.shell("getprop sys.boot_completed").strip() != "1":
            if waited >= patience:
                raise DeviceError(f"the device had not finished starting after {patience} s")
            self.sleep(3)
            waited += 3

    def about(self):
        release = self.shell("getprop ro.build.version.release").strip()
        sdk = self.shell("getprop ro.build.version.sdk").strip()
        model = self.shell("getprop ro.product.model").strip()
        return {"release": release, "sdk": int(sdk) if sdk.isdigit() else None, "model": model}

    def install(self, apk, replace=False):
        """None when Android took it, otherwise its reason for refusing."""
        # -g grants the permissions a first start would otherwise stop and ask for.
        flags = ["-r", "-g"] if replace else ["-g"]
        status, said = self.adb("install", *flags, str(apk), timeout=600)
        if status == 0 and "Success" in said and "Failure" not in said:
            return None
        reason = re.search(r"Failure \[([^\]]+)\]", said)
        if reason:
            return reason.group(1).strip()
        lines = [line.strip() for line in said.splitlines() if line.strip()]
        return lines[-1][:300] if lines else f"adb install ended with status {status} and said nothing"

    def uninstall(self, package):
        self.adb("uninstall", package, timeout=120)

    def installed(self, package):
        """What Android says is installed: version code, name, first install, last update."""
        said = self.shell(f"dumpsys package {package}")

        def field(name):
            found = re.search(rf"^\s+{name}=(.+?)\s*$", said, re.M)
            return found.group(1) if found else None

        code = re.search(r"^\s+versionCode=(\d+)", said, re.M)
        return {
            "code": int(code.group(1)) if code else None, "name": field("versionName"),
            "first": field("firstInstallTime"), "updated": field("lastUpdateTime"),
        }

    def start(self, package):
        """None when the app's first screen was asked for, otherwise what went wrong."""
        found = self.shell(f"cmd package resolve-activity --brief -c android.intent.category.LAUNCHER {package}")
        lines = [line.strip() for line in found.splitlines() if line.strip()]
        if lines and re.fullmatch(rf"{re.escape(package)}/[\w.$]+", lines[-1]):
            said = self.shell(f"am start -W -n '{lines[-1]}'", timeout=120)
            return None if "Error" not in said and "Exception" not in said else said.strip()[-300:]
        # An Android whose `cmd package` cannot resolve it still has the monkey.
        said = self.shell(f"monkey -p {package} -c android.intent.category.LAUNCHER 1", timeout=120)
        return None if "Events injected: 1" in said else (said.strip()[-300:] or "it has no screen to start")

    def stop(self, package):
        self.shell(f"am force-stop {package}")

    def running(self, package):
        said = self.shell(f"pidof {package}").strip()
        if re.fullmatch(r"\d+( \d+)*", said):
            return True
        if not said:
            return False  # pidof is there and found nothing
        # Anything else is the shell saying that it has no pidof: read the process list.
        for listing in (self.shell("ps -A"), self.shell("ps")):
            if any(line.split()[-1:] == [package] for line in listing.splitlines()):
                return True
        return False

    def gone(self, package, patience=6):
        """Whether the app's process has ended, given a moment to."""
        waited = 0
        while self.running(package):
            if waited >= patience:
                return False
            self.sleep(2)
            waited += 2
        return True

    def forget_crashes(self):
        self.adb("logcat", "-b", "crash", "-c", timeout=60)

    def crash(self, package):
        """The start of the app's crash report, if the system wrote one."""
        lines = self.adb("logcat", "-d", "-b", "crash", timeout=60)[1].splitlines()
        for at, line in enumerate(lines):
            if f"Process: {package}" in line or f">>> {package} <<<" in line or f"({package})" in line:
                # what went wrong follows the line that names the process
                wanted = lines[max(0, at - 1):at + 8]
                # without logcat's date, process ids and level, and on one line
                return " | ".join(" ".join(re.sub(r"^.*?\b[EFA] ", "", text).split()) for text in wanted)[:900]
        return None

    def in_front(self, package):
        said = self.shell("dumpsys activity activities")
        return re.search(rf"(?i)resumedactivity[:=]\s*ActivityRecord\{{[^}}]*\b{re.escape(package)}/", said) is not None

    def settles(self, package, wait):
        """None when the app is still running after `wait` seconds, otherwise why not."""
        waited = 0
        while True:
            crashed = self.crash(package)
            if crashed:
                return f"it crashed: {crashed}"
            if waited >= wait:
                break
            step = min(3, wait - waited)
            self.sleep(step)
            waited += step
        return None if self.running(package) else "its process is gone, and the system recorded no crash"


def rehearse(device, new, old=None, foreign=None, wait=15):
    """[(passed, sentence)]: what happened on the device, in order."""
    results = []

    def say(passed, text):
        results.append((bool(passed), text))

    package = new["package"]
    on = device.about()
    if on["sdk"] is not None and new["min_sdk"] and on["sdk"] < new["min_sdk"]:
        say(False, f"the device has API level {on['sdk']}, and the app needs {new['min_sdk']}: nothing was tried")
        return results

    if old and old["package"] != package:
        say(False, f"{Path(old['path']).name} is {old['package']}, another app than {package}: it was left out")
        old = None
    if old and old["code"] is not None and new["code"] is not None and old["code"] > new["code"]:
        # No fault of this build: a branch older than the last release, say.
        say(True, f"(not tried as an update: the last release, {old['label']}, is newer than this build, "
                  f"{new['label']}, and Android does not put an older version over a newer one)")
        old = None
    if old and old["certificates"] != new["certificates"]:
        say(False, f"the last release is signed with the certificate {', '.join(old['certificates']) or 'none'}, "
                   f"and this APK with {', '.join(new['certificates']) or 'none'}: Android does not take it as "
                   "an update, so nobody who has the app could install it")
        old = None

    device.uninstall(package)
    if old:
        refused = device.install(old["path"])
        if refused:
            say(False, f"the last release, {old['label']}, does not install here: {refused}")
            old = None
        else:
            device.forget_crashes()
            trouble = device.start(package) or device.settles(package, wait)
            say(True, f"the last release, {old['label']}, installs and starts" if not trouble else
                f"the last release, {old['label']}, installs (it did not start here, which is no fault of "
                f"this build: {trouble})")

    refused = device.install(new["path"], replace=True)
    if refused:
        say(False, f"{new['label']} does not install{' over it' if old else ''}: {refused}")
        return results
    now = device.installed(package)
    same = now["code"] == new["code"] and now["name"] == new["name"]
    how = "installs on a clean device"
    if old:
        how = "installs over it"
        if now["first"] and now["updated"] and now["first"] != now["updated"]:
            how += ", as an update that keeps the app's data"
    say(same, f"{new['label']} {how}, and Android reports that version" if same else
        f"{new['label']} was installed, but Android reports {now['name']} ({now['code']})")

    device.forget_crashes()
    trouble = device.start(package) or device.settles(package, wait)
    if trouble:
        say(False, f"it does not start: {trouble}")
    else:
        front = "" if device.in_front(package) else " (another window is in front of it)"
        device.stop(package)
        if not device.gone(package):
            # "Still running" has to be able to come out false, or it showed nothing above.
            say(False, f"it starts and is listed as running after {wait} s, but also after being stopped: "
                       "what this device says about running processes shows nothing")
        else:
            device.forget_crashes()
            again = device.start(package) or device.settles(package, wait)
            say(not again, f"it starts, is still running after {wait} s{front}, and starts again after being stopped"
                if not again else f"it starts once, but not again after being stopped: {again}")

    if foreign:
        if foreign["certificates"] == new["certificates"]:
            say(False, f"{Path(foreign['path']).name} is signed with the same key, so it shows nothing")
        else:
            refused = device.install(foreign["path"], replace=True)
            still = device.installed(package)["code"] == new["code"]
            say(refused and still, f"the same app signed with another key is refused by Android: {refused}"
                if refused and still else
                "Android took an APK signed with another key over the app, which no phone would do"
                if not refused else f"another key was refused ({refused}), but the installed version changed")
    return results


def report(on, results, out=sys.stdout):
    version = apkcheck.ANDROID_VERSIONS.get(on["sdk"], on["release"])
    title = f"Android {version} (API level {on['sdk']})"
    lines = [f"{title}, {on['model'] or 'a device'}:"]
    lines += [f"  {'ok  ' if passed else 'FAIL'}  {text}" for passed, text in results]
    print("\n".join(lines), file=out)
    passed = all(ok for ok, _ in results)
    if os.environ.get("GITHUB_ACTIONS") == "true":
        print(apkcheck.annotation("notice" if passed else "error", f"Tried on {title}", "\n".join(lines)), file=out)
    return passed


def main(argv=None):
    parser = argparse.ArgumentParser(description="Try a release APK on a device, as the update it is going to be.")
    parser.add_argument("apk", help="the APK that is going to be released")
    parser.add_argument("--over", help="the last release, signed with the same key: the APK is installed over it")
    parser.add_argument("--foreign", help="the same app signed with another key: Android has to refuse it")
    parser.add_argument("--wait", type=int, default=15, help="seconds the app has to keep running (default 15)")
    parser.add_argument("--adb", help="path of adb, if it is not found by itself")
    args = parser.parse_args(argv)

    adb = find_adb(args.adb)
    try:
        if not adb:
            raise DeviceError("adb was not found. It is in the Android SDK's platform-tools folder: pass --adb PATH")
        new = describe(args.apk)
        old = describe(args.over) if args.over else None
        foreign = describe(args.foreign) if args.foreign else None
        device = Device(adb)
        device.wait_until_booted()
        on = device.about()
        results = rehearse(device, new, old=old, foreign=foreign, wait=args.wait)
    except DeviceError as error:
        print(f"Nothing was tried: {error}", file=sys.stderr)
        if os.environ.get("GITHUB_ACTIONS") == "true":
            print(apkcheck.annotation("error", "Nothing was tried on a device", str(error)))
        return 2
    return 0 if report(on, results) else 1


if __name__ == "__main__":
    sys.exit(main())
