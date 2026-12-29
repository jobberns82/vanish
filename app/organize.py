"""Draaien en hernoemen. Draaien past alleen de oriëntatie aan, niet de beelddata."""
import errno
import os
import re
import shutil
import subprocess
import time
import uuid
from datetime import datetime

from PIL import Image

import analyze
import library as lib

# volgende EXIF-oriëntatie na een kwartslag rechtsom
CLOCKWISE = {1: 6, 6: 3, 3: 8, 8: 1, 2: 7, 7: 4, 4: 5, 5: 2}

with lib.lock, lib.db:
    lib.db.execute("""CREATE TABLE IF NOT EXISTS renames(
        id INTEGER PRIMARY KEY, batch TEXT, old TEXT, new TEXT, done REAL)""")
    if "what" not in [c["name"] for c in lib.db.execute("PRAGMA table_info(renames)")]:
        lib.db.execute("ALTER TABLE renames ADD COLUMN what TEXT DEFAULT 'hernoemen'")
    if "trash" not in [c["name"] for c in lib.db.execute("PRAGMA table_info(renames)")]:
        lib.db.execute("ALTER TABLE renames ADD COLUMN trash INTEGER")


# ---------------------------------------------------------------- draaien

def exiftool(*args):
    p = subprocess.run(["exiftool", *args], capture_output=True, text=True, timeout=120)
    if p.returncode:
        raise OSError(0, (p.stderr.strip().splitlines() or ["aanpassen mislukt"])[0])
    return p.stdout


def set_orientation(path, value, *extra):
    st = os.stat(path)
    exiftool("-n", "-P", "-overwrite_original", *extra, f"-Orientation={value}", path)
    try:
        os.chown(path, st.st_uid, st.st_gid)
        os.chmod(path, st.st_mode & 0o7777)
    except OSError:
        pass


def rotate(ids, turns):
    """turns: aantal kwartslagen rechtsom (1, 2 of 3)."""
    done, failed = 0, []
    for i in lib.track(ids):
        r = lib.row(i)
        if not r:
            continue
        name = r["path"]
        if r["kind"] == "other":
            failed.append(f"{name}: draaien kan alleen bij JPEG en RAW")
            continue
        if r["status"] == 2 and not r["approved"]:
            failed.append(f"{name}: kapotte bestanden worden niet aangepast")
            continue
        try:
            path = lib.full(name)
            out = exiftool("-n", "-s3", "-Orientation", path).split()
            value = int(out[0]) if out and out[0] in "12345678" else 1
            for _ in range(turns % 4):
                value = CLOCKWISE[value]
            set_orientation(path, value)
            for side in lib.sidecars(path):
                set_orientation(side, value, "-XMP-tiff:all")
            _after_rotate(i, path, turns % 4)
            done += 1
        except (OSError, ValueError, subprocess.TimeoutExpired) as e:
            failed.append(f"{name}: {lib.reason(e)}")
    return {"rotated": done, "failed": failed}


def _after_rotate(file_id, path, turns):
    r = lib.row(file_id)
    thumb = lib.thumb_path(r["path"])
    image_hash = r["hash"]
    if os.path.exists(thumb):
        with Image.open(thumb) as im:
            turned = im.transpose({1: Image.ROTATE_270, 2: Image.ROTATE_180, 3: Image.ROTATE_90}[turns])
        turned.save(thumb, "JPEG", quality=80)
        if image_hash:
            image_hash = analyze.dhash(turned)
    sha = _digest(path).hex()
    st = os.stat(path)
    with lib.lock, lib.db:
        lib.db.execute("UPDATE files SET sha=?, hash=?, size=?, mtime=?, rev=rev+1 WHERE id=?",
                       (sha, image_hash, st.st_size, st.st_mtime, file_id))


# ---------------------------------------------------------------- hernoemen

