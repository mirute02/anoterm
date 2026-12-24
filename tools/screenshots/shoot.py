#!/usr/bin/env python3
"""Take the pictures the READMEs show.

Drives the debug build on an emulator against the throwaway host that
demo-host.sh sets up on the same machine, and saves what the screen shows.

    python3 tools/screenshots/shoot.py <password file> <output directory> [en|ja]

Needs adb on the PATH with one device attached, the debug APK built, and
demo-host.sh already run on this machine. Only the standard library is used.

Three things keep this from breaking every time the app changes:

  - Buttons are found by their label, and the labels are read from the app's
    own string resources, so rewording a button does not break the run.
  - Nothing assumes a screen or a font size. Before it taps text inside the
    terminal, the script has the far end paint two marker cells, finds them in
    a capture and works out the character grid from that.
  - A picture that fails is recorded and skipped; the others are still taken.

What ends up in the pictures is demo content from tools/screenshots/demo. The
app blocks screenshots by default. This run switches that off, in the
emulator's own install, through the preference the settings screen writes.
"""

from __future__ import annotations

import glob
import re
import subprocess
import sys
import time
import unicodedata
import xml.etree.ElementTree as ET
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
RES = REPO / "app/src/main/res"
PKG = "app.anoterm.debug"
ACTIVITY = PKG + "/app.anoterm.MainActivity"
HOST_LABEL = "devbox"
HOST_ADDRESS = "10.0.2.2"  # the emulator's name for the machine it runs on
HOST_PORT = "2222"
HOST_USER = "dev"
SESSION = "work"
PANE = SESSION + ":shop"
MARKER = bytes((255, 0, 255, 255))  # colour 201 of the 256, as the screen stores it
MARKS = (4, 6, 14, 26)  # row and column of each marker cell, counted from 1
EDIT = "android.widget.EditText"
KEY_BACK, KEY_DEL, KEY_MOVE_END = 4, 67, 123

OUT = Path("build/screenshots")
STR: dict[str, str] = {}
LOG_LINES: list[str] = []
SECRET = ""
SCREEN = (1080, 2400)


# ---------------------------------------------------------------- plumbing


def scrub(text: str) -> str:
    return text.replace(SECRET, "***") if SECRET else text


def log(message: str) -> None:
    line = scrub(time.strftime("%H:%M:%S ") + message)
    print(line, flush=True)
    LOG_LINES.append(line)
    try:
        (OUT / "run.log").write_text("\n".join(LOG_LINES) + "\n", encoding="utf-8")
    except OSError:
        pass


