"""Maakt testfoto's met bekende schade: python make_samples.py <map>"""
import io, os, shutil, sys
import numpy as np
from PIL import Image, ImageDraw, ImageFilter

out = sys.argv[1]
os.makedirs(out, exist_ok=True)

def photo(seed, w=2400, h=1600):
    r = np.random.default_rng(seed)
    base = Image.fromarray(r.integers(30, 225, (6, 8, 3), np.uint8)).resize((w, h), Image.BICUBIC)
    d = ImageDraw.Draw(base)
    for _ in range(60):
        x, y, s = r.integers(0, w), r.integers(0, h), r.integers(30, 250)
        d.ellipse([x, y, x + s, y + s], fill=tuple(int(v) for v in r.integers(0, 255, 3)))
    a = np.asarray(base, np.int16) + r.integers(-6, 7, (h, w, 3))
    return Image.fromarray(a.clip(0, 255).astype(np.uint8))

def jpg(img, q=92):
    b = io.BytesIO(); img.save(b, "JPEG", quality=q); return b.getvalue()

def write(name, data):
    with open(os.path.join(out, name), "wb") as f:
        f.write(data)

for n in range(3):
    write(f"goed_{n}.jpg", jpg(photo(n)))
d = jpg(photo(10))
write("afgebroken.jpg", d[: len(d) * 55 // 100])
write("afgebroken_met_einde.jpg", d[: len(d) * 55 // 100] + b"\xff\xd9")
d = bytearray(jpg(photo(11)))
m = len(d) // 2
d[m:m + 20000] = bytes(20000)
write("leeg_blok.jpg", bytes(d))
g = photo(12); g.paste((128, 128, 128), (0, 1100, 2400, 1600))
write("grijs_opgeslagen.jpg", jpg(g))
write("nullen.jpg", bytes(200000))
write("leeg.jpg", b"")
write("rommel.nef", os.urandom(300000))
shutil.copy(os.path.join(out, "goed_0.jpg"), os.path.join(out, "goed_0 kopie.jpg"))
write("klein.jpg", jpg(photo(1).resize((600, 400))))
write("onscherp.jpg", jpg(photo(20).filter(ImageFilter.GaussianBlur(9))))
s = photo(30)
s.paste((40, 90, 160), (0, 0, 2400, 700))
write("blauwe_lucht.jpg", jpg(s))
