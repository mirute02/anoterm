#!/usr/bin/env python3
"""Release the version that is on main.

    python3 tools/release/release.py             build, check, leave a draft release
    python3 tools/release/release.py --publish   the same, published at once
    python3 tools/release/release.py --check     only say whether main is ready
    python3 tools/release/release.py --rehearse  go through it with a throwaway key
                                                 (with --check: say, but never stop)

Run it on the machine that holds the signing key (docs/RELEASE_SIGNING.md).
It does, in order, what is easy to get wrong by hand:

 1. makes sure this checkout is main, has nothing uncommitted and is the commit
    GitHub has, that CHANGELOG.md starts with the version in the build file,
    and that this version has not been released before
 2. builds from that commit, from scratch
 3. reads the result back with apkcheck.py: version, signature, certificate,
    and that it can be the update of the last release, whose APK it fetches
 4. names the APK, writes the release's text from the changelog, and creates
    the release as a draft with `gh` (GitHub's command line), on the commit
    that was built

A draft is visible to the owner only. Install its APK over the app on a phone,
and press "Publish release" when it works.

Without `gh` the last step is left to do by hand, and the script says how.

A rehearsal builds and checks in the same way, but signs with a key it makes
for the occasion and deletes afterwards, and publishes nothing. It is how the
steps are tried on a machine, or by a workflow, that must not hold the real key.
"""
import argparse
import datetime
import hashlib
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import apkcheck
import project

GRADLE = ["clean", "assembleRelease", "--no-build-cache", "--no-configuration-cache", "--no-daemon"]
OUTPUT = "app/build/outputs/apk/release"


class Stop(Exception):
    """The release cannot go on. The message says why and what to do."""


def run(args, root, capture=True):
    return subprocess.run(
        [str(a) for a in args], cwd=str(root), universal_newlines=True,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.PIPE if capture else None,
    )


def git(root, *args):
    done = run(["git", *args], root)
    if done.returncode != 0:
        raise Stop(f"git {' '.join(args)} failed: {done.stderr.strip() or done.stdout.strip()}")
    return done.stdout.strip()


def changed_files(root):
    """Paths that differ from the commit, or that git does not know."""
    done = run(["git", "status", "--porcelain"], root)
    if done.returncode != 0:
        raise Stop("git status failed: " + done.stderr.strip())
    return [line[3:] for line in done.stdout.splitlines() if line.strip()]


def repository(root):
    """owner/name on GitHub, from the address of `origin`."""
    address = git(root, "remote", "get-url", "origin")
    match = re.search(r"github\.com[:/]+([^/]+)/([^/]+?)(?:\.git)?/?$", address)
    return f"{match.group(1)}/{match.group(2)}" if match else None


