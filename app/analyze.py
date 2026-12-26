"""Onderzoek van één fotobestand. Draait in een los werkproces."""
import hashlib
import io
import os
import subprocess
import tempfile
from datetime import datetime

import numpy as np
from PIL import Image, ImageFile, ImageOps

Image.MAX_IMAGE_PIXELS = 400_000_000
ImageFile.LOAD_TRUNCATED_IMAGES = True

JPEG_EXT = {".jpg", ".jpeg"}
RAW_EXT = {".nef", ".nrw", ".cr2", ".cr3", ".arw", ".dng", ".raf", ".orf", ".rw2"}
OTHER_EXT = {".png", ".tif", ".tiff"}
ALL_EXT = JPEG_EXT | RAW_EXT | OTHER_EXT

VERSION = 2  # ophogen als de herkenning wijzigt: dan wordt opnieuw onderzocht
THUMB = 400


def kind_of(path):
    ext = os.path.splitext(path)[1].lower()
    return "jpeg" if ext in JPEG_EXT else "raw" if ext in RAW_EXT else "other"


def djpeg(data, scale="1/4"):
    """Decodeert met libjpeg en geeft (beeld of None, meldingen)."""
    p = subprocess.run(["djpeg", "-scale", scale, "-pnm"], input=data,
                       capture_output=True, timeout=90)
    messages = p.stderr.decode("utf-8", "replace").strip()
    img = None
    if p.stdout:
        try:
            img = Image.open(io.BytesIO(p.stdout))
            img.load()
            img = img.convert("RGB")
        except Exception:
            img = None
    return img, messages


def pillow_strict(data):
    """Beeld volgens Pillow, alleen als het zonder fouten te lezen is."""
    try:
        ImageFile.LOAD_TRUNCATED_IMAGES = False
        with Image.open(io.BytesIO(data)) as im:
            im.load()
            return im.convert("RGB")
    except Exception:
        return None
    finally:
        ImageFile.LOAD_TRUNCATED_IMAGES = True


def scan_start(data):
    """Positie van de beelddata (na SOS) van het hoofdbeeld, of None."""
    i, n = 2, len(data)
    while i + 4 <= n:
        if data[i] != 0xFF:
            return None
        marker = data[i + 1]
        if marker == 0xFF:
            i += 1
            continue
        if marker == 0x01 or 0xD0 <= marker <= 0xD8:
            i += 2
            continue
        length = (data[i + 2] << 8) | data[i + 3]
        if marker == 0xDA:
            return i + 2 + length
        i += 2 + length
    return None


def pixel_checks(img, aligned=True):
    """Zoekt sporen van schade in het beeld zelf. Geeft (niveau, redenen)."""
    a = np.asarray(img, dtype=np.int16)
    h, w, _ = a.shape
    level, reasons = 0, []
    if h < 32 or w < 32:
        return level, reasons

    # 1. Egaal grijs van libjpeg (128,128,128): ontbrekende beelddata.
    cell = 8
    ch, cw = h // cell, w // cell
    c = a[: ch * cell, : cw * cell].reshape(ch, cell, cw, cell, 3)
    lo, hi = c.min(axis=(1, 3)), c.max(axis=(1, 3))
    grey = ((lo >= 126) & (hi <= 130) & ((hi - lo) <= 1)).all(axis=2)
    frac = float(grey.mean())
    full_rows = 0
    for row in grey[::-1]:
        if row.mean() < 0.98:
            break
        full_rows += 1
    if full_rows / ch >= 0.02:
        level = 2
        reasons.append(f"Grijs vlak onderaan ({round(full_rows / ch * 100)}%)")
    elif frac >= 0.20:
        level = 2
        reasons.append(f"Grijze vlakken ({round(frac * 100)}%)")
    elif frac >= 0.03:
        level = 1
        reasons.append(f"Mogelijk grijs vlak ({round(frac * 100)}%)")

    # 2. Onderkant bestaat uit herhaalde, identieke regels (uitgesmeerd beeld).
    rowdiff = np.abs(np.diff(a, axis=0)).max(axis=(1, 2))
    same = 0
    for d in rowdiff[::-1]:
        if d > 1:
            break
        same += 1
    if level < 2 and same / h >= 0.04:
        tail = a[h - 1]
        if tail.std(axis=0).max() > 6 and 8 < tail.mean() < 247:
            level = 2
            reasons.append(f"Uitgesmeerde strook onderaan ({round(same / h * 100)}%)")

    # 3. Plotselinge kleursprong over de volle breedte (verschoven of verkleurd deel).
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    chroma = np.stack([r - g, b - g], axis=2)
    jump = np.abs(np.diff(chroma, axis=0)).max(axis=2)
    wide = (jump > 28).mean(axis=1)
    hits = np.where(wide[4:-4] > 0.90)[0] + 4
    for y in hits:
        if aligned and (y + 1) % 2:
            continue  # JPEG-schade begint altijd op een blokrand
        above = chroma[max(0, y - 6): y + 1].mean(axis=(0, 1))
        below = chroma[y + 1: y + 8].mean(axis=(0, 1))
        if np.abs(above - below).max() > 45:
            level = max(level, 1)
            reasons.append("Plotselinge kleurverschuiving")
            break
    return level, reasons


