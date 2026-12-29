"""Index van de collectie, scannen, groepen en prullenbak."""
import errno
import hashlib
import json
import multiprocessing as mp
import os
import queue
import shutil
import sqlite3
import threading
import time
import uuid

import numpy as np

import analyze

ROOT = os.path.realpath(os.environ.get("PHOTOS_DIR") or "/")
DATA = os.path.realpath(os.environ.get("DATA_DIR", "/data"))
THUMBS = os.path.join(DATA, "thumbs")
TRASH = ".vanish-trash"
TIMEOUT = 180

os.makedirs(THUMBS, exist_ok=True)
db = sqlite3.connect(os.path.join(DATA, "vanish.db"), check_same_thread=False)
db.row_factory = sqlite3.Row
lock = threading.RLock()

with lock, db:
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("""CREATE TABLE IF NOT EXISTS files(
        id INTEGER PRIMARY KEY, path TEXT UNIQUE, size INTEGER, mtime REAL, version INTEGER,
        kind TEXT, status INTEGER, reasons TEXT, width INTEGER, height INTEGER,
        sha TEXT, hash TEXT, sharp REAL, taken REAL, preview INTEGER, approved INTEGER DEFAULT 0)""")
    db.execute("""CREATE TABLE IF NOT EXISTS trash(
        id INTEGER PRIMARY KEY, origin TEXT, stored TEXT, size INTEGER, deleted REAL, meta TEXT)""")
    # copy: NULL = niet gecontroleerd, '' = geen ander exemplaar, '-' = geen foto, anders het pad
    if "copy" not in [c["name"] for c in db.execute("PRAGMA table_info(trash)")]:
        db.execute("ALTER TABLE trash ADD COLUMN copy TEXT")
    if "rev" not in [c["name"] for c in db.execute("PRAGMA table_info(files)")]:
        db.execute("ALTER TABLE files ADD COLUMN rev INTEGER DEFAULT 0")
    # camera en graphic: NULL = nog niet gelezen; nophoto: eigen keuze van de gebruiker
    have = [c["name"] for c in db.execute("PRAGMA table_info(files)")]
    for column, kind in (("camera", "TEXT"), ("graphic", "TEXT"), ("nophoto", "INTEGER"), ("subsec", "TEXT")):
        if column not in have:
            db.execute(f"ALTER TABLE files ADD COLUMN {column} {kind}")
    db.execute("CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT)")


def get_setting(key, default=None):
    with lock:
        row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(key, value):
    with lock, db:
        db.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (key, value))


def inside(path, folder):
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def mounted():
    """De mappen die aan de container zijn toegevoegd."""
    found = []
    with open("/proc/self/mountinfo") as f:
        for line in f:
            # spaties en dergelijke staan er als \040 in
            raw = line.split()[4].encode().decode("unicode_escape")
            found.append(raw.encode("latin-1").decode("utf-8", "surrogateescape"))
    top = []
    for p in sorted(found):
        system = p == "/" or any(inside(p, s) for s in ("/proc", "/sys", "/dev", "/run", "/etc", "/app", DATA))
        if not system and os.path.isdir(p) and not any(inside(p, t) for t in top):
            top.append(p)
    return top


# zonder PHOTOS_DIR telt elke toegevoegde map mee
MOUNTS = [ROOT] if ROOT != os.sep else mounted()


def full(rel):
    """Absoluut pad binnen een toegevoegde map; weigert alles daarbuiten."""
    p = os.path.realpath(os.path.join(ROOT, rel))
    if not any(inside(p, m) for m in MOUNTS):
        raise ValueError("Deze map is niet aan Vanish toegevoegd")
    return p


def available(relpath):
    return any(inside(os.path.join(ROOT, relpath), m) for m in MOUNTS)


def rel(path):
    return os.path.relpath(path, ROOT)


def thumb_path(relpath):
    h = hashlib.sha1(relpath.encode("utf-8", "surrogateescape")).hexdigest()
    return os.path.join(THUMBS, h[:2], h + ".jpg")


def reason(e):
    """De melding van een fout, zonder technische voorloop."""
    return getattr(e, "strerror", None) or str(e)