def ready(root, today, ci=False, gh=None):
    """([(passed, sentence)], facts) for the checkout at `root`."""
    results, facts = [], {}

    def say(passed, text):
        results.append((bool(passed), text))

    commit = git(root, "rev-parse", "HEAD")
    facts["commit"] = commit
    dirty = changed_files(root)
    if ci:
        say(not dirty, "nothing uncommitted" if not dirty else
            "the checkout has changes: " + ", ".join(dirty[:5]))
    else:
        branch = git(root, "rev-parse", "--abbrev-ref", "HEAD")
        wrong = []
        if branch != "main":
            wrong.append(f"this is {branch}, and releases are built from main")
        if dirty:
            wrong.append("uncommitted changes (" + ", ".join(dirty[:5])
                         + "): commit them or put them aside, so that the APK is what the commit says")
        say(not wrong, "; ".join(wrong) if wrong else "on main, nothing uncommitted")
        listed = run(["git", "ls-remote", "origin", "refs/heads/main"], root)
        there = listed.stdout.split()[0] if listed.returncode == 0 and listed.stdout.strip() else None
        if there is None:
            say(False, "could not ask GitHub where main is: " + (listed.stderr.strip() or "no answer"))
        else:
            say(there == commit, "the same commit as main on GitHub" if there == commit else
                f"main on GitHub is {there[:7]} and this checkout is {commit[:7]}: push or pull first")

    try:
        name, code = project.version(root)
        facts.update(name=name, code=code)
        date, body = project.changelog_entry(name, root)
        facts.update(date=date, body=body)
        try:
            # One day of slack: a workflow's clock is UTC and the owner's is not.
            ahead = (datetime.date.fromisoformat(date) - today).days
        except ValueError:
            raise project.ProjectError(f"{project.CHANGELOG} dates {name} {date}, which is not a day")
        earlier = (f" ({-ahead} days ago: the changelog's dates are the days of publication, "
                   "so correct this one if that matters to you)") if ahead < -1 else ""
        say(ahead <= 1, f"{project.CHANGELOG} starts with {name}, dated {date}{earlier}" if ahead <= 1 else
            f"{project.CHANGELOG} dates {name} {date}, and today is only {today.isoformat()}: "
            "correct the date, commit, push, and start again")
        project.certificate(root)
    except project.ProjectError as error:
        say(False, str(error))
        return results, facts

    tag = project.tag(name)
    tagged = run(["git", "ls-remote", "--tags", "origin", f"refs/tags/{tag}"], root)
    if tagged.returncode != 0:
        say(False, "could not ask GitHub for its tags: " + (tagged.stderr.strip() or "no answer"))
    else:
        exists = bool(tagged.stdout.strip())
        draft = False
        if not exists and gh:
            seen = run([gh, "release", "view", tag, "--json", "isDraft"], root)
            draft = seen.returncode == 0
        say(not exists and not draft,
            f"{tag} has not been released" if not exists and not draft else
            f"a draft release {tag} is already there: publish it or delete it first" if draft else
            f"{tag} has been released already. A new release needs a new version in {project.BUILD_FILE}")

    whats_new = Path(project.STORE_METADATA) / "en-US" / "changelogs" / f"{code}.txt"
    if (Path(root) / project.STORE_METADATA).is_dir():
        say((Path(root) / whats_new).is_file(), f"the app catalogs' what's-new text is there ({whats_new})"
            if (Path(root) / whats_new).is_file() else
            f"{whats_new} is missing: the app catalogs show it as this version's what's new")
    return results, facts


def show(results, soft=False):
    """Print the results. With `soft`, a failure is a note and nothing stops."""
    lines = [f"  {'ok  ' if passed else 'note' if soft else 'FAIL'}  {text}" for passed, text in results]
    print("\n".join(lines))
    passed = all(ok for ok, _ in results)
    if os.environ.get("GITHUB_ACTIONS") == "true":
        level = "notice" if passed or soft else "error"
        print(apkcheck.annotation(level, "Is this commit ready to be released?", "\n".join(lines)))
    return soft or passed


def throwaway_key(folder):
    """A signing key for one rehearsal: (properties for the build, SHA-256 of its certificate)."""
    keytool = shutil.which("keytool")
    if not keytool:
        raise Stop("keytool was not found. It comes with the JDK that the build itself needs")
    store, alias = Path(folder) / "rehearsal.jks", "rehearsal"
    password = secrets.token_hex(16)
    environment = dict(os.environ, REHEARSAL_PASSWORD=password)
    made = subprocess.run(
        [keytool, "-genkeypair", "-keystore", str(store), "-alias", alias, "-keyalg", "RSA",
         "-keysize", "4096", "-validity", "2", "-dname", "CN=AnoTerm rehearsal, O=not for release",
         "-storepass:env", "REHEARSAL_PASSWORD", "-keypass:env", "REHEARSAL_PASSWORD"],
        env=environment, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True,
    )
    exported = Path(folder) / "rehearsal.der"
    if made.returncode == 0:
        made = subprocess.run(
            [keytool, "-exportcert", "-keystore", str(store), "-alias", alias,
             "-storepass:env", "REHEARSAL_PASSWORD", "-file", str(exported)],
            env=environment, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True,
        )
    if made.returncode != 0:
        raise Stop("keytool could not make a throwaway key: " + made.stdout.strip()[-300:])
    properties = [
        f"-PANOTERM_STORE_FILE={store}", f"-PANOTERM_STORE_PASSWORD={password}",
        f"-PANOTERM_KEY_ALIAS={alias}", f"-PANOTERM_KEY_PASSWORD={password}",
    ]
    return properties, hashlib.sha256(exported.read_bytes()).hexdigest()