def run(cmd: list[str], data: bytes | None = None, timeout: int = 120, check: bool = True):
    try:
        result = subprocess.run(cmd, input=data, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise RuntimeError(scrub(f"{' '.join(cmd[:6])} ... did not finish in {timeout}s")) from None
    if check and result.returncode != 0:
        tail = result.stderr.decode("utf-8", "replace").strip()[-400:]
        raise RuntimeError(scrub(f"{' '.join(cmd[:3])} ... exited {result.returncode}: {tail}"))
    return result


def adb(*args: str, data: bytes | None = None, timeout: int = 120, check: bool = True):
    return run(["adb", *args], data=data, timeout=timeout, check=check)


def shell(command: str, check: bool = True, timeout: int = 60) -> str:
    return adb("shell", command, check=check, timeout=timeout).stdout.decode("utf-8", "replace")


def tmux(*args: str, check: bool = True) -> str:
    """Runs tmux on this machine as the demo user: the far end of the connection."""
    result = run(["sudo", "-u", HOST_USER, "-H", "tmux", *args], timeout=20, check=check)
    return result.stdout.decode("utf-8", "replace")


def shot(name: str) -> Path:
    path = OUT / f"{name}.png"
    path.write_bytes(adb("exec-out", "screencap", "-p").stdout)
    log(f"saved {path.name} ({path.stat().st_size} bytes)")
    return path


def raw_capture() -> tuple[int, int, bytes]:
    """The screen as RGBA bytes."""
    data = adb("exec-out", "screencap").stdout
    width = int.from_bytes(data[0:4], "little")
    height = int.from_bytes(data[4:8], "little")
    header = len(data) - width * height * 4
    if width <= 0 or height <= 0 or header not in (12, 16):
        raise RuntimeError(f"unexpected capture: {len(data)} bytes for {width}x{height}")
    return width, height, data[header:]


def load_strings(locale: str) -> dict[str, str]:
    """The app's labels by resource name, in the language the app will show."""
    found: dict[str, str] = {}
    folders = ["values"] + ([] if locale == "en" else [f"values-{locale}"])
    for folder in folders:
        for item in ET.parse(RES / folder / "strings.xml").getroot().iter("string"):
            text = "".join(item.itertext())
            found[item.get("name", "")] = text.replace("\\'", "'").replace('\\"', '"').replace("\\n", "\n")
    return found


# ------------------------------------------------------ accessibility tree


DUMP = (
    "rm -f /sdcard/window_dump.xml; "
    "uiautomator dump /sdcard/window_dump.xml >/dev/null 2>&1; "
    "cat /sdcard/window_dump.xml 2>/dev/null"
)


def dump(save_as: str | None = None) -> ET.Element | None:
    """The accessibility tree, or None while the screen will not hold still for it."""
    for _ in range(3):
        text = adb("exec-out", DUMP, check=False, timeout=60).stdout.decode("utf-8", "replace")
        start = text.find("<?xml")
        end = text.rfind("</hierarchy>")
        if start >= 0 and end > start:
            xml = text[start : end + len("</hierarchy>")]
            if save_as:
                (OUT / "debug").mkdir(exist_ok=True)
                (OUT / "debug" / f"{save_as}.xml").write_text(scrub(xml), encoding="utf-8")
            try:
                return ET.fromstring(xml)
            except ET.ParseError:
                pass
        time.sleep(1.0)
    return None


def bounds(node: ET.Element) -> tuple[int, int, int, int]:
    numbers = re.findall(r"-?\d+", node.get("bounds", ""))
    if len(numbers) != 4:
        return 0, 0, 0, 0
    x1, y1, x2, y2 = map(int, numbers)
    return x1, y1, x2, y2


def centre(node: ET.Element) -> tuple[int, int]:
    x1, y1, x2, y2 = bounds(node)
    return (x1 + x2) // 2, (y1 + y2) // 2


def nodes(root: ET.Element | None) -> list[ET.Element]:
    return [] if root is None else list(root.iter("node"))


def matching(root, text=None, contains=None, desc=None, cls=None) -> list[ET.Element]:
    found = []
    for node in nodes(root):
        if text is not None and node.get("text") != text:
            continue
        if contains is not None and contains not in (node.get("text") or ""):
            continue
        if desc is not None and node.get("content-desc") != desc:
            continue
        if cls is not None and node.get("class") != cls:
            continue
        x1, y1, x2, y2 = bounds(node)
        if x2 - x1 <= 0 or y2 - y1 <= 0:
            continue
        found.append(node)
    return found


def wait_until(what: str, test, timeout: float = 30.0):
    """Calls test(tree) until it returns something, and returns that."""
    deadline = time.time() + timeout
    while True:
        root = dump()
        dismiss_system_dialogs(root)
        result = test(root)
        if result:
            return result
        if time.time() > deadline:
            dump(save_as=f"missing-{slug(what)}")
            shot(f"missing-{slug(what)}")
            raise RuntimeError(f"did not find {what} within {timeout:.0f}s")
        time.sleep(1.0)


def find(what: str, timeout: float = 30.0, **query) -> ET.Element:
    return wait_until(what, lambda root: matching(root, **query), timeout)[0]


def tap_until(what: str, target, arrived, tries: int = 3, patience: float = 12.0):
    """Taps what target(tree) finds until arrived(tree) is true, and returns that.

    A tap can be lost: a system dialog may take it, or the screen may not be
    ready for it yet. So the tap is judged by what it was for.
    """
    for attempt in range(tries):
        deadline = time.time() + patience
        tapped = False
        while time.time() < deadline:
            root = dump()
            dismiss_system_dialogs(root)
            result = arrived(root)
            if result:
                return result
            hit = target(root)
            if hit and not tapped:
                tap_node(hit[0])
                tapped = True
            time.sleep(1.0)
        log(f"{what}: nothing happened, trying again")
    dump(save_as=f"missing-{slug(what)}")
    shot(f"missing-{slug(what)}")
    raise RuntimeError(f"{what}: the screen did not change")


def dismiss_system_dialogs(root: ET.Element | None) -> None:
    """Gets the system's own dialogs out of the way."""
    # A slow emulator sometimes says that something is not responding.
    for _ in range(5):
        if not any("isn't responding" in (n.get("text") or "") for n in nodes(root)):
            break
        for node in matching(root, text="Wait"):
            log("dismissing a 'not responding' dialog")
            tap_node(node)
            time.sleep(3)
        root = dump()
    # The notification permission, if granting it beforehand did not take.
    for node in nodes(root):
        if (node.get("resource-id") or "").endswith(":id/permission_allow_button"):
            log("allowing notifications in the system's dialog")
            tap_node(node)
            time.sleep(2)


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40]