def same_file(a, b):
    """Is dit op de schijf een en hetzelfde bestand of dezelfde map, ook via twee koppelingen?"""
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def printable(s):
    try:
        s.encode("utf-8")
        return True
    except UnicodeEncodeError:
        return False


# ---------------------------------------------------------------- scannen

state = {"running": False, "total": 0, "done": 0, "current": "", "skipped": 0,
         "error": "", "finished": float(get_setting("finished", 0))}
cancel = threading.Event()


class Worker:
    def __init__(self):
        self.ctx = mp.get_context("spawn")
        self.proc = None

    def start(self):
        self.conn, child = self.ctx.Pipe()
        self.proc = self.ctx.Process(target=analyze.worker, args=(child,), daemon=True)
        self.proc.start()
        child.close()

    def run(self, job):
        if self.proc is None or not self.proc.is_alive():
            self.start()
        try:
            self.conn.send(job)
            if self.conn.poll(TIMEOUT):
                return self.conn.recv()
        except (EOFError, OSError):
            pass
        self.stop()
        return {"status": 2, "reasons": ["Lezer liep vast op dit bestand"], "width": 0,
                "height": 0, "sha": None, "hash": None, "sharp": None,
                "taken": None, "preview": 0}

    def stop(self):
        if self.proc is not None:
            self.proc.kill()
            self.proc.join(5)
            self.proc = None


