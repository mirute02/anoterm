#!/usr/bin/env python3
"""Demo content for the screenshot run.

Prints a small table whose first column mixes full-width and half-width text,
writes a chart, and names three things the terminal can open with a tap.
The figures are made up.
"""
import unicodedata
from pathlib import Path

ROWS = [
    ("東京", "Tokyo", 1284, 12),
    ("大阪", "Osaka", 967, 4),
    ("서울", "Seoul", 842, -3),
    ("上海", "Shanghai", 731, 9),
]


def cells(text: str) -> int:
    """Columns the text takes on a terminal: full-width characters take two."""
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


def pad(text: str, columns: int) -> str:
    return text + " " * (columns - cells(text))


def chart(path: Path) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    names = [row[1] for row in ROWS]
    units = [row[2] for row in ROWS]
    colours = ["#f59e0b" if row[3] < 0 else "#3b82f6" for row in ROWS]
    fig, ax = plt.subplots(figsize=(6, 4), dpi=160)
    bars = ax.bar(names, units, color=colours, width=0.6)
    for bar, row in zip(bars, ROWS):
        ax.text(
            bar.get_x() + bar.get_width() / 2,
            bar.get_height() + 20,
            f"{row[3]:+d}%",
            ha="center",
            fontsize=11,
        )
    ax.set_title("Units sold by store")
    ax.set_ylim(0, max(units) * 1.15)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)


def main() -> None:
    # 27 columns wide: the pad that floats over the terminal starts at the 28th
    # on the screen the pictures are taken on.
    rule = " " + "─" * 26
    print(f" {pad('Store', 13)}{'Units':>6}{'Change':>7}")
    print(rule)
    for native, name, units, change in ROWS:
        print(f" {pad(native + ' ' + name, 13)}{units:>6,}{change:>+6d}%")
    print(rule)
    out = Path("out")
    out.mkdir(exist_ok=True)
    chart(out / "sales.png")
    # Short labels: with the page pane open the pad sits beside these lines.
    print(" img out/sales.png")
    print(" doc notes/plan.md")
    print(" web http://localhost:5173")


if __name__ == "__main__":
    main()