class Folders:
    """Wat er al in een map staat; elke map wordt maar een keer gelezen."""

    def __init__(self):
        self.names, self.stems, self.xmp = {}, {}, {}
        self.taken = {}  # map -> namen die in dit voorstel al vergeven zijn

    def listing(self, folder):
        if folder not in self.names:
            try:
                self.names[folder] = os.listdir(lib.full(folder))
            except OSError:
                self.names[folder] = []
        return self.names[folder]

    def existing(self, folder):
        if folder not in self.stems:
            self.stems[folder] = {os.path.splitext(n)[0].split(".")[0].lower() for n in self.listing(folder)}
        return self.stems[folder]

    def sidecars(self, folder):
        if folder not in self.xmp:
            found = self.xmp[folder] = {}
            for n in self.listing(folder):
                if n.lower().endswith(".xmp"):
                    found.setdefault(n.lower()[:-4], []).append(n)
        return self.xmp[folder]

    def with_sidecars(self, members, shared=True):
        """Alle bestanden van een opname, inclusief XMP."""
        files = [r["path"] for r in members]
        for r in sorted(members, key=lambda r: r["kind"] != "raw"):
            folder, name = os.path.split(r["path"])
            keys = [name.lower()] + ([os.path.splitext(name)[0].lower()] if shared else [])
            for key in keys:
                files += [os.path.join(folder, n) for n in self.sidecars(folder).get(key, [])]
        return list(dict.fromkeys(files))

    def free(self, targets, stem, own=()):
        """Eerste naam die in alle doelmappen vrij is (eigen bestanden tellen niet)."""
        mine = {(os.path.dirname(p), os.path.splitext(os.path.basename(p))[0].split(".")[0].lower()) for p in own}
        new, n = stem, 2
        while any((new.lower() in self.existing(t) and (t, new.lower()) not in mine)
                  or new.lower() in self.taken.setdefault(t, set()) for t in targets):
            new, n = f"{stem}_{n}", n + 1
        for t in targets:
            self.taken[t].add(new.lower())
        return new


def new_name(path, stem):
    """Nieuwe bestandsnaam met kleine extensie; XMP houdt zijn dubbele extensie."""
    name = os.path.basename(path)
    ext = os.path.splitext(name)[1].lower()
    if ext == ".xmp":
        inner = os.path.splitext(os.path.splitext(name)[0])[1].lower()
        if inner in analyze.ALL_EXT:
            ext = inner + ".xmp"
    return stem + ext


def shots():
    """Bestanden die bij dezelfde opname horen (RAW + JPEG)."""
    with lib.lock:
        rows = lib.db.execute("SELECT * FROM files ORDER BY path").fetchall()
    found = {}
    for r in rows:
        found.setdefault(lib.pair_key(r["path"]), []).append(r)
    return found.values()


def plan(ids=None):
    """Voorstel: groepen van bestanden die samen dezelfde nieuwe naam krijgen."""
    wanted = set(ids) if ids else None
    disk = Folders()
    groups, undated, stale, unchanged, order = [], [], 0, 0, []
    folder = lib.tab_folder("rename")
    for members in shots():
        if not wanted:
            members = [r for r in members if lib.in_folder(r["path"], folder)]
        if wanted and not any(r["id"] in wanted for r in members):
            continue
        usable = [r for r in members if r["status"] < 2 or r["approved"]]
        if not usable:
            continue
        if any(r["version"] != analyze.VERSION for r in usable):
            stale += len(usable)
            continue
        dated = sorted((r for r in usable if r["taken"]), key=lambda r: r["kind"] != "raw")
        if not dated:
            undated += [r["path"] for r in usable]
            continue
        # zelfde naam maar ander opnamemoment: dan horen ze niet bij elkaar
        if max(r["taken"] for r in dated) - min(r["taken"] for r in dated) > 2:
            order += [(r["taken"], [r], False) for r in dated]
        else:
            order.append((dated[0]["taken"], usable, True))

    for moment, members, together in sorted(order, key=lambda o: (o[0], o[1][0]["path"])):
        files = disk.with_sidecars(members, together)
        base = datetime.fromtimestamp(moment).strftime("%Y-%m-%d_%H-%M-%S")
        stem = os.path.splitext(os.path.basename(members[0]["path"]))[0]
        if re.fullmatch(re.escape(base) + r"(_\d+)?", stem):
            unchanged += len(members)
            continue
        new = disk.free(list(dict.fromkeys(os.path.dirname(f) for f in files)), base, files)
        groups.append([(f, os.path.join(os.path.dirname(f), new_name(f, new))) for f in files])

    return {"groups": groups, "undated": undated, "stale": stale, "unchanged": unchanged}