def dhash(img):
    g = img.convert("L")
    a = np.asarray(g.resize((9, 8), Image.LANCZOS), dtype=np.int16)
    b = np.asarray(g.resize((8, 9), Image.LANCZOS), dtype=np.int16)
    bits = np.concatenate([(a[:, 1:] > a[:, :-1]).ravel(), (b[1:, :] > b[:-1, :]).ravel()])
    return np.packbits(bits).tobytes().hex()  # 128 bits


def sharpness(img):
    g = img.convert("L")
    g.thumbnail((1000, 1000))
    a = np.asarray(g, dtype=np.float32)
    if min(a.shape) < 16:
        return 0.0
    lap = -4 * a[1:-1, 1:-1] + a[:-2, 1:-1] + a[2:, 1:-1] + a[1:-1, :-2] + a[1:-1, 2:]
    # het scherpste deel telt, zodat een onscherpe achtergrond niet meetelt
    bh, bw = lap.shape[0] // 8, lap.shape[1] // 8
    if not bh or not bw:
        return float(lap.var())
    blocks = lap[: bh * 8, : bw * 8].reshape(8, bh, 8, bw).var(axis=(1, 3)).ravel()
    return float(np.sort(blocks)[-6:].mean())


def exif_taken(img):
    try:
        ex = img.getexif()
        sub = ex.get_ifd(0x8769)
        value = sub.get(36867) or sub.get(36868)
        return datetime.strptime(str(value)[:19], "%Y:%m:%d %H:%M:%S").timestamp()
    except Exception:
        return None


def raw_taken(path):
    """Opnamemoment van een RAW volgens exiftool."""
    try:
        p = subprocess.run(["exiftool", "-s3", "-DateTimeOriginal", path],
                           capture_output=True, text=True, timeout=60)
        return datetime.strptime(p.stdout.strip()[:19], "%Y:%m:%d %H:%M:%S").timestamp()
    except Exception:
        return None


def raw_orientation(data):
    """EXIF-oriëntatie van de RAW zelf; die geldt ook voor de ingebouwde JPEG."""
    try:
        import rawpy
        with rawpy.imread(io.BytesIO(data)) as raw:
            return {0: 1, 3: 3, 5: 8, 6: 6}.get(raw.sizes.flip)
    except Exception:
        return None


def carve_jpeg(data):
    """Grootste leesbare JPEG die in een ander bestand verstopt zit."""
    starts, i = [], 0
    while len(starts) < 40:
        i = data.find(b"\xff\xd8\xff", i)
        if i < 0:
            break
        starts.append(i)
        i += 3
    best, best_px = None, 0
    for s in starts:
        try:
            with Image.open(io.BytesIO(data[s:])) as im:
                px = im.width * im.height
        except Exception:
            continue
        if px > best_px:
            best, best_px = data[s:], px
    if best is None:
        return None
    end = best.find(b"\xff\xd9", scan_start(best) or 0)
    return best[: end + 2] if end > 0 else best


def raw_preview(path, data):
    """Ingebouwde JPEG van een RAW, of None."""
    try:
        import rawpy
        with rawpy.imread(io.BytesIO(data)) as raw:
            thumb = raw.extract_thumb()
            if thumb.format == rawpy.ThumbFormat.JPEG and len(thumb.data) > 100_000:
                return bytes(thumb.data)
    except Exception:
        pass
    return carve_jpeg(data)


def decode_raw(data):
    """Leest de RAW-gegevens volledig uit. Geeft (beeld, breedte, hoogte, meldingen)."""
    import rawpy
    # LibRaw meldt beschadigingen op stderr in plaats van een fout te geven
    with tempfile.TemporaryFile() as err:
        saved = os.dup(2)
        os.dup2(err.fileno(), 2)
        try:
            with rawpy.imread(io.BytesIO(data)) as raw:
                size = (raw.sizes.width, raw.sizes.height)
                if raw.sizes.flip in (5, 6):
                    size = size[::-1]
                rgb = raw.postprocess(half_size=True, use_camera_wb=True, output_bps=8)
        finally:
            os.dup2(saved, 2)
            os.close(saved)
        err.seek(0)
        messages = err.read().decode("utf-8", "replace").strip()
    return Image.fromarray(rgb), size[0], size[1], messages


