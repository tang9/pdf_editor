"""Generate the app icons from icon.png.

  icon_mac.png  1024x1024, transparent background, artwork on Apple's icon grid
                (824x824 centered, soft drop shadow) - used for the Dock at runtime
  icon.icns     macOS bundle icon, made from icon_mac.png
  icon.ico      Windows icon, transparent background, no extra margin
  icon_app.png  512x512 transparent version - window / taskbar icon on Windows & Linux

icon.png itself is never modified. If it has an opaque, near-white background around
the artwork (as is common for exported artwork), that background is removed by
flood-filling from the corners, with anti-aliased edges.

Requires Pillow (`pip install pillow`). Run it after changing icon.png, or let the
build scripts call it automatically.
"""
import os

from PIL import Image, ImageChops, ImageDraw, ImageFilter

ICO_SIZES = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
MAC_CANVAS = 1024
MAC_ARTWORK = 824          # Apple's macOS icon grid: 824x824 artwork on a 1024 canvas
BG_TOLERANCE = 40          # how far from white a pixel may be and still count as background
EDGE_BAND = 4              # px band at the border where colors are un-mixed from white


def remove_white_background(src: Image.Image) -> Image.Image:
    """Return an RGBA copy of `src` with the near-white area connected to the image
    corners made transparent. Images that already have transparency are returned as is."""
    if src.mode in ("RGBA", "LA") and src.getextrema()[-1][0] < 250:
        return src.convert("RGBA")
    rgb = src.convert("RGB")
    w, h = rgb.size
    marker = (255, 0, 255)
    flood = rgb.copy()
    for corner in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1)):
        if flood.getpixel(corner) != marker and min(flood.getpixel(corner)) > 255 - BG_TOLERANCE:
            ImageDraw.floodfill(flood, corner, marker, thresh=BG_TOLERANCE)
    # Background mask: 255 where the flood reached
    diff = ImageChops.difference(flood, Image.new("RGB", (w, h), marker)).convert("L")
    bg = diff.point(lambda v: 255 if v == 0 else 0)

    # Alpha: 0 in the background; at the edge, estimate coverage from "how far from
    # white" the pixel is, so the anti-aliased rim does not keep a white halo.
    band = bg.filter(ImageFilter.MaxFilter(2 * EDGE_BAND + 1))
    out = rgb.convert("RGBA")
    px = out.load()
    bgp, bandp = bg.load(), band.load()
    for y in range(h):
        for x in range(w):
            if bgp[x, y]:
                px[x, y] = (0, 0, 0, 0)
            elif bandp[x, y]:
                r, g, b, _ = px[x, y]
                a = (255 - min(r, g, b)) / 255.0
                if a <= 0.02:
                    px[x, y] = (0, 0, 0, 0)
                    continue
                a = min(1.0, a * 1.15)
                un = [max(0, min(255, round((c - 255 * (1 - a)) / a))) for c in (r, g, b)]
                px[x, y] = (*un, round(a * 255))
    return out


def square_trim(img: Image.Image, margin_frac=0.0) -> Image.Image:
    """Crop to the visible artwork and center it on a transparent square canvas."""
    bbox = img.getchannel("A").getbbox() or (0, 0, *img.size)
    art = img.crop(bbox)
    side = round(max(art.size) * (1 + 2 * margin_frac))
    canvas = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    canvas.paste(art, ((side - art.width) // 2, (side - art.height) // 2), art)
    return canvas


def mac_icon(art: Image.Image) -> Image.Image:
    """Place the artwork on Apple's grid with a soft drop shadow."""
    art = art.copy()
    art.thumbnail((MAC_ARTWORK, MAC_ARTWORK), Image.LANCZOS)
    canvas = Image.new("RGBA", (MAC_CANVAS, MAC_CANVAS), (0, 0, 0, 0))
    ox, oy = (MAC_CANVAS - art.width) // 2, (MAC_CANVAS - art.height) // 2
    shadow_alpha = art.getchannel("A").point(lambda v: v * 0.30)
    shadow = Image.new("RGBA", art.size, (0, 0, 0, 0))
    shadow.putalpha(shadow_alpha)
    layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    layer.paste(shadow, (ox, oy + 10), shadow)
    canvas = Image.alpha_composite(canvas, layer.filter(ImageFilter.GaussianBlur(14)))
    canvas.alpha_composite(art, (ox, oy))
    return canvas


def main():
    # This script lives in tools/; all icons live in ../assets/
    here = os.path.dirname(os.path.abspath(__file__))
    assets = os.path.join(os.path.dirname(here), "assets")
    src_path = os.path.join(assets, "icon.png")
    if not os.path.exists(src_path):
        print("assets/icon.png not found - skipping icon generation.")
        return
    art = square_trim(remove_white_background(Image.open(src_path)))

    mac = mac_icon(art)
    mac.save(os.path.join(assets, "icon_mac.png"))
    mac.save(os.path.join(assets, "icon.icns"), format="ICNS")
    art.resize((256, 256), Image.LANCZOS).save(
        os.path.join(assets, "icon.ico"), format="ICO", sizes=ICO_SIZES)
    art.resize((512, 512), Image.LANCZOS).save(os.path.join(assets, "icon_app.png"))
    print("Generated icon_mac.png, icon_app.png, icon.icns and icon.ico in assets/")


if __name__ == "__main__":
    main()
