#!/usr/bin/env bash
# Fetch a published release to look at, and the release before it.
#
#   published.sh APKS SOURCE              the latest release
#   ASKED=v0.22.1 published.sh APKS SOURCE
#
# APKS/this gets the release's APK, and APKS/before the APK of the release
# people have had until then. SOURCE/app/build.gradle.kts becomes the build file
# of the commit the release is tagged on, for apkcheck.py --built-from SOURCE.
# In a workflow the step's outputs are tag, commit, apk and before: the last two
# are file names, and `before` is empty for a first release.
#
# It needs `gh` and `jq`, and GITHUB_REPOSITORY (owner/name). It only reads.
set -euo pipefail

apks="$1" source="$2"
repo="${GITHUB_REPOSITORY:?say which repository: GITHUB_REPOSITORY=owner/name}"
here="$(cd "$(dirname "$0")" && pwd)"

stop() {
  echo "::error title=Nothing to look at::$1"
  exit 1
}

# If GitHub cannot be asked, the script stops here.
releases="$(gh api "repos/$repo/releases?per_page=100")"
published="$(jq 'map(select(.draft | not)) | sort_by(.published_at)' <<< "$releases")"
tag="${ASKED:-$(jq -r 'map(select(.prerelease | not)) | last | .tag_name // empty' <<< "$published")}"
[ -n "$tag" ] || stop "No release has been published."
[[ "$tag" =~ ^[A-Za-z0-9._-]+$ ]] || stop "\"$tag\" is not the tag of a release."
at="$(jq -r --arg tag "$tag" 'map(select(.tag_name == $tag)) | first | .published_at // empty' <<< "$published")"
[ -n "$at" ] || stop "There is no published release $tag."
before="$(jq -r --arg at "$at" \
  'map(select((.prerelease | not) and .published_at < $at)) | last | .tag_name // empty' <<< "$published")"
commit="$(gh api "repos/$repo/commits/$tag" --jq .sha)"

mkdir -p "$apks/this" "$source/app"
gh release download "$tag" --repo "$repo" --pattern '*.apk' --dir "$apks/this" \
  || stop "The release $tag has no APK attached."
mapfile -t found < <(find "$apks/this" -name '*.apk' | sort)
[ "${#found[@]}" -eq 1 ] || stop "The release $tag has ${#found[@]} APKs attached, and one is expected."
apk="$(basename "${found[0]}")"

last=""
if [ -n "$before" ]; then
  mkdir -p "$apks/before"
  if gh release download "$before" --repo "$repo" --pattern '*.apk' --dir "$apks/before"; then
    last="$(basename "$(find "$apks/before" -name '*.apk' | sort | head -n 1)")"
  fi
fi

gh api "repos/$repo/contents/app/build.gradle.kts?ref=$commit" \
  -H "Accept: application/vnd.github.raw" > "$source/app/build.gradle.kts"
read -r name code < <(python3 "$here/release.py" --print version --root "$source")
if [ "$tag" != "v$name" ]; then
  echo "::error title=The tag and the version disagree::The release is tagged $tag, and the build file of that commit says $name ($code)."
  exit 1
fi

{
  echo "tag=$tag"
  echo "commit=$commit"
  echo "apk=$apk"
  echo "before=$last"
} >> "${GITHUB_OUTPUT:-/dev/stdout}"

if [ -n "$last" ]; then
  echo "::notice title=The release looked at::$tag, published $at: $apk, from commit $commit. Before it: $before, $last."
else
  echo "::notice title=The release looked at::$tag, published $at: $apk, from commit $commit. No release with an APK came before it, so it is tried as a first install."
fi
