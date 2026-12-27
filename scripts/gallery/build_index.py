"""Builds thumbnails and media.json for the gallery. Only reads the photos.

Run again after adding files to the Organized folder; existing thumbnails are reused.
Windows supplies the still for each video and decodes HEIC photos, so no video tools are needed.
"""
import ctypes, datetime as dt, hashlib, json, os, re
from ctypes import wintypes as wt
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from PIL import Image, ImageOps

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent / "Organized"
THUMBS = HERE / "thumbs"
CONVERTED = HERE / "converted"
IMG = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".heic", ".heif"}
VID = {".mp4", ".mov", ".webm", ".3gp", ".mkv"}
GROUPS = {"Photos": "camera", "Videos": "camera", "Instagram": "instagram", "WhatsApp": "whatsapp",
          "Screenshots": "screenshots", "Albums and scans": "albums", "Pictures from apps": "albums"}
Image.MAX_IMAGE_PIXELS = 300_000_000


class GUID(ctypes.Structure):
    _fields_ = [("a", ctypes.c_ulong), ("b", ctypes.c_ushort), ("c", ctypes.c_ushort), ("d", ctypes.c_ubyte * 8)]


class BITMAP(ctypes.Structure):
    _fields_ = [("type", ctypes.c_long), ("w", ctypes.c_long), ("h", ctypes.c_long), ("stride", ctypes.c_long),
                ("planes", ctypes.c_ushort), ("bpp", ctypes.c_ushort), ("bits", ctypes.c_void_p)]


class HEADER(ctypes.Structure):
    _fields_ = [("size", wt.DWORD), ("w", ctypes.c_long), ("h", ctypes.c_long), ("planes", wt.WORD), ("bpp", wt.WORD),
                ("comp", wt.DWORD), ("isize", wt.DWORD), ("x", ctypes.c_long), ("y", ctypes.c_long), ("used", wt.DWORD), ("imp", wt.DWORD)]


def windows_image(path, px):
    """The picture Windows itself shows for a file, at up to px pixels."""
    ole, shell, gdi, user = ctypes.OleDLL("ole32"), ctypes.OleDLL("shell32"), ctypes.WinDLL("gdi32"), ctypes.WinDLL("user32")
    try:
        ole.CoInitialize(None)
    except OSError:
        pass
    iid = GUID(0xBCC18B79, 0xBA16, 0x442F, (ctypes.c_ubyte * 8)(0x80, 0xC4, 0x8A, 0x59, 0xC3, 0x0C, 0x46, 0x3B))
    item, hbm = ctypes.c_void_p(), wt.HBITMAP()
    shell.SHCreateItemFromParsingName(ctypes.c_wchar_p(str(path)), None, ctypes.byref(iid), ctypes.byref(item))
    vt = ctypes.cast(ctypes.cast(item, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
    try:
        get = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, wt.SIZE, ctypes.c_int, ctypes.POINTER(wt.HBITMAP))(vt[3])
        get(item, wt.SIZE(px, px), 0x9, ctypes.byref(hbm))
        gdi.GetObjectW.argtypes = [wt.HANDLE, ctypes.c_int, ctypes.c_void_p]
        gdi.GetDIBits.argtypes = [wt.HDC, wt.HBITMAP, wt.UINT, wt.UINT, ctypes.c_void_p, ctypes.c_void_p, wt.UINT]
        gdi.DeleteObject.argtypes = [wt.HANDLE]
        user.GetDC.argtypes, user.GetDC.restype, user.ReleaseDC.argtypes = [wt.HWND], wt.HDC, [wt.HWND, wt.HDC]
        b = BITMAP()
        gdi.GetObjectW(hbm, ctypes.sizeof(b), ctypes.byref(b))
        head, buf = HEADER(40, b.w, -abs(b.h), 1, 32, 0, 0, 0, 0, 0, 0), ctypes.create_string_buffer(b.w * abs(b.h) * 4)
        dc = user.GetDC(None)
        lines = gdi.GetDIBits(dc, hbm, 0, abs(b.h), buf, ctypes.byref(head), 0)
        user.ReleaseDC(None, dc)
        if not lines:
            raise OSError("Windows returned no picture")
        return Image.frombuffer("RGB", (b.w, abs(b.h)), buf.raw, "raw", "BGRX", 0, 1).copy()
    finally:
        if hbm:
            gdi.DeleteObject(hbm)
        ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vt[2])(item)