# ------------------------------------------------------------------ input


def tap(x: float, y: float) -> None:
    shell(f"input tap {int(x)} {int(y)}")


def tap_node(node: ET.Element) -> None:
    tap(*centre(node))


def key(*codes: int) -> None:
    shell("input keyevent " + " ".join(str(c) for c in codes))


def type_text(text: str) -> None:
    if not re.fullmatch(r"[A-Za-z0-9._-]+", text):
        raise ValueError("only plain characters are typed here")
    shell(f"input text {text}")


def keyboard_shown() -> bool:
    return "mInputShown=true" in shell("dumpsys input_method", check=False)


def hide_keyboard() -> None:
    """The on-screen keyboard covers whatever is below the field being typed into.

    Back closes it, and is only sent while it is open: with the keyboard closed,
    Back would leave the screen.
    """
    for _ in range(2):
        if not keyboard_shown():
            return
        log("closing the on-screen keyboard")
        key(KEY_BACK)
        time.sleep(1.0)


def field(root: ET.Element | None, label: str) -> list[ET.Element]:
    """The text field that carries this label."""
    return [
        node
        for node in matching(root, cls=EDIT)
        if any(inner.get("text") == label for inner in node.iter("node") if inner is not node)
    ]


def fill(label_key: str, text: str, clear: int = 0, secret: bool = False) -> None:
    """Types into the text field with this label."""
    label = STR[label_key]
    shown = None
    for attempt in range(2):
        hide_keyboard()
        node = wait_until(f"the field {label}", lambda root: field(root, label), 15)[0]
        tap_node(node)
        time.sleep(0.6)
        if clear or attempt:
            key(KEY_MOVE_END)
            key(*([KEY_DEL] * max(clear, 24 if attempt else 0)))
        type_text(text)
        time.sleep(0.4)
        if secret:
            return
        hide_keyboard()
        after = field(dump(), label)
        shown = after[0].get("text") if after else None
        if shown == text:
            return
    log(f"the field {label} shows {shown!r} after typing {text!r}")


# ------------------------------------------------------------- the device