def rehearse(root, args, gh):
    """The whole release with a key made for it. Nothing is published and nothing is kept."""
    print("1/4  Is main ready?  (a rehearsal goes on whatever this says)")
    results, facts = ready(root, datetime.date.today(), ci=args.ci, gh=gh)
    show(results, soft=True)
    if "body" not in facts:
        raise Stop("the version or its changelog section could not be read, and the rest depends on them")
    name, code, commit = facts["name"], facts["code"], facts["commit"]
    with tempfile.TemporaryDirectory(prefix="anoterm-rehearsal-") as folder:
        properties, throwaway = throwaway_key(folder)
        print(f"\n2/4  Building {name} ({code}) from {commit[:7]}, signed with a throwaway key")
        built = build(root, properties + args.gradle_arg)

        print("\n3/4  Checking the APK")
        checks = apkcheck.inspect(
            built, certificate=throwaway, version_name=name, version_code=code,
            revision=commit, forbid=[str(Path.home())],
        )
        passed = apkcheck.report(built, checks)
        refused = apkcheck.inspect(built, certificate=project.certificate(root),
                                   version_name=name, version_code=code)
        gate = any(not ok and "not the expected" in text for ok, text in refused)
        print(f"  {'ok  ' if gate else 'FAIL'}  checked against the project's certificate, this APK is "
              + ("refused, as an APK signed with any other key must be" if gate else "NOT refused"))
        built.unlink()

    print("\n4/4  The release  (not created: this is a rehearsal)")
    print(f"  title: {args.title or project.release_title(name, facts['body'])}")
    print(f"  file:  {project.apk_name(name)}")
    print("  text:  " + project.release_notes(name, root).replace("\n", "\n         ").rstrip())
    if not (passed and gate):
        raise Stop("the rehearsal found a problem: see FAIL above")
    print("\nThe rehearsal went through. Its key and its APK are deleted; nothing was published.")
    return 0


def build(root, extra):
    wrapper = "gradlew.bat" if os.name == "nt" else "./gradlew"
    done = run([wrapper, *GRADLE, *extra], root, capture=False)
    if done.returncode != 0:
        raise Stop("the build failed; its own output above says where")
    signed = Path(root) / OUTPUT / "app-release.apk"
    if signed.is_file():
        return signed
    if (Path(root) / OUTPUT / "app-release-unsigned.apk").is_file():
        raise Stop(
            "the build came out unsigned, so this machine has no signing properties. They belong in "
            "~/.gradle/gradle.properties (ANOTERM_STORE_FILE and the three beside it): "
            "docs/RELEASE_SIGNING.md, section 2"
        )
    raise Stop(f"the build finished without {OUTPUT}/app-release.apk")


def last_release(root, gh):
    """The APK of the last published release, fetched to compare the new one with.

    None when it cannot be had: no `gh` here, or nothing has been released yet.
    """
    if not gh:
        return None
    folder = Path(root) / "build" / "release" / "last"
    shutil.rmtree(str(folder), ignore_errors=True)
    done = run([gh, "release", "download", "--pattern", "*.apk", "--dir", folder], root)
    found = sorted(folder.glob("*.apk")) if done.returncode == 0 else []
    return found[0] if found else None