def is_heic(path):
    with open(path, "rb") as f:
        b = f.read(12)
    return b[4:8] == b"ftyp"


def taken(path, exif):
    n = path.name
    m = re.search(r"(?<!\d)((?:19|20)\d\d)[-_]?(0[1-9]|1[0-2])[-_]?(0[1-9]|[12]\d|3[01])(?:[-_ ]?([01]\d|2[0-3])[-_.]?([0-5]\d)[-_.]?([0-5]\d))?", n)
    if m:
        try:
            d = dt.datetime(int(m[1]), int(m[2]), int(m[3]), int(m[4] or 12), int(m[5] or 0), int(m[6] or 0))
            if d < dt.datetime.now() + dt.timedelta(days=2):
                return d
        except ValueError:
            pass
    if exif:
        try:
            return dt.datetime.strptime(str(exif).strip("\0 "), "%Y:%m:%d %H:%M:%S")
        except ValueError:
            pass
    return dt.datetime.fromtimestamp(path.stat().st_mtime)


def colour(im):
    px = list(im.convert("RGB").resize((12, 12), Image.BOX).getdata())
    w = [1 + (max(p) - min(p)) / 24 for p in px]
    return [round(sum(p[i] * k for p, k in zip(px, w)) / sum(w)) for i in range(3)]


def work(rel):
    path = ROOT / rel
    mid = hashlib.sha1(rel.encode("utf-8")).hexdigest()[:14]
    video = path.suffix.lower() in VID
    out = THUMBS / f"{mid}.webp"
    try:
        exif, size, col, still = None, None, [70, 74, 82], 1
        t = None
        if video:
            if out.exists():
                t = Image.open(out)
            else:
                try:
                    t = windows_image(path, 900)
                except OSError:
                    size, still = (16, 9), 0
        elif is_heic(path):
            jpg = CONVERTED / f"{mid}.jpg"
            if not jpg.exists():
                windows_image(path, 2400).save(jpg, "JPEG", quality=90)
            t = Image.open(jpg)
        else:
            im = Image.open(path)
            e = im.getexif()
            exif = e.get_ifd(0x8769).get(0x9003) or e.get(0x0132)
            size = im.size[::-1] if e.get(0x0112) in (5, 6, 7, 8) else im.size
            if out.exists():
                im.close()
                t = Image.open(out)
            else:
                if im.format == "JPEG":
                    im.draft("RGB", (1100, 1100))
                t = ImageOps.exif_transpose(im)
        if t is not None:
            t = t.convert("RGBA" if "A" in t.getbands() or t.mode == "P" else "RGB")
            size, col = size or t.size, colour(t)
            if not out.exists():
                t.thumbnail((900, 440), Image.LANCZOS)
                t.save(out, "WEBP", quality=76, method=3)
        top, *rest = rel.split("\\")
        album = rest[0] if top == "Albums and scans" else (rest[0] + ", " + rest[1].lower() if top == "WhatsApp" else "")
        return {"id": mid, "p": rel, "g": GROUPS[top], "v": int(video), "w": size[0], "h": size[1], "c": col,
                "t": taken(path, exif).strftime("%Y-%m-%dT%H:%M:%S"), "a": album, "s": still}
    except Exception as ex:
        return {"error": f"{rel}: {type(ex).__name__}: {ex}"}


def main():
    THUMBS.mkdir(exist_ok=True)
    CONVERTED.mkdir(exist_ok=True)
    rels = [str(f.relative_to(ROOT)) for top in GROUPS if (ROOT / top).is_dir() for f in (ROOT / top).rglob("*")
            if f.is_file() and f.suffix.lower() in IMG | VID and "Stickers" not in str(f)]
    with ProcessPoolExecutor(max(2, (os.cpu_count() or 4) - 4)) as ex:
        res = list(ex.map(work, rels, chunksize=16))
    bad = [r["error"] for r in res if "error" in r]
    good = sorted((r for r in res if "error" not in r), key=lambda r: (r["t"], r["p"]), reverse=True)
    (HERE / "media.json").write_text(json.dumps(good, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"indexed {len(good)} ({sum(r['v'] for r in good)} videos, {sum(1 for r in good if not r['s'])} without a still); unreadable {len(bad)}")
    print("\n".join(bad[:12]))
    print("thumbs MB", round(sum(f.stat().st_size for f in THUMBS.iterdir()) / 1048576))


if __name__ == "__main__":
    main()