def run_workers(jobs, handle):
    """Verdeelt de wachtrij over een paar leesprocessen; handle(worker, klus) verwerkt er een."""
    problems = []

    def consume():
        w = Worker()
        try:
            while not cancel.is_set() and not problems:
                try:
                    item = jobs.get_nowait()
                except queue.Empty:
                    return
                handle(w, item)
        except Exception as e:  # bijvoorbeeld een volle schijf: niet stil doorgaan
            problems.append(e)
        finally:
            w.stop()

    count = int(os.environ.get("WORKERS", 0)) or max(1, min(6, (os.cpu_count() or 2) - 1))
    threads = [threading.Thread(target=consume) for _ in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    if problems:
        raise problems[0]


def adopt():
    """Past de index aan op de toegevoegde mappen."""
    if ROOT != os.sep:
        return
    with lock, db:
        # tot 1.5.0 stonden paden ten opzichte van /photos
        if not db.execute("SELECT 1 FROM settings WHERE key='paths'").fetchone():
            def move(old, new):
                if os.path.exists(thumb_path(old)):
                    os.makedirs(os.path.dirname(thumb_path(new)), exist_ok=True)
                    os.replace(thumb_path(old), thumb_path(new))

            def under(p):
                return os.path.normpath(os.path.join("photos", p)) if p else p

            for table, columns in (("files", ("path",)), ("trash", ("origin", "stored")), ("renames", ("old", "new"))):
                if not db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone():
                    continue
                for r in db.execute(f"SELECT id,{','.join(columns)} FROM {table}").fetchall():
                    for c in columns:
                        if r[c]:
                            db.execute(f"UPDATE {table} SET {c}=? WHERE id=?", (under(r[c]), r["id"]))
                            if c in ("path", "stored"):
                                move(r[c], under(r[c]))
            for r in db.execute("SELECT key,value FROM settings WHERE key IN ('folder','cmp_a','cmp_b')").fetchall():
                db.execute("UPDATE settings SET value=? WHERE key=?", (under(r["value"]) or "photos", r["key"]))
            db.execute("INSERT INTO settings VALUES('paths','2')")
        # niet meer toegevoegd: uit de index (bestanden en prullenbak blijven staan)
        for r in db.execute("SELECT id,path FROM files").fetchall():
            if not available(r["path"]):
                db.execute("DELETE FROM files WHERE id=?", (r["id"],))
                if os.path.exists(thumb_path(r["path"])):
                    os.remove(thumb_path(r["path"]))

def is_data(path):
    """De eigen gegevensmap, ook als die binnen de gedeelde schijf staat."""
    try:
        return os.path.samefile(path, DATA)
    except OSError:
        return False


def trash_dirs():
    """Zelf gekozen prullenbakmappen, ook eerder gebruikte (volledige paden)."""
    found = []
    for d in json.loads(get_setting("trash_dirs", "[]")):
        if available(d):
            found.append(os.path.realpath(os.path.join(ROOT, d)))
    return found


def in_trash(path):
    return TRASH in path.split(os.sep) or any(inside(path, d) for d in trash_dirs())


def walk(folder):
    skip = trash_dirs()
    for base, dirs, names in os.walk(folder):
        if is_data(base) or any(inside(base, d) for d in skip):
            dirs[:] = []
            continue
        dirs[:] = sorted(d for d in dirs if not d.startswith((".", "@", "$")))
        for name in sorted(names):
            if name.startswith("._"):
                continue
            if os.path.splitext(name)[1].lower() in analyze.ALL_EXT:
                p = os.path.join(base, name)
                if not os.path.islink(p):
                    yield p


def start_scan(*folders, done=None):
    with lock:
        if state["running"]:
            return False
        state.update(running=True, total=0, done=0, current="", skipped=0, error="")
    cancel.clear()
    threading.Thread(target=_scan, args=([full(f) for f in folders], done), daemon=True).start()
    return True


def _scan(folders, done=None):
    try:
        with lock:
            known = {r["path"]: (r["size"], r["mtime"], r["version"])
                     for r in db.execute("SELECT path,size,mtime,version FROM files")}
        jobs, seen = queue.Queue(), set()
        for p in (p for folder in folders for p in walk(folder)):
            if cancel.is_set():
                return
            r = rel(p)
            if not printable(r):
                state["skipped"] += 1
                continue
            try:
                st = os.stat(p)
            except OSError:
                continue
            seen.add(r)
            state["total"] += 1
            if known.get(r) == (st.st_size, st.st_mtime, analyze.VERSION):
                state["done"] += 1
            else:
                jobs.put((r, p, st))

        def examine(w, item):
            r, p, st = item
            state["current"] = r
            res = w.run((p, thumb_path(r)))
            if "error" in res:
                state["skipped"] += 1
            else:
                _store(r, p, st, res)
            state["done"] += 1

        run_workers(jobs, examine)

        if not cancel.is_set():
            with lock, db:
                prefix = tuple("" if f == ROOT else rel(f) + os.sep for f in folders)
                for r in known:
                    if r.startswith(prefix) and r not in seen and not os.path.exists(os.path.join(ROOT, r)):
                        db.execute("DELETE FROM files WHERE path=?", (r,))
            state["finished"] = time.time()
            set_setting("finished", str(state["finished"]))
            if done:
                done()
    except Exception as e:
        state["error"] = str(e)
    finally:
        state.update(running=False, current="")


def _store(r, p, st, res):
    with lock, db:
        if not os.path.exists(p):
            return  # intussen verplaatst
        db.execute("""INSERT INTO files(path,size,mtime,version,kind,status,reasons,width,height,
                      sha,hash,sharp,taken,preview,approved) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,0)
                      ON CONFLICT(path) DO UPDATE SET size=excluded.size, mtime=excluded.mtime,
                      version=excluded.version, status=excluded.status, reasons=excluded.reasons,
                      width=excluded.width, height=excluded.height, sha=excluded.sha,
                      hash=excluded.hash, sharp=excluded.sharp, taken=excluded.taken,
                      preview=excluded.preview, camera=NULL, graphic=NULL, subsec=NULL,
                      approved=CASE WHEN files.sha=excluded.sha THEN files.approved ELSE 0 END""",
                   (r, st.st_size, st.st_mtime, analyze.VERSION, analyze.kind_of(p), res["status"],
                    json.dumps(res["reasons"]), res["width"], res["height"], res["sha"],
                    res["hash"], res["sharp"], res["taken"], res["preview"]))


# ---------------------------------------------------------------- overzicht

def home_folder(path):
    """Map van de opname: een submap RAW hoort bij de map erboven."""
    folder = os.path.dirname(path)
    return os.path.dirname(folder) if os.path.basename(folder) == "RAW" else folder


def pair_key(path):
    return os.path.join(home_folder(path), os.path.splitext(os.path.basename(path))[0]).lower()


def not_photo(r):
    """Reden waarom dit geen foto is, of een lege tekst."""
    if r["nophoto"] is not None:
        return "Zelf aangewezen" if r["nophoto"] else ""
    return r["graphic"] or ""


def tab_folder(tab):
    """De map die bij dit tabblad gescand is, of None."""
    return get_setting("tab:" + tab)


def in_folder(path, folder):
    return folder is not None and (folder == "" or path.startswith(folder + os.sep))


def items():
    with lock:
        rows = db.execute("SELECT * FROM files ORDER BY path").fetchall()
    stems = {}
    for r in rows:
        stems.setdefault(pair_key(r["path"]), []).append(r)
    thumbs = set()
    for _, _, names in os.walk(THUMBS):
        thumbs.update(names)
    out = []
    for r in rows:
        status = 0 if r["approved"] else r["status"]
        out.append({"id": r["id"], "path": r["path"], "size": r["size"], "kind": r["kind"],
                    "status": status, "reasons": json.loads(r["reasons"]), "w": r["width"],
                    "h": r["height"], "sharp": r["sharp"], "taken": r["taken"] or r["mtime"], "dated": bool(r["taken"]),
                    "preview": r["preview"], "graphic": not_photo(r), "thumb": os.path.basename(thumb_path(r["path"])) in thumbs, "approved": r["approved"], "v": f'{int(r["mtime"])}-{r["rev"]}',
                    "pair": [x["id"] for x in stems[pair_key(r["path"])]
                             if x["id"] != r["id"] and x["kind"] != r["kind"]]})
    return out


def best_first(r):
    """Volgorde binnen een groep: de eerste is het voorstel om te houden."""
    copy_name = any(t in os.path.basename(r["path"]).lower() for t in ("copy", "kopie", "(1)", "(2)"))
    return (0 if r["approved"] else r["status"], -(r["width"] * r["height"]), -(r["sharp"] or 0), -r["size"],
            copy_name, len(r["path"]), r["path"])


_cache = {}


_grouping = threading.Lock()


def groups(tab):
    """Groepen binnen de map van dit tabblad."""
    folder = tab_folder(tab)
    if folder is None:
        return []
    with _grouping:  # niet het databaseslot: miniaturen moeten door blijven laden
        stamp = db.total_changes
        old = _cache.get(folder)  # een keer rekenen voor Duplicaten en Gelijkend samen
        if not old or (old[0] != stamp and not state["running"]):
            _cache[folder] = old = (stamp, _groups(folder))
        return old[1][tab]


def known_groups(tab):
    """Wat al eens is uitgerekend, zonder opnieuw te rekenen; anders None."""
    folder = tab_folder(tab)
    if folder is None:
        return []
    old = _cache.get(folder)
    return old[1][tab] if old else None


def _groups(folder):
    with lock:
        rows = db.execute("SELECT * FROM files WHERE status<2 OR approved=1").fetchall()
    rows = [r for r in rows if in_folder(r["path"], folder)]
    by_sha = {}
    for r in rows:
        if r["sha"]:
            by_sha.setdefault(r["sha"], []).append(r)
    exact = [[r["id"] for r in sorted(g, key=best_first)] for g in by_sha.values() if len(g) > 1]

    # Gelijkend: alleen binnen hetzelfde type, exacte kopieën tellen één keer
    similar = []
    for kind in ("jpeg", "raw", "other"):
        uniq = [sorted(g, key=best_first)[0] for g in by_sha.values()]
        uniq = [r for r in uniq if r["kind"] == kind and r["hash"]
                and 4 < bin(int(r["hash"], 16)).count("1") < 124]  # egale beelden zeggen niets
        if len(uniq) < 2:
            continue
        bits = np.array([np.frombuffer(bytes.fromhex(r["hash"]), np.uint64) for r in uniq])
        # Bij hooguit 12 verschillende bits van de 128 is minstens een van 13 stukken gelijk
        single = np.unpackbits(bits.view(np.uint8), axis=1)
        parts = [np.packbits(c, axis=1) for c in np.array_split(single, 13, axis=1)]
        keys = [[p[i].tobytes() for p in parts] for i in range(len(uniq))]
        buckets = [{} for _ in parts]
        for i, own in enumerate(keys):
            for bucket, key in zip(buckets, own):
                bucket.setdefault(key, []).append(i)
        used = np.zeros(len(uniq), bool)
        order = sorted(range(len(uniq)), key=lambda i: best_first(uniq[i]))
        for i in order:
            if used[i]:
                continue
            cand = np.unique(np.concatenate([b[k] for b, k in zip(buckets, keys[i])]))
            cand = cand[~used[cand]]
            dist = np.bitwise_count(bits[cand] ^ bits[i]).sum(axis=1, dtype=np.uint16)
            near = cand[dist <= 12]
            used[near] = True
            if len(near) > 1:
                g = sorted((uniq[j] for j in near), key=best_first)
                similar.append([r["id"] for r in g])
    return {"exact": exact, "similar": similar}


# ---------------------------------------------------------------- acties

job = {"id": 0, "running": False, "label": "", "done": 0, "total": 0, "result": None}


def start_job(label, fn, *args):
    """Voert een actie op de achtergrond uit; er loopt er hooguit een tegelijk."""
    with lock:
        if job["running"]:
            return None
        job.update(id=job["id"] + 1, running=True, label=label, done=0, total=0, result=None)
        current = job["id"]

    def run():
        try:
            job["result"] = fn(*args)
        except Exception as e:
            job["result"] = {"failed": [str(e)]}
        finally:
            job["running"] = False

    threading.Thread(target=run).start()
    return current


def track(things):
    """Telt mee hoe ver de lopende actie is."""
    things = list(things)
    job.update(done=0, total=len(things))
    for thing in things:
        yield thing
        job["done"] += 1

def row(file_id):
    with lock:
        return db.execute("SELECT * FROM files WHERE id=?", (file_id,)).fetchone()


def approve(ids, value):
    with lock, db:
        db.executemany("UPDATE files SET approved=? WHERE id=?", [(int(value), i) for i in ids])


def make_dirs(path):
    """Maakt ontbrekende mappen met dezelfde eigenaar als de map erboven."""
    if os.path.isdir(path):
        return
    make_dirs(os.path.dirname(path))
    try:
        os.mkdir(path)
    except FileExistsError:
        return
    give_owner(path, os.path.dirname(path))


def mount_root(path):
    """Hoogste map op dezelfde schijf, zodat verplaatsen direct gaat."""
    d = os.path.dirname(path)
    dev = os.stat(d).st_dev
    while d not in MOUNTS and d != os.sep and os.stat(os.path.dirname(d)).st_dev == dev:
        d = os.path.dirname(d)
    return d


def give_owner(path, like):
    try:
        st = os.stat(like)
        os.chown(path, st.st_uid, st.st_gid)
    except OSError:
        pass


def sidecars(path, listings=None):
    stem = os.path.splitext(path)[0]
    folder = os.path.dirname(path)
    name = os.path.basename(path).lower()
    base = os.path.basename(stem).lower()
    # een map met duizenden foto's niet voor elk bestand opnieuw inlezen
    listings = {} if listings is None else listings
    if folder not in listings:
        listings[folder] = os.listdir(folder)
    names = listings[folder]
    partners = [n for n in names
                if os.path.splitext(n)[0].lower() == base and n.lower() != name
                and os.path.splitext(n)[1].lower() in analyze.ALL_EXT]
    found = []
    for n in names:
        low = n.lower()
        if low == name + ".xmp" or (low == base + ".xmp" and not partners):
            found.append(os.path.join(folder, n))
    return found


def _keep_thumb(origin, stored):
    """Miniatuur mee bewaren: op de oude plek kan een ander bestand komen."""
    before, after = thumb_path(origin), thumb_path(stored)
    if os.path.exists(before):
        os.makedirs(os.path.dirname(after), exist_ok=True)
        shutil.copyfile(before, after)


def _shift(src, dst):
    """Verplaatsen, ook naar een andere schijf (dan kopieren, controleren en pas dan weg)."""
    try:
        os.rename(src, dst)
    except OSError as e:
        if e.errno != errno.EXDEV:
            raise
        import organize  # pas hier: organize gebruikt deze module zelf
        organize._copy_across(src, dst)


def _own_spot(origin, folder):
    """Vrije plek in de gekozen prullenbakmap, met dezelfde mappen als waar het stond."""
    try:
        base = full(folder)
    except ValueError:
        raise OSError(0, "de prullenbakmap is niet bereikbaar")
    target = os.path.join(base, origin)
    make_dirs(os.path.dirname(target))
    stem, ext = os.path.splitext(target)
    n = 2
    while os.path.exists(target) or _listed(rel(target)):
        target, n = f"{stem}_{n}{ext}", n + 1
    return target


def _listed(stored):
    """Hoort deze plek al bij een regel in de prullenbak (ook als het bestand weg is)?"""
    with lock:
        return db.execute("SELECT 1 FROM trash WHERE stored=?", (stored,)).fetchone() is not None


def _add_to_trash(origin, stored, size, meta):
    """Een nummer wordt nooit hergebruikt: een oude verwijzing kan dan niet op iets anders slaan."""
    with lock, db:
        highest = db.execute("SELECT COALESCE(MAX(id), 0) FROM trash").fetchone()[0]
        number = max(highest, int(get_setting("trash_seq", 0))) + 1
        db.execute("INSERT INTO trash(id,origin,stored,size,deleted,meta) VALUES(?,?,?,?,?,?)",
                   (number, origin, stored, size, time.time(), meta))
        db.execute("INSERT OR REPLACE INTO settings VALUES('trash_seq',?)", (str(number),))
    return number


def _forget(number):
    """Haalt een regel uit de prullenbak, ook uit wat 'ongedaan maken' onthoudt."""
    db.execute("DELETE FROM trash WHERE id=?", (number,))
    db.execute("DELETE FROM renames WHERE trash=?", (number,))


def _hidden_spot(path, base):
    folder = os.path.join(base, TRASH, uuid.uuid4().hex)
    os.makedirs(folder)
    give_owner(os.path.join(base, TRASH), base)
    give_owner(folder, base)
    return os.path.join(folder, os.path.basename(path))


def _move_to_trash(path, meta):
    size = os.path.getsize(path)
    chosen = get_setting("trash_dir")
    if chosen:
        target = _own_spot(rel(path), chosen)
        _shift(path, target)
    else:
        target = _hidden_spot(path, mount_root(path))
        try:
            os.rename(path, target)
        except OSError as e:
            if e.errno != errno.EXDEV:
                raise
            # aparte koppeling op dezelfde schijf: prullenbak naast het bestand
            _rmdir(os.path.dirname(target))
            target = _hidden_spot(path, os.path.dirname(path))
            os.rename(path, target)
    try:
        _keep_thumb(rel(path), rel(target))
        return _add_to_trash(rel(path), rel(target), size, meta)
    except (OSError, sqlite3.Error) as e:  # niet te registreren (volle schijf): terugzetten
        _shift(target, path)
        raise OSError(0, f"niet verplaatst: {reason(e)}")


def _tidy(path):
    """Ruimt de lege mappen op die een bestand in de prullenbak achterliet."""
    stop, folder = set(trash_dirs()) | set(MOUNTS), os.path.dirname(path)
    while folder not in stop and os.path.basename(folder) != TRASH and folder != os.path.dirname(folder):
        try:
            os.rmdir(folder)
        except OSError:
            return
        folder = os.path.dirname(folder)


def set_trash_dir(folder):
    """Kiest de prullenbakmap; wat er al in de prullenbak staat verhuist mee."""
    target = full(folder)
    if target in MOUNTS or inside(target, os.path.realpath(DATA)):
        raise ValueError("Kies of maak een eigen map voor de prullenbak")
    known = json.loads(get_setting("trash_dirs", "[]"))
    if folder not in known and os.path.isdir(target) and any(not n.startswith(".") for n in os.listdir(target)):
        raise ValueError("Deze map is niet leeg. Kies een lege map of typ een nieuwe naam")
    make_dirs(target)
    if folder not in known:
        set_setting("trash_dirs", json.dumps(known + [folder]))
    set_setting("trash_dir", folder)


def move_trash():
    """Verhuist de inhoud van de prullenbak naar de gekozen map."""
    chosen = get_setting("trash_dir")
    with lock:
        rows = db.execute("SELECT * FROM trash ORDER BY id").fetchall()
    done, failed, old_roots = 0, [], set()
    for t in track(rows):
        if in_folder(t["stored"], chosen):
            continue
        try:
            src = full(t["stored"])
            if not os.path.exists(src):
                continue
            dst = _own_spot(t["origin"], chosen)
            _shift(src, dst)
            before, after = thumb_path(t["stored"]), thumb_path(rel(dst))
            if os.path.exists(before):
                os.makedirs(os.path.dirname(after), exist_ok=True)
                os.replace(before, after)
            with lock, db:
                db.execute("UPDATE trash SET stored=? WHERE id=?", (rel(dst), t["id"]))
            _tidy(src)
            if TRASH in src.split(os.sep):
                old_roots.add(src[:src.index(os.sep + TRASH + os.sep)] + os.sep + TRASH)
            done += 1
        except (OSError, ValueError) as e:
            failed.append(f'{t["origin"]}: {reason(e)}')
    for root in old_roots:
        _rmdir(root)
    return {"moved": done, "failed": failed}


def trash(ids, with_pair):
    wanted = set(ids)
    if with_pair:
        for it in items():
            if it["id"] in wanted:
                wanted.update(it["pair"])
    moved, failed, listings = 0, [], {}
    for file_id in track(wanted):
        r = row(file_id)
        if not r:
            continue
        try:
            path = full(r["path"])
            if os.path.exists(path):
                extra = [s for s in sidecars(path, listings) if os.path.exists(s)]
                _move_to_trash(path, json.dumps(dict(r)))
                moved += 1
                for s in extra:
                    _move_to_trash(s, "")
            with lock, db:
                db.execute("DELETE FROM files WHERE id=?", (file_id,))
        except (OSError, ValueError) as e:
            failed.append(f'{r["path"]}: {reason(e)}')
    return {"moved": moved, "failed": failed}


def trash_list():
    """De prullenbak met dezelfde gegevens als de andere overzichten, zodat de filters ook werken."""
    with lock:
        rows = db.execute("SELECT * FROM trash ORDER BY deleted DESC, id DESC").fetchall()
    out = []
    for r in rows:
        if not available(r["origin"]):
            continue
        m = json.loads(r["meta"]) if r["meta"] else {}
        out.append({"id": r["id"], "path": r["origin"], "size": r["size"], "deleted": r["deleted"], "copy": r["copy"],
                    "kind": m.get("kind", "other"), "status": 0 if m.get("approved") else m.get("status", 0),
                    "reasons": json.loads(m.get("reasons") or "[]"), "w": m.get("width", 0), "h": m.get("height", 0),
                    "sharp": m.get("sharp"), "taken": m.get("taken") or m.get("mtime") or r["deleted"],
                    "dated": bool(m.get("taken")), "graphic": not_photo({"nophoto": m.get("nophoto"), "graphic": m.get("graphic")}) if m else "",
                    "thumb": bool(m) and os.path.exists(thumb_path(r["stored"])), "pair": [], "preview": 0, "v": 0})
    return out


def rescan_trash():
    """Onderzoekt alles in de prullenbak opnieuw, alsof het nog nooit gezien is."""
    with lock:
        rows = db.execute("SELECT id, origin, stored, meta FROM trash WHERE meta != ''").fetchall()
    jobs, done = queue.Queue(), {}
    for t in rows:
        try:
            path = full(t["stored"])
        except ValueError:
            continue
        if os.path.isfile(path):
            jobs.put((t, path))
    job.update(done=0, total=jobs.qsize())
    cancel.clear()

    def examine(w, item):
        t, path = item
        res = w.run((path, thumb_path(t["stored"])))
        if "error" not in res:
            meta = json.loads(t["meta"])
            meta.update({k: res[k] for k in ("status", "width", "height", "sha", "hash", "sharp", "taken", "preview")},
                        reasons=json.dumps(res["reasons"]), version=analyze.VERSION,
                        kind=analyze.kind_of(path), approved=0, nophoto=None)
            done[path] = (t, meta)
        job["done"] += 1

    run_workers(jobs, examine)
    return done


def restore_one(i):
    """Zet een bestand terug uit de prullenbak."""
    with lock:
        t = db.execute("SELECT * FROM trash WHERE id=?", (i,)).fetchone()
    if not t:
        raise OSError(0, "staat niet meer in de prullenbak")
    src, dst = full(t["stored"]), full(t["origin"])
    if os.path.exists(dst):
        raise OSError(0, "er staat al een bestand op deze plek")
    make_dirs(os.path.dirname(dst))
    _shift(src, dst)
    _tidy(src)
    kept = thumb_path(t["stored"])
    if os.path.exists(kept):
        os.makedirs(os.path.dirname(thumb_path(t["origin"])), exist_ok=True)
        os.replace(kept, thumb_path(t["origin"]))
    with lock, db:
        _forget(i)
        if t["meta"]:
            m = json.loads(t["meta"])
            m.pop("id", None)
            m["path"] = t["origin"]
            db.execute(f'INSERT OR REPLACE INTO files({",".join(m)}) VALUES({",".join("?" * len(m))})',
                       list(m.values()))


def restore(ids):
    done, failed = 0, []
    for i in track(ids):
        with lock:
            t = db.execute("SELECT origin FROM trash WHERE id=?", (i,)).fetchone()
        if not t:
            continue
        try:
            restore_one(i)
            done += 1
        except (OSError, ValueError) as e:
            failed.append(f'{t["origin"]}: {reason(e)}')
    return {"restored": done, "failed": failed}


def purge(ids):
    """Definitief wissen; alleen wat in de prullenbak staat."""
    done, failed = 0, []
    for i in track(ids):
        with lock:
            t = db.execute("SELECT * FROM trash WHERE id=?", (i,)).fetchone()
        if not t:
            continue
        try:
            path = full(t["stored"])
            if not in_trash(path):
                continue
            if os.path.exists(path):
                os.remove(path)
            _tidy(path)
            if os.path.exists(thumb_path(t["stored"])):
                os.remove(thumb_path(t["stored"]))
            thumb = thumb_path(t["origin"])
            if os.path.exists(thumb) and not os.path.exists(full(t["origin"])):
                os.remove(thumb)
            with lock, db:
                _forget(i)
            done += 1
        except (OSError, ValueError) as e:
            failed.append(f'{t["origin"]}: {reason(e)}')
    return {"purged": done, "failed": failed}


def _rmdir(path):
    try:
        os.rmdir(path)
    except OSError:
        pass


def extract(ids):
    """Haalt de ingebouwde JPEG uit een RAW en zet die ernaast."""
    done, failed = 0, []
    for i in track(ids):
        r = row(i)
        if not r or r["kind"] != "raw":
            continue
        try:
            path = full(r["path"])
            with open(path, "rb") as f:
                jpg = analyze.raw_preview(path, f.read())
            if not jpg:
                failed.append(f'{r["path"]}: geen ingebouwde JPEG')
                continue
            stem = os.path.join(ROOT, home_folder(rel(path)), os.path.splitext(os.path.basename(path))[0])
            target, n = stem + "_preview.jpg", 2
            while os.path.exists(target):
                target, n = f"{stem}_preview_{n}.jpg", n + 1
            with open(target, "xb") as f:
                f.write(jpg)
            give_owner(target, path)
            st = os.stat(target)
            _store(rel(target), target, st, analyze.analyze(target, thumb_path(rel(target))))
            done += 1
        except (OSError, ValueError) as e:
            failed.append(f'{r["path"]}: {reason(e)}')
    return {"extracted": done, "failed": failed}


def folders(relpath):
    if relpath == "" and ROOT == os.sep:
        return [rel(m) for m in MOUNTS if printable(m)]
    base = full(relpath)
    with os.scandir(base) as it:
        return sorted((e.name for e in it if e.is_dir(follow_symlinks=False)
                       and not e.name.startswith((".", "@", "$")) and printable(e.name)),
                      key=str.lower)