def prepare_device(apk: str, locale: str) -> None:
    global SCREEN
    adb("wait-for-device")
    size = re.search(r"(\d+)x(\d+)", shell("wm size"))
    if size:
        SCREEN = (int(size.group(1)), int(size.group(2)))
    log(f"device: Android {shell('getprop ro.build.version.release').strip()}, {SCREEN[0]}x{SCREEN[1]}")

    # A freshly booted emulator is slow enough for the launcher to be reported as
    # not responding, and that dialog lands on top of the app. With this setting
    # the system restarts such an app without asking. It is read when the
    # configuration changes, which the next line makes happen.
    shell("settings put global hide_error_dialogs 1", check=False)
    # The pictures are taken with the system set to dark. The app is dark either
    # way; light_system() looks at the other case when the pictures are done.
    shell("cmd uimode night yes", check=False)
    shell("cmd overlay enable com.android.internal.systemui.navbar.gestural", check=False)
    time.sleep(12)

    # A status bar that looks the same on every run.
    shell("settings put global sysui_demo_allowed 1")
    demo = "am broadcast -a com.android.systemui.demo -e command "
    for command in (
        "enter",
        "clock -e hhmm 0941",
        "battery -e level 100 -e plugged false",
        "network -e wifi show -e level 4 -e fully true",
        "network -e mobile hide",
        "notifications -e visible false",
    ):
        shell(demo + command, check=False)

    adb("install", "-r", "-g", apk, timeout=300)
    shell(f"pm clear {PKG}", check=False)  # the same start on every run
    shell(f"pm grant {PKG} android.permission.POST_NOTIFICATIONS", check=False)
    shell(f"cmd locale set-app-locales {PKG} --locales {locale}", check=False)
    prefs = (
        "<?xml version='1.0' encoding='utf-8' standalone='yes' ?>\n"
        "<map>\n"
        '    <boolean name="secure_screen" value="false" />\n'
        "</map>\n"
    )
    adb(
        "shell",
        f"run-as {PKG} sh -c 'mkdir -p shared_prefs && cat > shared_prefs/anoterm_prefs.xml'",
        data=prefs.encode(),
    )
    log("prefs: " + " ".join(shell(f"run-as {PKG} cat shared_prefs/anoterm_prefs.xml").split()))
    shell(f"am start -W -n {ACTIVITY}")
    time.sleep(2)


def host_rows(root: ET.Element | None) -> list[ET.Element]:
    """The demo host's row, when the host list is what is on screen."""
    if not matching(root, desc=STR["hosts_add"]):
        return []
    return [n for n in matching(root, contains=HOST_LABEL) if n.get("class") != EDIT]


def add_host(password: str) -> None:
    find("the add button", desc=STR["hosts_add"], timeout=60)
    dump(save_as="launch")
    shot("debug-launch")
    tap_until(
        "opening the host form",
        lambda root: matching(root, desc=STR["hosts_add"]),
        lambda root: field(root, STR["host_label"]),
    )
    fill("host_label", HOST_LABEL)
    fill("host_address", HOST_ADDRESS)
    fill("host_port", HOST_PORT, clear=6)
    fill("host_user", HOST_USER)
    fill("host_password", password, secret=True)

    # tmux: attach on connect, to the session the demo host prepared. The switch is
    # the checkable thing on the line of its label; the two chips above are checkable too.
    for _ in range(2):
        hide_keyboard()
        root = dump()
        if field(root, STR["host_tmux_session"]):
            break
        label = matching(root, text=STR["host_use_tmux"])
        if not label:
            raise RuntimeError("the tmux switch is not on screen")
        top, bottom = bounds(label[0])[1], bounds(label[0])[3]
        switches = [
            n
            for n in nodes(root)
            if n.get("checkable") == "true" and bounds(n)[1] < bottom and bounds(n)[3] > top
        ]
        if not switches:
            raise RuntimeError("no switch on the line of the tmux label")
        tap_node(switches[-1])
        time.sleep(1)
    fill("host_tmux_session", SESSION, clear=12)

    hide_keyboard()
    values = [n.get("text") or "" for n in matching(dump(save_as="host-form"), cls=EDIT)]
    log("form: " + " | ".join(values))
    shot("debug-host-form")
    tap_until("saving the host", lambda root: matching(root, text=STR["host_save"]), host_rows)