def analyze(path, thumb_path):
    res = {"status": 0, "reasons": [], "width": 0, "height": 0, "sha": None,
           "hash": None, "sharp": None, "taken": None, "preview": 0}
    with open(path, "rb") as f:
        data = f.read()
    res["sha"] = hashlib.sha256(data).hexdigest()

    def flag(level, reason):
        res["status"] = max(res["status"], level)
        res["reasons"].append(reason)

    if not data:
        flag(2, "Leeg bestand")
        return res
    if not data.strip(b"\0"):
        flag(2, "Bevat alleen nullen")
        return res

    kind = kind_of(path)
    img = None

    if kind == "jpeg":
        if not data.startswith(b"\xff\xd8"):
            flag(2, "Geen geldig JPEG-bestand")
        else:
            try:
                with Image.open(io.BytesIO(data)) as head:
                    res["width"], res["height"] = head.size
                    res["taken"] = exif_taken(head)
                    orientation = head.getexif().get(274, 1)
                img, messages = djpeg(data)
                if img is None:
                    img, messages = pillow_strict(data), ""  # o.a. CMYK: kan djpeg niet
                if img is None:
                    flag(2, "Kan niet worden gelezen")
                else:
                    low = messages.lower()
                    if "premature end" in low:
                        flag(2, "Bestand is afgebroken")
                    elif "corrupt jpeg data" in low:
                        if "extraneous bytes before marker" in low:
                            if "marker 0xd9" not in low:  # 0xd9: onschuldige opvulling
                                flag(1, "Overbodige gegevens in het bestand")
                        else:
                            flag(2, "Beschadigde JPEG-gegevens")
                    elif low:
                        flag(1, "Waarschuwing bij het lezen")
                    level, reasons = pixel_checks(img)
                    for r in reasons:
                        flag(level, r)
                    start = scan_start(data)
                    if start:
                        end = data.find(b"\xff\xd9", start)
                        body = data[start: end if end > 0 else len(data)]
                        if b"\0" * 4096 in body:
                            flag(2, "Ontbrekend blok in het bestand")
                    img = ImageOps.exif_transpose(_with_orientation(img, orientation))
            except Exception:
                flag(2, "Kan niet worden gelezen")

    elif kind == "raw":
        try:
            img, res["width"], res["height"], messages = decode_raw(data)
            if messages:
                flag(2, "RAW-gegevens zijn beschadigd")
            level, reasons = pixel_checks(img, aligned=False)
            # RAW levert geen libjpeg-grijs op: beeldsporen zijn hier een aanwijzing
            for r in reasons:
                flag(1, r)
            if b"\0" * 65536 in data[len(data) // 4:]:
                flag(1, "Groot leeg blok in het bestand")
        except Exception:
            flag(2, "RAW kan niet worden uitgelezen")
        preview = raw_preview(path, data)
        if preview:
            prev, messages = djpeg(preview)
            if prev is not None:
                _, preasons = pixel_checks(prev)
                intact = not messages and not preasons
                if img is None:
                    img = prev
                    if intact:
                        res["preview"] = 1
                elif res["status"] == 2 and intact:
                    res["preview"] = 1
        res["taken"] = raw_taken(path)

    else:
        try:
            ImageFile.LOAD_TRUNCATED_IMAGES = False
            with Image.open(io.BytesIO(data)) as head:
                res["width"], res["height"] = head.size
                res["taken"] = exif_taken(head)
                head.load()
                img = head.convert("RGB")
        except Exception:
            flag(2, "Beschadigd of onleesbaar")
        finally:
            ImageFile.LOAD_TRUNCATED_IMAGES = True

    if img is not None:
        if res["status"] < 2:
            res["hash"] = dhash(img)
            res["sharp"] = sharpness(img)
        img.thumbnail((THUMB, THUMB))
        os.makedirs(os.path.dirname(thumb_path), exist_ok=True)
        img.convert("RGB").save(thumb_path, "JPEG", quality=80)
    res["reasons"] = list(dict.fromkeys(res["reasons"]))
    return res


def _with_orientation(img, orientation):
    ex = img.getexif()
    ex[274] = orientation
    img.info["exif"] = ex.tobytes()
    return img


def worker(conn):
    """Lus van een werkproces: (pad, miniatuur) in, resultaat uit."""
    while True:
        job = conn.recv()
        if job is None:
            return
        try:
            conn.send(analyze(*job))
        except OSError as e:
            conn.send({"error": str(e)})
        except Exception:
            conn.send({"status": 2, "reasons": ["Kan niet worden onderzocht"], "width": 0,
                       "height": 0, "sha": None, "hash": None, "sharp": None,
                       "taken": None, "preview": 0})