def by_hand(repo, name, apk, notes):
    where = f"https://github.com/{repo}/releases/new" if repo else "the repository's Releases page, Draft a new release"
    return (
        "To publish it by hand:\n"
        f"  1. open {where}\n"
        f"  2. tag: {project.tag(name)}, to be created on main when the release is published\n"
        f"  3. paste the text of {notes}\n"
        f"  4. attach {apk}"
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description="Release the version that is on main.")
    parser.add_argument("--publish", action="store_true", help="publish the release instead of leaving a draft")
    parser.add_argument("--check", action="store_true", help="only say whether main is ready to be released")
    parser.add_argument("--rehearse", action="store_true",
                        help="go through the release with a throwaway key; nothing is published")
    parser.add_argument("--ci", action="store_true", help="the checkout is a workflow's, not a person's")
    parser.add_argument("--title", help="the release's title, instead of one made from the changelog")
    parser.add_argument("--print", dest="show", choices=["version", "notes", "title"],
                        help="print one fact about the version on this checkout and stop")
    parser.add_argument("--gradle-arg", action="append", default=[], help="passed on to Gradle")
    parser.add_argument("--root", default=str(project.ROOT), help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    root = Path(args.root)

    try:
        if args.show:
            name, code = project.version(root)
            if args.show == "version":
                print(name, code)
            elif args.show == "notes":
                print(project.release_notes(name, root), end="")
            else:
                print(args.title or project.release_title(name, project.changelog_entry(name, root)[1]))
            return 0

        gh = shutil.which("gh")
        if args.rehearse and not args.check:
            return rehearse(root, args, gh)
        print("1/4  Is main ready?")
        results, facts = ready(root, datetime.date.today(), ci=args.ci, gh=gh)
        if not show(results, soft=args.rehearse):
            raise Stop("main is not ready to be released: see FAIL above")
        if args.check:
            if all(passed for passed, _ in results):
                print(f"\nReady: {facts['name']} ({facts['code']}) at {facts['commit'][:7]}.")
            else:
                print("\nA release would stop here. A rehearsal goes on.")
            return 0
        name, code, commit = facts["name"], facts["code"], facts["commit"]

        print(f"\n2/4  Building {name} ({code}) from {commit[:7]}")
        built = build(root, args.gradle_arg)
        touched = changed_files(root)
        if touched:
            raise Stop("the build changed files that git tracks, so the APK is not what the commit says: "
                       + ", ".join(touched[:5]))

        print("\n3/4  Checking the APK")
        forbid = [w for w in os.environ.get("ANOTERM_RELEASE_FORBID", "").split(",") if w.strip()]
        forbid.append(str(Path.home()))
        last = last_release(root, gh)
        checks = apkcheck.inspect(
            built, certificate=project.certificate(root), version_name=name,
            version_code=code, revision=commit, forbid=forbid, updates=last,
        )
        if last is None:
            checks.append((True, "(not compared with the last release's APK: " +
                           ("`gh` found no release with one)" if gh else "that needs `gh`)")))
        if not apkcheck.report(built, checks):
            raise Stop("this APK must not be released: see FAIL above. Nothing was published")

        print("\n4/4  The release")
        folder = root / "build" / "release"
        folder.mkdir(parents=True, exist_ok=True)
        apk = folder / project.apk_name(name)
        shutil.copyfile(str(built), str(apk))
        notes = folder / f"anoterm-{name}.md"
        notes.write_text(project.release_notes(name, root), encoding="utf-8")
        title = args.title or project.release_title(name, facts["body"])
        print(f"  {apk.relative_to(root)}  SHA-256 {hashlib.sha256(apk.read_bytes()).hexdigest()}")
        print(f"  {notes.relative_to(root)}")
        repo = repository(root)
        if not gh:
            print("\n`gh` is not installed here, so the release itself is left to you.")
            print(by_hand(repo, name, apk.relative_to(root), notes.relative_to(root)))
            return 0
        create = [gh, "release", "create", project.tag(name), str(apk), "--target", commit,
                  "--title", title, "--notes-file", str(notes)]
        if not args.publish:
            create.append("--draft")
        done = run(create, root)
        if done.returncode != 0:
            print(f"\n`gh` could not create the release: {done.stderr.strip()}")
            print(by_hand(repo, name, apk.relative_to(root), notes.relative_to(root)))
            return 1
        print(f"  {done.stdout.strip()}")
        if args.publish:
            print(f"\n{name} is published.")
        else:
            print(f"\n{name} is a draft, which only you can see. Open it on the phone, install the APK over the\n"
                  "app you have, and press \"Publish release\" when it works. Delete the draft if it does not.")
        return 0
    except (Stop, project.ProjectError) as stop:
        print(f"\nStopped: {stop}", file=sys.stderr)
        if os.environ.get("GITHUB_ACTIONS") == "true":
            print(apkcheck.annotation("error", "The release stopped", str(stop)))
        return 1


if __name__ == "__main__":
    sys.exit(main())