def attached() -> bool:
    return bool(tmux("list-clients", "-t", SESSION, check=False).strip())


def first_connection_notice(root: ET.Element | None) -> bool:
    """Presses OK on the notice the app shows when it first sees a host's key."""
    if not matching(root, text=STR["first_seen_title"]):
        return False
    shot("debug-first-connection")
    for ok in matching(root, text="OK")[:1]:
        tap_node(ok)
        time.sleep(1.5)
    return True


def connect() -> None:
    wait_until("the saved host in the list", host_rows, 15)
    shot("hosts")
    failed = STR["conn_failed"].split("%")[0].strip()
    deadline = time.time() + 120
    tapped_at = 0.0
    while not attached():
        if time.time() > deadline:
            shot("missing-attach")
            dump(save_as="missing-attach")
            raise RuntimeError("the app never attached to the tmux session")
        root = dump()
        dismiss_system_dialogs(root)
        rows = host_rows(root)
        if rows and time.time() - tapped_at > 10:
            tap_node(rows[0])  # again if the list is still there ten seconds later
            tapped_at = time.time()
        elif first_connection_notice(root):
            pass
        elif failed and matching(root, contains=failed):
            shot("missing-connection")
            dump(save_as="missing-connection")
            raise RuntimeError("the app reports that the connection failed")
        time.sleep(1)
    # The notice about the host's key can come up a moment after the session is
    # attached, and it then covers the terminal. So the terminal has to be seen
    # twice in a row, with nothing over it, before the run goes on.
    seen = 0
    for _ in range(12):
        root = dump()
        if first_connection_notice(root):
            seen = 0
        elif on_terminal(root):
            seen += 1
            if seen == 2:
                break
        time.sleep(1)
    size = tmux("display-message", "-p", "-t", PANE, "#{window_width}x#{window_height}").strip()
    log(f"attached: the terminal is {size}")
    dump(save_as="attached")
    shot("debug-attached")


# ---------------------------------------------------- the character grid


class Grid:
    """Where each terminal cell is on the screen."""

    def __init__(self, x0: float, y0: float, cell_w: float, cell_h: float):
        self.x0, self.y0, self.cell_w, self.cell_h = x0, y0, cell_w, cell_h

    def middle_of(self, row: int, col: int, width: int) -> tuple[float, float]:
        """Row and column counted from 0, width in cells."""
        return self.x0 + (col + width / 2) * self.cell_w, self.y0 + (row + 0.5) * self.cell_h


def find_markers(width: int, height: int, pixels: bytes) -> list[tuple[int, int, int, int]]:
    """Bounding boxes of the patches of marker colour, top to bottom."""
    stride = width * 4
    boxes: list[list[int]] = []
    for y in range(height):
        line = pixels[y * stride : (y + 1) * stride]
        first = line.find(MARKER)
        while first >= 0 and first % 4:
            first = line.find(MARKER, first + 1)
        if first < 0:
            continue
        last = line.rfind(MARKER)
        while last >= 0 and last % 4:
            last = line.rfind(MARKER, 0, last + 3)
        x1, x2 = first // 4, max(first, last) // 4
        if boxes and y - boxes[-1][3] <= 1:
            box = boxes[-1]
            box[0], box[2], box[3] = min(box[0], x1), max(box[2], x2), y
        else:
            boxes.append([x1, y, x2, y])
    return [(b[0], b[1], b[2], b[3]) for b in boxes]


