"""Draaien en hernoemen. Draaien past alleen de oriëntatie aan, niet de beelddata."""
import json
import os
import re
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
            failed.append(f"{name}: {getattr(e, 'strerror', None) or e}")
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
    with open(path, "rb") as f:
        sha = analyze.hashlib.sha256(f.read()).hexdigest()
    st = os.stat(path)
    with lib.lock, lib.db:
        lib.db.execute("UPDATE files SET sha=?, hash=?, size=?, mtime=?, rev=rev+1 WHERE id=?",
                       (sha, image_hash, st.st_size, st.st_mtime, file_id))


# ---------------------------------------------------------------- hernoemen

def plan(ids=None, by_month=False):
    """Voorstel: groepen van bestanden die samen dezelfde nieuwe naam krijgen."""
    with lib.lock:
        rows = lib.db.execute("SELECT * FROM files ORDER BY path").fetchall()
    wanted = set(ids) if ids else None
    stems = {}
    for r in rows:
        stems.setdefault(os.path.splitext(r["path"])[0].lower(), []).append(r)

    scan_folder = lib.get_setting("folder", "")
    taken_names = {}  # map -> namen in kleine letters die al bezet zijn
    listings = {}

    def listing(folder):
        if folder not in listings:
            try:
                listings[folder] = os.listdir(lib.full(folder))
            except OSError:
                listings[folder] = []
        return listings[folder]

    stems_on_disk, sidecar_files = {}, {}  # per map eenmalig opgebouwd

    def existing_stems(folder):
        if folder not in stems_on_disk:
            stems_on_disk[folder] = {os.path.splitext(n)[0].split(".")[0].lower() for n in listing(folder)}
        return stems_on_disk[folder]

    def sidecars_of(folder):
        if folder not in sidecar_files:
            found = sidecar_files[folder] = {}
            for n in listing(folder):
                if n.lower().endswith(".xmp"):
                    found.setdefault(n.lower()[:-4], []).append(n)
        return sidecar_files[folder]

    groups, undated, stale, unchanged = [], [], 0, 0
    order = []
    for members in stems.values():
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
        folder, first = os.path.split(members[0]["path"])
        stem = os.path.splitext(first)[0]
        files = [os.path.basename(r["path"]) for r in members]
        keys = [f.lower() for f in files] + ([stem.lower()] if together else [])
        for key in dict.fromkeys(keys):
            files += sidecars_of(folder).get(key, [])

        when = datetime.fromtimestamp(moment)
        base = when.strftime("%Y-%m-%d_%H-%M-%S")
        target = folder
        if by_month:
            inside = not scan_folder or (folder + os.sep).startswith(scan_folder + os.sep)
            root = scan_folder if inside else folder
            month = os.path.join(when.strftime("%Y"), when.strftime("%m"))
            if not (folder == month or folder.endswith(os.sep + month)):
                target = os.path.join(root, month)

        if target == folder and re.fullmatch(re.escape(base) + r"(_\d+)?", stem):
            unchanged += len(members)
            continue

        used = taken_names.setdefault(target, set())
        existing = existing_stems(target)
        new, n = base, 2
        while new.lower() in existing or new.lower() in used:
            new, n = f"{base}_{n}", n + 1
        used.add(new.lower())

        pairs = []
        for name in files:
            ext = os.path.splitext(name)[1].lower()
            if ext == ".xmp":
                inner = os.path.splitext(os.path.splitext(name)[0])[1].lower()
                if inner in analyze.ALL_EXT:
                    ext = inner + ".xmp"
            pairs.append((os.path.join(folder, name), os.path.join(target, new + ext)))
        groups.append(pairs)

    return {"groups": groups, "undated": undated, "stale": stale, "unchanged": unchanged}


def _move(old, new):
    """Verplaatst één bestand en werkt de index bij. Overschrijft nooit."""
    src, dst = lib.full(old), lib.full(new)
    if os.path.exists(dst):
        raise OSError(0, "er staat al een bestand met deze naam")
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    os.rename(src, dst)
    lib.give_owner(os.path.dirname(dst), dst)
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


def rename(ids=None, by_month=False):
    batch, done, failed = uuid.uuid4().hex, 0, []
    for pairs in lib.track(plan(ids, by_month)["groups"]):
        try:
            _move_group(pairs)
        except (OSError, ValueError) as e:
            failed.append(f"{pairs[0][0]}: {getattr(e, 'strerror', None) or e}")
            continue
        with lib.lock, lib.db:
            lib.db.executemany("INSERT INTO renames(batch,old,new,done) VALUES(?,?,?,?)",
                               [(batch, old, new, time.time()) for old, new in pairs])
        done += len(pairs)
    return {"renamed": done, "failed": failed}


def last_batch():
    with lib.lock:
        return lib.db.execute("""SELECT batch, COUNT(*) AS count FROM renames
            WHERE batch=(SELECT batch FROM renames ORDER BY id DESC LIMIT 1)""").fetchone()


def undo():
    batch = last_batch()["batch"]
    with lib.lock:
        rows = lib.db.execute("SELECT * FROM renames WHERE batch=? ORDER BY id DESC", (batch,)).fetchall()
    done, failed = 0, []
    for r in lib.track(rows):
        try:
            _move(r["new"], r["old"])
            done += 1
            with lib.lock, lib.db:
                lib.db.execute("DELETE FROM renames WHERE id=?", (r["id"],))
            try:
                os.removedirs(os.path.dirname(lib.full(r["new"])))  # alleen lege mappen
            except OSError:
                pass
        except (OSError, ValueError) as e:
            failed.append(f"{r['new']}: {getattr(e, 'strerror', None) or e}")
    return {"restored": done, "failed": failed}
