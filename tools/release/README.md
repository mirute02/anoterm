# Releasing

A release is the APK people install over the one they already have. Android
allows that only when both are signed with the same key, and a file that has
been downloaded cannot be called back. So the steps are scripted, and the
result is read back from the APK before anything is published.

The owner's side of it — where the key lives, and the one-time set-up — is in
[`docs/RELEASE_SIGNING.md`](../../docs/RELEASE_SIGNING.md).

## On the machine that holds the key

```bash
python3 tools/release/release.py
```

1. **Is main ready?** The checkout has to be `main`, with nothing uncommitted,
   at the commit GitHub has. `CHANGELOG.md` has to start with the version in
   `app/build.gradle.kts`. The version must not have been released.
2. **Build**, from scratch: `./gradlew clean assembleRelease` without caches.
3. **Check the APK** with `apkcheck.py` (below), also against the APK of the
   last release, which `gh` fetches: the same certificate, a higher version code.
4. **The release**: `build/release/anoterm-X.Y.Z.apk`, the release's text made
   from the changelog section, and a **draft** release created with
   [`gh`](https://cli.github.com/) on the commit that was built.

A draft is visible only to people who can write to the repository. Install its
APK over the app on a phone, then press "Publish release". The tag is created
at that moment.

| | |
| --- | --- |
| `--publish` | publish at once instead of leaving a draft |
| `--check` | stop after step 1 |
| `--rehearse` | go through all four steps with a key made for the occasion and deleted afterwards. Nothing is published. This is how to try the steps on a machine |
| `--title TEXT` | the release's title, instead of one made from the changelog |

Without `gh`, step 4 stops after writing the two files and says how to create
the release by hand.

## From GitHub

`.github/workflows/release.yml` — Actions, Release, Run workflow — does the
same on GitHub's machines.

- **rehearsal** needs nothing. It builds, signs with a throwaway key both ways
  (after the build, as the workflow does, and by the build, as `release.py`
  does), checks the results, tries the APK on emulators (below), and shows
  what the release would say.
- **draft** runs on main only and needs the key stored as secrets of an
  environment named `release`. It goes through the rehearsal first, and signs
  with the project's key only when all of it passed. It ends with a draft
  release.

The key is only present in the job that signs. That job runs neither Gradle
nor an emulator: it is handed the unsigned APK and signs it with `sign.sh`, in
the way the build's own signing would have.

## On a device

The release build is the minified one, and nothing else in the repository ever
runs it. `ondevice.py` does, on whatever device `adb` reaches:

```bash
python3 tools/release/ondevice.py NEW.apk --over LAST-RELEASE.apk --foreign OTHER-KEY.apk
```

1. installs the last release and starts it once
2. installs the new APK over it, as an update, and asks Android which version
   it has now
3. starts it, looks after a while that it is still running and has not
   crashed, stops it and starts it again
4. offers the same build signed with another key, which Android has to refuse

The workflow runs this on emulators with Android 7.0, the oldest the app
supports, and Android 14. No rehearsal has the project's key, so the last
release is signed again with the run's throwaway key first; what is inside it
stays what was published. It removes the app from the device before it starts:
use an emulator, not a phone whose copy of the app holds anything.

## After a release is published

`.github/workflows/published.yml` runs when a release is published, however it
was made, a release made by hand included. It also runs by hand for any
release: Actions, Published release, Run workflow, and a tag such as `v0.22.1`.
It only reads:

- `published.sh` fetches the release's APK, the APK of the release before it,
  and the build file of the commit the release is tagged on
- `apkcheck.py` checks the APK against its own source (`--built-from`), the
  project's certificate and the release before it
- `ondevice.py` installs it on the emulators over the release before it and
  starts it. Both APKs carry the project's signature, so this is the update as
  people's phones will see it
- the same commit is built again, and `apkcheck.py APK --compare BUILT.apk`
  compares the files inside. A build is not promised to come out the same on
  another machine, so a difference is a warning that names the files, and not
  a failure

## What `apkcheck.py` looks at

Everything is read from the APK itself:

- package, version name and version code
- not debuggable, not test-only
- one signer, schemes v1, v2 and v3, and the certificate `README.md` publishes
  (verifying the signature needs `apksigner` from the Android SDK's build tools)
- with `--updates LAST-RELEASE.apk`: the same certificate as that APK, and a
  higher version code, without which neither Android nor an app catalog takes
  it for an update
- nothing in the signing block but signatures and padding. The build tools
  would add a list of the app's dependencies there that only Google can read,
  and `app/build.gradle.kts` leaves it out. The releases up to 0.22.1 were
  built before that and carry it: given the source of such a release with
  `--built-from`, the check names the list instead of refusing it
- the commit recorded in the APK is the commit being released
- what is stored uncompressed sits where Android wants it
- no path below somebody's home directory inside. More words to refuse — a
  name, an address — can be listed in the environment variable
  `ANOTERM_RELEASE_FORBID`, separated by commas

```bash
python3 tools/release/apkcheck.py anoterm-X.Y.Z.apk --certificate project
```

checks any APK against the project's certificate, a downloaded one included.

Its first lines give two SHA-256 values: one of the APK file, and one of the
files inside it with the signature's own files left out. The second is the
same for every APK built from the same source with the same tools, whoever
signed it, so it is the value to compare a build of your own against.

## Tests

```bash
python3 -m unittest discover -s tools/release
```