def calibrate() -> Grid:
    r1, c1, r2, c2 = MARKS
    # Keys sent to a pane that is showing a message or its history are read as
    # commands for that view, not typed. Leave it first; this fails when there is
    # nothing to leave.
    tmux("send-keys", "-t", PANE, "-X", "cancel", check=False)
    tmux("send-keys", "-t", PANE, f"~/.demo/calibrate {r1} {c1} {r2} {c2}", "Enter")
    time.sleep(3)
    shot("debug-calibration")
    width, height, pixels = raw_capture()
    boxes = find_markers(width, height, pixels)
    tmux("send-keys", "-t", PANE, "C-c")
    time.sleep(0.5)
    if len(boxes) != 2:
        raise RuntimeError(f"expected two marker cells on screen, found {len(boxes)}: {boxes[:6]}")
    (ax, ay, ax2, ay2), (bx, by, _, _) = boxes
    cell_w = (bx - ax) / (c2 - c1)
    cell_h = (by - ay) / (r2 - r1)
    if not (4 < cell_w < 120 and 6 < cell_h < 240):
        raise RuntimeError(f"implausible cell size {cell_w:.1f} x {cell_h:.1f} from {boxes}")
    grid = Grid(ax - (c1 - 1) * cell_w, ay - (r1 - 1) * cell_h, cell_w, cell_h)
    log(
        f"grid: cells of {cell_w:.2f} x {cell_h:.2f} px from {grid.x0:.1f}, {grid.y0:.1f}; "
        f"a marker measured {ax2 - ax + 1} x {ay2 - ay + 1} px"
    )
    return grid