def _digest(path):
    h = analyze.hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.digest()


def _copy_across(src, dst):
    """Naar een andere schijf: kopiëren, controleren en dan pas het origineel weg."""
    part = dst + ".vanish-deel"
    try:
        shutil.copy2(src, part)
        if _digest(src) != _digest(part):
            raise OSError(0, "kopie is niet gelijk aan het origineel")
        with open(part, "rb") as f:
            os.fsync(f.fileno())  # echt op schijf voordat het origineel weggaat
        lib.give_owner(part, src)
        os.rename(part, dst)
    finally:
        if os.path.exists(part):
            os.remove(part)
    try:
        os.remove(src)
    except OSError:
        if os.path.exists(src):
            os.remove(dst)  # origineel blijft, dan ook geen tweede exemplaar
        raise


def _move(old, new):
    """Verplaatst één bestand en werkt de index bij. Overschrijft nooit."""
    src, dst = lib.full(old), lib.full(new)
    if os.path.exists(dst):
        raise OSError(0, "er staat al een bestand met deze naam")
    lib.make_dirs(os.path.dirname(dst))
    try:
        os.rename(src, dst)
    except OSError as e:
        if e.errno != errno.EXDEV:
            raise
        _copy_across(src, dst)
    with lib.lock, lib.db:
        lib.db.execute("DELETE FROM files WHERE path=?", (new,))
        lib.db.execute("UPDATE files SET path=? WHERE path=?", (new, old))
    before, after = lib.thumb_path(old), lib.thumb_path(new)
    if os.path.exists(before):
        os.makedirs(os.path.dirname(after), exist_ok=True)
        os.replace(before, after)


def _move_group(pairs):
    moved = []
    try:
        for old, new in pairs:
            _move(old, new)
            moved.append((old, new))
    except OSError:
        for old, new in reversed(moved):
            _move(new, old)
        raise


def prune(folder, stop):
    """Ruimt mappen op die leeg zijn achtergebleven, tot aan stop."""
    path, stop = lib.full(folder), os.path.realpath(os.path.join(lib.ROOT, stop))
    while path != stop and path not in lib.MOUNTS and lib.inside(path, stop):
        try:
            os.rmdir(path)
        except OSError:
            return
        path = os.path.dirname(path)


def move_all(what, groups, roots=()):
    """Voert een voorstel uit en onthoudt het, zodat het ongedaan kan."""
    batch, done, failed = uuid.uuid4().hex, 0, []
    for pairs in lib.track(groups):
        try:
            _move_group(pairs)
        except (OSError, ValueError) as e:
            failed.append(f"{pairs[0][0]}: {lib.reason(e)}")
            continue
        with lib.lock, lib.db:
            lib.db.executemany("INSERT INTO renames(batch,old,new,done,what) VALUES(?,?,?,?,?)",
                               [(batch, old, new, time.time(), what) for old, new in pairs])
        done += len(pairs)
        for folder in {os.path.dirname(old) for old, _ in pairs}:
            for root in roots:
                prune(folder, root)
    return done, failed


def rename(ids=None):
    done, failed = move_all("hernoemen", plan(ids)["groups"])
    return {"renamed": done, "failed": failed}


