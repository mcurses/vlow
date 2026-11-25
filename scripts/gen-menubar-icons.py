"""Render the menubar status icons from SF Symbols into assets/menubar/.

Run: uv run python scripts/gen-menubar-icons.py
Outputs 80x80 PNGs (rumps scales them to 20pt in the status bar):
  mark.png     idle          (template)  vlow's mark, from mark.svg
  mark-dim.png model loading (template, 40% alpha)
  mark-recording.png recording (color, vlow's purple: between the app icon's
               magenta and lavender, ~3.5:1 on light and dark menu bars)
  waveform.png transcribing  (template)  SF Symbol
  warn.png     warmup failed (template)  SF Symbol
"""

from pathlib import Path

from AppKit import (
    NSBitmapImageRep,
    NSColor,
    NSCompositingOperationSourceOver,
    NSFontWeightRegular,
    NSGraphicsContext,
    NSImage,
    NSImageSymbolConfiguration,
    NSPNGFileType,
)
from Foundation import NSMakeRect

OUT_DIR = Path(__file__).resolve().parents[1] / "assets" / "menubar"
CANVAS = 80  # px; drawn glyph is scaled to fit with a little padding


def render(symbol: str, out_name: str, color=None, alpha: float = 1.0) -> None:
    img = NSImage.imageWithSystemSymbolName_accessibilityDescription_(symbol, None)
    if img is None:
        raise SystemExit(f"SF Symbol not found: {symbol}")
    cfg = NSImageSymbolConfiguration.configurationWithPointSize_weight_(
        64, NSFontWeightRegular
    )
    if color is not None:
        cfg = cfg.configurationByApplyingConfiguration_(
            NSImageSymbolConfiguration.configurationWithPaletteColors_([color])
        )
    img = img.imageWithSymbolConfiguration_(cfg)

    rep = NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
        None, CANVAS, CANVAS, 8, 4, True, False, "NSCalibratedRGBColorSpace", 0, 0
    )
    ctx = NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep)
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.setCurrentContext_(ctx)

    # Fit the glyph into the canvas preserving aspect ratio, centered.
    size = img.size()
    pad = 4
    scale = min((CANVAS - 2 * pad) / size.width, (CANVAS - 2 * pad) / size.height)
    w, h = size.width * scale, size.height * scale
    img.drawInRect_fromRect_operation_fraction_(
        NSMakeRect((CANVAS - w) / 2, (CANVAS - h) / 2, w, h),
        NSMakeRect(0, 0, size.width, size.height),
        NSCompositingOperationSourceOver,
        alpha,
    )
    NSGraphicsContext.restoreGraphicsState()

    out = OUT_DIR / out_name
    rep.representationUsingType_properties_(NSPNGFileType, None).writeToFile_atomically_(
        str(out), True
    )
    print(f"wrote {out}")


MARK_SVG = OUT_DIR / "mark.svg"
MARK_FILL = 18 / 22  # the mark fills 18pt of the 22pt status-item canvas


def render_mark(out_name: str, color=None, alpha: float = 1.0) -> None:
    img = NSImage.alloc().initWithContentsOfFile_(str(MARK_SVG))
    if img is None:
        raise SystemExit(f"cannot read {MARK_SVG}")
    rep = NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
        None, CANVAS, CANVAS, 8, 4, True, False, "NSCalibratedRGBColorSpace", 0, 0
    )
    ctx = NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep)
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.setCurrentContext_(ctx)
    side = CANVAS * MARK_FILL
    size = img.size()
    rect = NSMakeRect((CANVAS - side) / 2, (CANVAS - side) / 2, side, side)
    img.drawInRect_fromRect_operation_fraction_(
        rect, NSMakeRect(0, 0, size.width, size.height), NSCompositingOperationSourceOver, alpha
    )
    if color is not None:
        from AppKit import NSCompositingOperationSourceAtop, NSRectFillUsingOperation

        color.set()
        NSRectFillUsingOperation(NSMakeRect(0, 0, CANVAS, CANVAS), NSCompositingOperationSourceAtop)
    NSGraphicsContext.restoreGraphicsState()
    out = OUT_DIR / out_name
    rep.representationUsingType_properties_(NSPNGFileType, None).writeToFile_atomically_(str(out), True)
    print(f"wrote {out}")


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    render_mark("mark.png")
    render_mark("mark-dim.png", alpha=0.4)
    render_mark(
        "mark-recording.png",
        color=NSColor.colorWithCalibratedRed_green_blue_alpha_(179 / 255, 97 / 255, 161 / 255, 1.0),
    )
    render("waveform", "waveform.png")
    render("exclamationmark.triangle.fill", "warn.png")


if __name__ == "__main__":
    main()
