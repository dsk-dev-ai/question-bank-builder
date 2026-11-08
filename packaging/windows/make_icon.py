from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).with_name("question-bank-builder.ico")


def build(size: int = 256) -> Image.Image:
    scale = size / 128
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)

    def box(*values: float) -> tuple[int, int, int, int]:
        return tuple(int(value * scale) for value in values)  # type: ignore[return-value]

    draw.rounded_rectangle(box(0, 0, 128, 128), radius=24 * scale, fill="#173f5f")
    draw.polygon(
        [box(34, 24, 76, 24)[:2], box(94, 42, 94, 42)[:2], box(94, 104, 94, 104)[:2], box(34, 104, 34, 104)[:2]],
        fill="#f7f9fc",
    )
    draw.polygon(
        [box(76, 24, 76, 24)[:2], box(94, 42, 94, 42)[:2], box(76, 42, 76, 42)[:2]],
        fill="#c9d8e6",
    )
    for y, right in ((56, 78), (68, 78), (80, 66)):
        draw.rounded_rectangle(box(44, y, right, y + 5), radius=2 * scale, fill="#173f5f")
    draw.ellipse(box(68, 68, 108, 108), fill="#2e86ab")
    draw.line(
        [box(79, 88, 79, 88)[:2], box(85, 94, 85, 94)[:2], box(97, 81, 97, 81)[:2]],
        fill="#ffffff",
        width=max(1, int(5 * scale)),
        joint="curve",
    )
    return image


def main() -> None:
    image = build(256)
    image.save(
        OUT,
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    image.save(OUT.with_suffix(".png"), format="PNG")
    print(OUT)


if __name__ == "__main__":
    main()