def move(ids, folder, pair=False):
    """Verplaatst de gekozen foto's naar een map; gaat er ook JPG mee, dan komt RAW in de submap RAW."""
    wanted, disk = set(ids), Folders()
    batch, done, failed = uuid.uuid4().hex, 0, []
    raw_folder = folder if os.path.basename(folder).upper() == "RAW" else os.path.join(folder, "RAW")
    chosen = [m for m in shots() if any(r["id"] in wanted for r in m)]
    if all(r["kind"] == "raw" for m in chosen for r in m if pair or r["id"] in wanted):
        raw_folder = folder  # alleen RAW: valt er niets te scheiden
    for members in lib.track(chosen):
        going = [r for r in members if pair or r["id"] in wanted]
        going.sort(key=lambda r: r["kind"] != "raw")
        raw_stays = any(r["kind"] == "raw" and r not in going for r in members)
        files = {}  # bestand -> doelmap
        for r in going:
            to = raw_folder if r["kind"] == "raw" else folder
            # een XMP met dezelfde naam blijft bij de RAW als die niet meegaat
            for f in disk.with_sidecars([r], r["kind"] == "raw" or not raw_stays):
                files.setdefault(f, to)
        if all(os.path.dirname(f) == to for f, to in files.items()):
            continue
        stem = os.path.splitext(os.path.basename(going[0]["path"]))[0]

        def target(f, new):
            return os.path.join(files[f], os.path.basename(f) if new == stem else new_name(f, new))

        new, n = stem, 2
        while any(target(f, new) != f and os.path.exists(lib.full(target(f, new))) for f in files):
            new, n = f"{stem}_{n}", n + 1
        pairs = [(f, target(f, new)) for f in files if target(f, new) != f]
        try:
            _move_group(pairs)
        except (OSError, ValueError) as e:
            failed.append(f"{going[0]['path']}: {lib.reason(e)}")
            continue
        with lib.lock, lib.db:
            lib.db.executemany("INSERT INTO renames(batch,old,new,done,what) VALUES(?,?,?,?,?)",
                               [(batch, old, to, time.time(), "verplaatsen") for old, to in pairs])
        done += len(pairs)
    return {"moved": done, "failed": failed}


def last_batch(what):
    with lib.lock:
        return lib.db.execute("""SELECT batch, COUNT(*) AS count FROM renames
            WHERE batch=(SELECT batch FROM renames WHERE what=? ORDER BY id DESC LIMIT 1)""", (what,)).fetchone()


def undo(what):
    batch = last_batch(what)["batch"]
    with lib.lock:
        rows = lib.db.execute("SELECT * FROM renames WHERE batch=? ORDER BY id DESC", (batch,)).fetchall()
    done, failed = 0, []
    for r in lib.track(rows):
        try:
            if r["trash"]:
                with lib.lock:
                    t = lib.db.execute("SELECT origin FROM trash WHERE id=?", (r["trash"],)).fetchone()
                if not t or t["origin"] != r["old"]:  # intussen gewist of teruggezet
                    with lib.lock, lib.db:
                        lib.db.execute("DELETE FROM renames WHERE id=?", (r["id"],))
                    raise OSError(0, "staat niet meer in de prullenbak")
                lib.restore_one(r["trash"])
            else:
                _move(r["new"], r["old"])
                left = os.path.dirname(r["new"]) or "."
                if what != "verplaatsen":
                    prune(left, ".")
                elif os.path.basename(left) == "RAW":  # een zelf gekozen map blijft altijd staan
                    prune(left, os.path.dirname(left) or ".")
            done += 1
            with lib.lock, lib.db:
                lib.db.execute("DELETE FROM renames WHERE id=?", (r["id"],))
        except (OSError, ValueError) as e:
            failed.append(f"{r['old']}: {lib.reason(e)}")
    return {"restored": done, "failed": failed}