def cells(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


def pane_text() -> str:
    return tmux("capture-pane", "-p", "-t", PANE)


def locate(needle: str) -> tuple[int, int, int]:
    """Row, column and width in cells of a piece of text on the pane, lowest match."""
    lines = pane_text().split("\n")
    for row in range(len(lines) - 1, -1, -1):
        at = lines[row].find(needle)
        if at >= 0:
            return row, cells(lines[row][:at]), cells(needle)
    raise RuntimeError(f"{needle!r} is not on the pane")


def wait_for_pane(needle: str, timeout: float = 40.0) -> None:
    deadline = time.time() + timeout
    while needle not in pane_text():
        if time.time() > deadline:
            shot(f"missing-{slug(needle)}")
            raise RuntimeError(f"{needle!r} never appeared on the pane")
        time.sleep(0.7)


def tap_text(grid: Grid, needle: str) -> None:
    row, col, width = locate(needle)
    x, y = grid.middle_of(row, col, width)
    log(f"tap {needle!r}: row {row}, column {col} -> {x:.0f}, {y:.0f}")
    tap(x, y)


# ------------------------------------------------------------ the pictures


def on_terminal(root: ET.Element | None) -> bool:
    return bool(matching(root, desc=STR["tmux_tree_open"]))


def ensure_terminal() -> None:
    """Brings the terminal back if an earlier step left it."""
    for _ in range(4):
        root = dump()
        dismiss_system_dialogs(root)
        if on_terminal(root):
            return
        if first_connection_notice(root):
            log("closed the notice about the host's key")
            continue
        rows = host_rows(root)
        if rows:
            log("back on the host list; opening the terminal again")
            tap_node(rows[0])
        time.sleep(3)
    raise RuntimeError("the terminal is not on screen")


def close_sheet() -> None:
    """Back closes a sheet. On the bare terminal it would leave the screen, so look first."""
    for _ in range(6):
        root = dump()
        if root is not None:
            if not on_terminal(root) and not host_rows(root):
                key(KEY_BACK)
                time.sleep(1.5)
            return
        time.sleep(3)
    key(KEY_BACK)
    time.sleep(1.5)


def optional(name: str, step) -> None:
    """A picture that fails must not cost the ones after it."""
    try:
        step()
    except Exception as error:  # noqa: BLE001 - recorded, then the run goes on
        log(f"FAILED {name}: {error}")
        try:
            shot(f"failed-{name}")
            dump(save_as=f"failed-{name}")
        except Exception as inner:  # noqa: BLE001
            log(f"  and could not record it: {inner}")


def pictures(grid: Grid | None) -> None:
    for command in ("clear", "cat notes/plan.md", "python3 report.py"):
        tmux("send-keys", "-t", PANE, command, "Enter")
        time.sleep(0.7)
    wait_for_pane("http://localhost:5173")
    time.sleep(1)
    tmux("send-keys", "-t", PANE, "./deploy", "Enter")
    wait_for_pane("3. No")
    # The bar above the terminal lists the windows once the app has asked for them.
    try:
        wait_until("the window bar", lambda root: matching(root, contains="server"), 25)
    except RuntimeError as error:
        log(f"going on without it: {error}")
    time.sleep(2)
    (OUT / "debug").mkdir(exist_ok=True)
    (OUT / "debug" / "pane.txt").write_text(pane_text(), encoding="utf-8")
    dump(save_as="terminal")
    shot("terminal")

    def image() -> None:
        ensure_terminal()
        tap_text(grid, "out/sales.png")
        time.sleep(6)
        if on_terminal(dump(save_as="image")):
            raise RuntimeError("the tap opened nothing")
        shot("image")
        close_sheet()

    def document() -> None:
        ensure_terminal()
        tap_text(grid, "notes/plan.md")
        time.sleep(5)
        if on_terminal(dump(save_as="document")):
            raise RuntimeError("the tap opened nothing")
        shot("document")
        close_sheet()

    def page() -> None:
        ensure_terminal()
        tap_text(grid, "http://localhost:5173")
        time.sleep(10)
        close = matching(dump(save_as="page"), desc=STR["browser_close"])
        if not close:
            raise RuntimeError("no page opened beside the terminal")
        shot("page")
        tap_node(close[0])
        time.sleep(2)

    def answer() -> None:
        ensure_terminal()
        ones = matching(dump(save_as="pad"), text="1")
        if not ones:
            raise RuntimeError("the floating pad's 1 is not in the tree")
        tap_node(ones[-1])
        wait_for_pane("Live on staging", timeout=20)
        time.sleep(1)
        shot("answered")

    def windows() -> None:
        ensure_terminal()
        tap_node(find("the window list button", desc=STR["tmux_tree_open"], timeout=15))
        time.sleep(4)
        dump(save_as="windows")
        shot("windows")
        tap(SCREEN[0] - 24, SCREEN[1] // 2)  # outside the list, which closes it
        time.sleep(1.5)

    if grid is not None:
        optional("image", image)
        optional("document", document)
        optional("page", page)
    optional("answer", answer)
    optional("windows", windows)
    shot("debug-final")


# ------------------------------------------------------------ light system

STATUS_BAND = (0.012, 0.045)  # where the clock and the icons sit, as shares of the height
BUTTONS_BAND = (0.955, 0.995)  # where the three buttons of the navigation bar sit


def band_ink(width: int, height: int, pixels: bytes, band: tuple[float, float]) -> tuple[int, int, int]:
    """How bright a band of the screen is, and how much is drawn lighter and darker on it.

    The first number is the band's own brightness, from 0 to 255: the one in the
    middle of all its points. The other two count the points that are clearly
    lighter and clearly darker than that. Every second pixel is a point.
    """
    lumas = []
    for y in range(round(height * band[0]), round(height * band[1]), 2):
        row = y * width * 4
        for x in range(0, width, 2):
            at = row + x * 4
            lumas.append((pixels[at] * 299 + pixels[at + 1] * 587 + pixels[at + 2] * 114) // 1000)
    bar = sorted(lumas)[len(lumas) // 2]
    lighter = sum(1 for value in lumas if value > bar + 60)
    darker = sum(1 for value in lumas if value < bar - 12)
    return bar, lighter, darker


def start_afresh() -> None:
    shell(f"am start -W -n {ACTIVITY}")
    time.sleep(6)
    dismiss_system_dialogs(dump())


def light_system() -> None:
    """With the system set to light, the bars must still be drawn as for a dark app.

    The app is dark whatever the system is set to. It once left both bars to
    follow the system: dark icons on its dark status bar and, with three-button
    navigation, a white bar under the screen. How the bars are drawn is decided
    when the app's screen is created, so the app is stopped and started again
    here, with the system set to light.
    """
    problems = []
    shell(f"am force-stop {PKG}", check=False)
    shell("cmd uimode night no", check=False)
    time.sleep(4)
    start_afresh()
    shot("check-light-system")
    bar, lighter, darker = band_ink(*raw_capture(), STATUS_BAND)
    log(f"status bar with the system light: brightness {bar}, {lighter} points lighter, {darker} darker")
    if lighter < 40:
        problems.append("the clock and the icons in the status bar are not drawn light")

    # The same with three buttons instead of the gesture bar.
    shell(f"am force-stop {PKG}", check=False)
    shell("cmd overlay disable com.android.internal.systemui.navbar.gestural", check=False)
    time.sleep(8)
    mode = shell("settings get secure navigation_mode", check=False).strip()
    start_afresh()
    shot("check-light-three-buttons")
    if mode == "0":
        bar, lighter, darker = band_ink(*raw_capture(), BUTTONS_BAND)
        log(f"navigation bar with the system light: brightness {bar}, {lighter} points lighter, {darker} darker")
        if bar > 110:
            problems.append("the navigation bar is a light bar under the dark app")
        elif lighter < 40:
            problems.append("the buttons of the navigation bar are not drawn light")
    else:
        log(f"three-button navigation did not come on (navigation_mode={mode or 'unknown'}): not checked")

    if problems:
        raise RuntimeError("; ".join(problems))


def keep_logcat() -> None:
    text = adb("logcat", "-d", "-t", "3000", check=False).stdout.decode("utf-8", "replace")
    wanted = [line for line in text.split("\n") if re.search(r"AndroidRuntime|FATAL|ANR in|anoterm", line, re.I)]
    (OUT / "debug").mkdir(exist_ok=True)
    (OUT / "debug" / "logcat.txt").write_text(scrub("\n".join(wanted[-400:])) + "\n", encoding="utf-8")


def main() -> int:
    global OUT, SECRET
    if len(sys.argv) not in (3, 4):
        print(__doc__)
        return 2
    SECRET = Path(sys.argv[1]).read_text(encoding="utf-8").strip()
    OUT = Path(sys.argv[2])
    locale = sys.argv[3] if len(sys.argv) == 4 else "en"
    OUT.mkdir(parents=True, exist_ok=True)
    STR.update(load_strings(locale))
    apks = sorted(glob.glob(str(REPO / "app/build/outputs/apk/debug/*.apk")))
    if not apks:
        log("no debug APK: run ./gradlew assembleDebug first")
        return 1
    status = 0
    prepared = False
    try:
        prepare_device(apks[0], locale)
        prepared = True
        add_host(SECRET)
        connect()
        try:
            grid = calibrate()
        except Exception as error:  # noqa: BLE001 - the pictures without a tap can still be taken
            log(f"FAILED calibration: {error}")
            grid = None
        pictures(grid)
    except Exception as error:  # noqa: BLE001 - the record of the failure is the point
        log(f"STOPPED: {error}")
        status = 1
        try:
            shot("failed-run")
            dump(save_as="failed-run")
        except Exception as inner:  # noqa: BLE001
            log(f"could not record the failure: {inner}")
    if prepared:
        # Needs the installed app and nothing else, so it runs even when the
        # pictures stopped half-way.
        optional("light-system", light_system)
    try:
        keep_logcat()
    except Exception as error:  # noqa: BLE001
        log(f"could not keep the device log: {error}")
    if any(line.split(" ", 1)[-1].startswith("FAILED") for line in LOG_LINES):
        status = 1
    log("done" if status == 0 else "finished with failures")
    return status


if __name__ == "__main__":
    sys.exit(main())
