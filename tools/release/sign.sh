#!/usr/bin/env bash
# Sign an unsigned release APK with apksigner.
#
#   KEYSTORE=... STORE_PASSWORD=... KEY_ALIAS=... KEY_PASSWORD=... \
#     tools/release/sign.sh app-release-unsigned.apk anoterm-1.2.3.apk
#
# This is how the release workflow signs: after the build, in a job of its own,
# so that the key is never on a machine while Gradle and its plugins run there.
# On the owner's machine the build itself signs, from ~/.gradle/gradle.properties.
# apkcheck.py reads either result in the same way.
#
# The result is made to match what the build's own signing gives, which is what
# every published release carries: schemes v1, v2 and v3 (app/build.gradle.kts
# says why each), the v1 files named CERT, and every entry left where the build
# put it.
set -euo pipefail

unsigned="${1:?usage: sign.sh UNSIGNED-APK SIGNED-APK}"
signed="${2:?usage: sign.sh UNSIGNED-APK SIGNED-APK}"
: "${KEYSTORE:?the path of the keystore}" "${KEY_ALIAS:?the name of the key in it}"
: "${STORE_PASSWORD:?the keystore password}" "${KEY_PASSWORD:?the key password}"

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
apksigner="${APKSIGNER:-$(python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import apkcheck; print(apkcheck.find_apksigner() or "")' "$here")}"
if [ -z "$apksigner" ]; then
  echo "apksigner was not found. It is in the Android SDK's build-tools folder." >&2
  exit 1
fi
version="$("$apksigner" --version 2>/dev/null | tail -n 1)"
echo "signing with $apksigner ($version)"

# The build aligned what the APK stores uncompressed. Newer versions of the tool
# can be told to leave that alone; older ones align again by their own rules,
# and apkcheck.py then says whether the result is still right.
keep=()
alignment="aligned again by the tool's own rules"
if "$apksigner" sign --help 2>&1 | grep -q -- "--alignment-preserved"; then
  keep=(--alignment-preserved true)
  alignment="every entry left where the build put it"
fi

"$apksigner" sign \
  --ks "$KEYSTORE" --ks-key-alias "$KEY_ALIAS" \
  --ks-pass env:STORE_PASSWORD --key-pass env:KEY_PASSWORD \
  --v1-signing-enabled true --v1-signer-name CERT \
  --v2-signing-enabled true --v3-signing-enabled true --v4-signing-enabled false \
  ${keep[@]+"${keep[@]}"} \
  --out "$signed" "$unsigned"
echo "signed: $signed ($alignment)"
if [ "${GITHUB_ACTIONS:-}" = true ]; then
  echo "::notice title=Signed after the build::$(basename "$signed") was signed with apksigner $version; $alignment."
fi
