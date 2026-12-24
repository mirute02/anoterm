# README screenshots

The pictures at the top of the READMEs are taken by a script. The app is
developed with no device attached, and a picture taken by hand comes from
someone's own phone, with their own hosts on it.

## What a run does

`.github/workflows/screenshots.yml` does four things:

1. It builds the debug APK.
2. It runs `demo-host.sh`, which sets up a throwaway SSH host on the build
   machine: a user with a random password, an `sshd` of its own on
   `127.0.0.1:2222`, two tmux sessions and the small project in `demo/`.
3. It starts an emulator and runs `shoot.py`, which adds that host in the app,
   connects, and saves the screen at each step.
4. It runs `prepare.py`, which writes README-sized copies that hold the picture
   and nothing else.

The result is the run's `screenshots` artifact. Its `readme/` folder holds the
files for `docs/images/`; the rest is there to debug a run that went wrong.

The pictures are taken with the system set to dark. The app is dark either
way, and when the pictures are done the run starts it once more with the
system set to light and checks that both system bars are still drawn as for a
dark app: light icons in the status bar (`check-light-system.png`) and, with
three-button navigation, a dark bar with light buttons under the screen
(`check-light-three-buttons.png`). Both once followed the system: dark icons
on the app's dark bar, and a white bar under it. The run fails if the check
does, and the check is made even when the pictures could not be taken.

## What the pictures show

Demo content. The table, the chart, the note and the page come from `demo/`,
and the figures in them are made up. The question with numbered answers is
`demo/deploy`, a few lines of shell. It is not the output of a coding agent:
one cannot run here without an account, and a picture should not pretend.

The host exists only on the build machine, which is deleted when the job ends.
Its prompt and its tmux status line are set by `demo-host.sh`, so the build
machine's own name is never on screen.

The app blocks screenshots by default. The run switches that off in the
emulator's own install, by writing the preference the settings screen writes.
Nothing in the app is changed for it.

## Taking them again

On GitHub: Actions, Screenshots, Run workflow. Then download the artifact and
copy `readme/*.png` over `docs/images/`.

The app catalogs show the same four pictures, from copies under
`fastlane/metadata/android/`. `python3 tools/check-listing.py --sync` copies
them again, and CI fails while the two differ.

Run workflow also asks for the emulator's Android version, as an API level, and
its system image. The pictures in the READMEs are from the default, level 34.
Another level is for making the check above on that version; the pictures may
not come out there.

Look at every picture before committing it. A picture cannot be taken back out
of a repository's history.

On a branch whose name starts with `claude/`, a push that changes these files
or the workflow starts a run as well, and a second job copies the result to the
branch `claude/screenshots-scratch`, replacing what was there. That is for a
session that can push to the repository but cannot download an artifact: it
fetches that branch instead. Delete the branch once the pictures are in.

## When the app changes

`shoot.py` finds buttons by their label and reads the labels from
`app/src/main/res/values/strings.xml`, so rewording a button does not break it.
Renaming a string resource does: the names it uses are at the places it looks
them up, as `STR["..."]`.

It does not assume a screen or a font size. Before it taps text inside the
terminal it has the far end paint two marker cells (`helpers/calibrate`), finds
them in a capture, and works out the character grid from that.
