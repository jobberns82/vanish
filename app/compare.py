"""Twee mappen vergelijken: B wordt opgeruimd en vult A aan. Uit A gaat nooit iets weg."""
import bisect
import json
import os
import re
import time
import uuid
from datetime import datetime

import numpy as np
from PIL import Image

import analyze
import library as lib
import organize
import sorter

GAP = 3 * 86400  # zoveel mag er tussen twee foto's van dezelfde map zitten
SPAN = 14 * 86400  # een map zonder datum in de naam met meer dan dit is een verzamelmap
MONTHS = sorter.MONTHS
NEAR = 12        # verschillende bits van de 128 bij hetzelfde beeld


def folders():
    return lib.get_setting("cmp_a"), lib.get_setting("cmp_b")


def scan(a, b):
    """Scant beide mappen; pas na een volledige scan kan er vergeleken worden."""
    for f in (a, b):
        if not os.path.isdir(lib.full(f)):
            raise ValueError("Map niet gevonden")
    fa, fb = lib.full(a), lib.full(b)
    if holds(fa, fb) or holds(fb, fa):
        raise ValueError("Kies twee mappen die niet in elkaar liggen")
    lib.set_setting("cmp_a", a)
    lib.set_setting("cmp_b", b)
    lib.set_setting("cmp_ready", "")
    lib.start_scan(a, b, done=lambda: lib.set_setting("cmp_ready", "1"))


def holds(outer, inner):
    """Ligt inner in outer (of is het dezelfde map), ook als die via twee koppelingen te zien is?"""
    while True:
        if lib.same_file(outer, inner):
            return True
        if inner == os.path.dirname(inner):
            return False
        inner = os.path.dirname(inner)


def pixels(r):
    return r["width"] * r["height"]


def state(r):
    return r["status"]


def better(b, a):
    """Onbeschadigd gaat voor, daarna de resolutie."""
    if state(b) != state(a):
        return state(b) < state(a)
    return pixels(b) > pixels(a) * 1.02


def stem(r):
    return os.path.splitext(os.path.basename(r["path"]))[0].lower()


def phone(r):
    return bool(sorter.is_phone(r["camera"] or "") or sorter.WHATSAPP.match(os.path.basename(r["path"])))


def same_shape(a, b):
    if not (a["width"] and a["height"] and b["width"] and b["height"]):
        return False
    return abs(a["width"] / a["height"] - b["width"] / b["height"]) < 0.02 * a["width"] / a["height"]


def small(*rows):
    """De miniaturen op gelijk formaat, of None als er een ontbreekt."""
    try:
        found = []
        for r in rows:
            with Image.open(lib.thumb_path(r["path"])) as im:
                found.append(np.asarray(im.convert("RGB").resize((96, 96), Image.BOX), dtype=np.int16))
        return found
    except OSError:
        return None


def look(a, b):
    """Vergelijkt de beelden zelf: (zelfde beeld, deel van het beeld dat gelijk is)."""
    images = small(a, b)
    if not images:
        return False, 0.0
    diff = np.abs(images[0] - images[1])
    blocks = diff.reshape(8, 12, 8, 12, 3).mean(axis=(1, 3, 4))
    return bool(diff.mean() < 5 and blocks.max() < 18), float((blocks < 6).mean())


def intact_same(b, a):
    """Is wat er van een kapotte foto over is gelijk aan hetzelfde deel van a?"""
    images = small(b, a)
    if not images:
        return False
    grey = (np.abs(images[0] - 128) <= 3).all(axis=2).reshape(8, 12, 8, 12).mean(axis=(1, 3)) > 0.05   # ook half grijze blokken tellen niet mee
    diff = np.abs(images[0] - images[1]).reshape(8, 12, 8, 12, 3).mean(axis=(1, 3, 4))
    intact = ~grey
    # minstens een tiende van het beeld moet er nog zijn, en dat deel moet kloppen
    return bool(intact.mean() >= 0.1 and (diff[intact] < 6).mean() >= 0.9)


def same_camera(a, b):
    return not (a["camera"] and b["camera"]) or a["camera"] == b["camera"]


def named_date(folder):
    """(jaar, maand, dag) volgens de mapnaam; wat er niet in staat is None."""
    year = month = day = None
    for part in folder.lower().split(os.sep):
        full = re.search(r"(?<!\d)((?:19|20)\d\d)(?:[-_. ]?(0[1-9]|1[0-2])(?:[-_. ]?([0-2]\d|3[01]))?)?(?!\d)", part)
        reverse = re.search(r"(?<!\d)([0-3]?\d)[-_. ](0?[1-9]|1[0-2])[-_. ]((?:19|20)\d\d)(?!\d)", part)
        if reverse:
            year, month, day = int(reverse[3]), int(reverse[2]), int(reverse[1])
        elif full:
            year, month, day = int(full[1]), full[2] and int(full[2]), full[3] and int(full[3])
        elif year and re.fullmatch(r"(0[1-9]|1[0-2])", part):
            month, day = int(part), None
        named = next((n for n, name in enumerate(MONTHS, 1) if re.search(rf"\b{name}\b", part)), None)
        if named:
            month = named
    return year, month, day


def contradicts(folder, moment):
    """Zegt de mapnaam iets anders dan de opnamedatum?"""
    year, month, day = named_date(folder)
    taken = datetime.fromtimestamp(moment)
    if day and year and month:
        try:
            apart = (taken.date() - datetime(year, month, day).date()).days
        except ValueError:
            return False
        return not -1 <= apart <= 14  # een vakantiemap draagt de eerste dag
    return bool((year and year != taken.year) or (month and month != taken.month))


def distance(a, b):
    if not a["hash"] or not b["hash"]:
        return 128
    return bin(int(a["hash"], 16) ^ int(b["hash"], 16)).count("1")


class Main:
    """Een verzameling foto's (map A, of de rest van B), klaar om in te zoeken."""

    def __init__(self, rows):
        self.sha, self.moment, self.name, self.undated = {}, {}, {}, {}
        hashed = {}
        for r in rows:
            if r["sha"]:
                self.sha.setdefault(r["sha"], r)
            if r["taken"]:
                self.moment.setdefault(int(r["taken"]), []).append(r)
                self.name.setdefault((int(r["taken"]), stem(r), r["kind"]), r)
            if r["hash"] and 4 < bin(int(r["hash"], 16)).count("1") < 124:
                hashed.setdefault(r["kind"], []).append(r)
        for kind, found in hashed.items():
            bits = np.array([np.frombuffer(bytes.fromhex(r["hash"]), np.uint64) for r in found])
            self.undated[kind] = (found, bits)
        # tijdlijn per soort toestel, om gaten te kunnen vullen
        self.line = {False: [], True: []}
        for r in rows:
            moment = sorter.moment_of(r)
            if moment and state(r) < 2 and not r["graphic"]:
                self.line[phone(r)].append((moment, lib.home_folder(r["path"]), r))
        self.span = {}
        for line in self.line.values():
            line.sort(key=lambda x: x[0])
            for moment, folder, _ in line:
                low, high = self.span.get(folder, (moment, moment))
                self.span[folder] = (min(low, moment), max(high, moment))

    def match(self, b, only=None):
        """(dezelfde foto, zeker, lijkt op iets). Zonder bewijs geen koppeling.

        Met `only` tellen alleen die id's mee.
        """
        ok = lambda r: only is None or r["id"] in only
        a = self.sha.get(b["sha"])
        if a and ok(a):
            return a, True, False
        alike = False
        if b["taken"]:
            # kapotte foto in A: het beeld is niet te vergelijken, naam en moment wel
            a = self.name.get((int(b["taken"]), stem(b), b["kind"]))
            if a and ok(a) and state(a) == 2 and same_camera(a, b):
                return a, True, False
            found = []
            for second in (int(b["taken"]) - 1, int(b["taken"]), int(b["taken"]) + 1):
                for a in self.moment.get(second, []):
                    if not ok(a) or a["kind"] != b["kind"] or abs(a["taken"] - b["taken"]) >= 1 or not same_camera(a, b):
                        continue
                    if a["subsec"] and b["subsec"] and a["subsec"] != b["subsec"]:
                        continue  # reeksopname: ander beeld in dezelfde seconde
                    if not same_shape(a, b):
                        continue
                    if state(b) == 2 and state(a) < 2 and intact_same(b, a):
                        found.append((stem(a) != stem(b), distance(a, b), -pixels(a), a["id"], a))
                        continue
                    d = distance(a, b)
                    same, part = look(a, b)
                    if same and d <= NEAR:
                        # zonder fracties van seconden is een gelijk formaat met een andere
                        # naam mogelijk het volgende beeld uit een reeks
                        sure = bool((a["subsec"] and b["subsec"]) or stem(a) == stem(b)
                                    or pixels(a) != pixels(b))
                        found.append((not sure, d, -pixels(a), a["id"], a))
                    elif (state(a) or state(b)) and part >= 0.5 and stem(a) == stem(b):
                        found.append((True, d, -pixels(a), a["id"], a))  # deels grijs
                    elif d <= NEAR:
                        alike = True
            if found:
                best = min(found, key=lambda f: f[:4])
                return best[4], not best[0], False
        if b["kind"] in self.undated and b["hash"]:
            found, bits = self.undated[b["kind"]]
            dist = np.bitwise_count(bits ^ np.frombuffer(bytes.fromhex(b["hash"]), np.uint64)).sum(axis=1)
            for i in np.argsort(dist, kind="stable"):
                if dist[i] > NEAR:
                    break
                a = found[i]
                # beide met een datum zijn hierboven al beoordeeld
                if ok(a) and not (a["taken"] and b["taken"]) and same_camera(a, b) and same_shape(a, b) and look(a, b)[0]:
                    return a, False, False
        return None, False, alike

    def gap(self, b):
        """(map in A, zeker) voor een ontbrekende foto, of (None, False)."""
        moment, line = sorter.moment_of(b), self.line[phone(b)]
        if not moment or not line:
            return None, False
        date = datetime.fromtimestamp(moment).date()
        start = datetime.combine(date, datetime.min.time()).timestamp()
        i = bisect.bisect_left(line, start, key=lambda x: x[0])
        same = {}
        while i < len(line) and datetime.fromtimestamp(line[i][0]).date() <= date:
            same.setdefault(line[i][1], []).append(line[i][2])
            i += 1
        if same:
            fits = [f for f in same if not contradicts(f, moment)]
            if not fits:
                return None, False
            folder = max(fits, key=lambda f: (sum(same_camera(x, b) for x in same[f]), len(same[f]), f))
            sure = len(same) == 1 and any(same_camera(x, b) for x in same[folder])
        else:
            i = bisect.bisect_left(line, moment, key=lambda x: x[0])
            if not 0 < i < len(line):
                return None, False
            before, after = line[i - 1], line[i]
            if before[1] != after[1] or after[0] - before[0] > GAP or contradicts(before[1], moment):
                return None, False
            folder, sure = before[1], False  # van deze dag staat er niets in A
        low, high = self.span[folder]
        return folder, sure and bool(b["taken"]) and (named_date(folder)[0] is not None or high - low <= SPAN)


def plan():
    a_folder, b_folder = folders()
    out = {"a": a_folder, "b": b_folder, "ready": lib.get_setting("cmp_ready") == "1",
           "items": [], "only": 0, "skipped": 0}
    if not out["ready"]:
        return out
    with lib.lock:
        rows = lib.db.execute("SELECT * FROM files ORDER BY path").fetchall()
    rows = [r for r in rows if r["version"] == analyze.VERSION]
    main = Main([r for r in rows if sorter.within(r["path"], a_folder)])
    other = [r for r in rows if sorter.within(r["path"], b_folder)]
    # de beste versie eerst: alleen die kan A vervangen of aanvullen
    other.sort(key=lambda r: (state(r), -pixels(r), -r["size"], r["path"]))
    raw_beside = {lib.home_folder(x[2]["path"]) for line in main.line.values() for x in line
                  if x[2]["kind"] == "raw" and os.path.basename(os.path.dirname(x[2]["path"])) != "RAW"}
    added, rest, kept = set(), [], set()

    def item(action, b, a=None, sure=True, target=""):
        out["items"].append({"action": action, "sure": sure, "id": b["id"], "b": b["path"],
                             "bv": f'{int(b["mtime"])}-{b["rev"]}', "bw": b["width"], "bh": b["height"],
                             "bs": b["size"], "bstate": state(b), "bt": sorter.moment_of(b), "at": a and a["taken"], "a": a and a["path"],
                             "aid": a and a["id"], "av": a and f'{int(a["mtime"])}-{a["rev"]}',
                             "aw": a and a["width"], "ah": a and a["height"], "as": a and a["size"],
                             "astate": a and state(a), "target": target})

    for b in other:
        a, sure, alike = main.match(b)
        if a is not None:
            exact = a["sha"] == b["sha"]
            if not exact and better(b, a) and a["id"] not in added:
                added.add(a["id"])
                target = os.path.join(os.path.dirname(a["path"]), os.path.basename(b["path"]))
                # een veel kleinere foto niet ongevraagd als "beter" naast A zetten
                if pixels(b) < pixels(a) * (0.98 if state(a) == 1 else 0.5):
                    sure = False
                item("better", b, a, sure, target)
            else:
                item("remove", b, a, sure and not (state(b) == 2 and state(a) > 0 and not exact))
            continue
        if b["graphic"]:
            out["skipped"] += 1
            continue
        rest.append((b, alike))

    # wat niet in A staat: eerst dubbele binnen B eruit (de beste staat vooraan)
    own = Main([b for b, _ in rest])
    for b, alike in rest:
        twin, sure, _ = own.match(b, kept)
        if twin is not None:
            item("remove", b, twin, sure)
            continue
        if not b["width"]:  # niet te openen: dat is geen foto meer om te bewaren
            out["skipped"] += 1
            continue
        kept.add(b["id"])
        # lijkt op een foto van hetzelfde moment in A, maar niet aantoonbaar gelijk: laten staan
        folder, sure = (None, False) if alike else main.gap(b)
        if folder is None:
            out["only"] += 1
            continue
        if b["kind"] == "raw" and folder not in raw_beside:
            folder = os.path.join(folder, "RAW")
        item("add", b, None, sure, os.path.join(folder, os.path.basename(b["path"])))
    out["items"].sort(key=lambda i: i["b"])
    return out


def rescan_trash():
    """De prullenbak opnieuw onderzoeken, inclusief de herkenning van niet-foto's."""
    done = lib.rescan_trash()
    paths, failed = list(done), []
    lib.job.update(done=0, total=len(paths))
    for i in range(0, len(paths), 100):
        batch = {p: {**done[p][1], "path": done[p][0]["stored"]} for p in paths[i:i + 100]}
        for path, (camera, graphic, subsec) in sorter.detect(batch, failed).items():
            t, meta = done[path]
            meta.update(camera=camera, graphic=graphic, subsec=subsec)
            with lib.lock, lib.db:
                lib.db.execute("UPDATE trash SET meta=? WHERE id=?", (json.dumps(meta), t["id"]))
        lib.job["done"] += len(batch)


def check_trash():
    """Staat van elke weggegooide foto buiten de prullenbak nog een gelijke of betere versie?

    Eerst worden alle toegevoegde mappen nagelopen, ook wat nooit gescand is.
    Alleen bij zeker bewijs telt een exemplaar; bij twijfel meldt de controle er geen.
    """
    if not lib.start_scan(*[lib.rel(m) for m in lib.MOUNTS]):
        raise RuntimeError("Er loopt al een scan")
    while lib.state["running"]:
        lib.job.update(done=lib.state["done"], total=lib.state["total"])
        time.sleep(0.5)
    if lib.state["error"]:
        raise RuntimeError(lib.state["error"])
    if lib.cancel.is_set():
        return {"failed": []}  # afgebroken: een halve controle zegt niets
    if sorter.unread():
        sorter.read()
    rescan_trash()
    with lib.lock:
        rows = lib.db.execute("SELECT * FROM files ORDER BY path").fetchall()
        thrown = lib.db.execute("SELECT * FROM trash ORDER BY id").fetchall()
    main = Main([r for r in rows if r["version"] == analyze.VERSION and not lib.in_trash(lib.full(r["path"]))])
    results, safe, alone = [], 0, 0
    for t in lib.track(thrown):
        copy = "-"
        if t["meta"]:
            b = json.loads(t["meta"])
            b["path"] = t["stored"]  # daar hoort de bewaarde miniatuur bij
            for key in ("camera", "subsec", "graphic", "nophoto"):
                b.setdefault(key, None)
            a, sure, _ = main.match(b)
            copy = ""
            if (a is not None and sure and os.path.exists(lib.full(a["path"]))
                    and not lib.same_file(lib.full(a["path"]), lib.full(t["stored"]))):
                if a["sha"] == b["sha"] or (state(a) < 2 and state(a) <= state(b) and pixels(a) >= pixels(b) * 0.98):
                    copy = a["path"]
            safe, alone = safe + bool(copy), alone + (not copy)
        results.append((copy, t["id"]))
    with lib.lock, lib.db:
        lib.db.executemany("UPDATE trash SET copy=? WHERE id=?", results)
    return {"safe": safe, "alone": alone, "failed": []}


def run(ids):
    """Voert de aangevinkte voorstellen uit. Alles wat weggaat, gaat naar de prullenbak."""
    wanted, b_folder = set(ids), folders()[1]
    chosen = [i for i in plan()["items"] if i["id"] in wanted]
    # eerst opruimen: dan bestaat het exemplaar waarmee vergeleken is nog
    chosen.sort(key=lambda i: ("remove", "better", "add").index(i["action"]))
    batch, counts, failed = uuid.uuid4().hex, {"remove": 0, "better": 0, "add": 0}, []
    disk, listings, names = organize.Folders(), {}, {}

    def note(old, new, trash=None):
        with lib.lock, lib.db:
            lib.db.execute("INSERT INTO renames(batch,old,new,done,what,trash) VALUES(?,?,?,?,?,?)",
                           (batch, old, new, time.time(), "vergelijken", trash))

    def unchanged(file_id):
        r = lib.row(file_id)
        if not r:
            raise OSError(0, "niet meer gevonden, scan opnieuw")
        st = os.stat(lib.full(r["path"]))
        if (st.st_size, st.st_mtime) != (r["size"], r["mtime"]):
            raise OSError(0, "bestand is gewijzigd, scan opnieuw")
        return r

    def discard(r, extra):
        path = lib.full(r["path"])
        side = lib.sidecars(path, listings) if extra else []
        number = lib._move_to_trash(path, json.dumps(dict(r)))
        with lib.lock, lib.db:
            lib.db.execute("DELETE FROM files WHERE id=?", (r["id"],))
        note(r["path"], "", number)
        kept = number
        for s in side:
            if os.path.exists(s):
                note(lib.rel(s), "", lib._move_to_trash(s, ""))
        return kept

    def bring(r, target):
        """Verplaatst een bestand uit B, met XMP, naar een vrije plek in A."""
        source = r["path"]
        files = disk.with_sidecars([r], True)
        folder = os.path.dirname(target)
        base = os.path.splitext(os.path.basename(target))[0]
        key = (folder, os.path.dirname(source), stem(r))  # RAW en JPEG houden dezelfde naam
        new = names.get(key)
        if new is None or os.path.exists(lib.full(os.path.join(folder, organize.new_name(source, new)))):
            new = base
            n = 2
            while os.path.exists(lib.full(os.path.join(folder, organize.new_name(source, new)))):
                new, n = f"{base}_{n}", n + 1
            names[key] = new
        for f in files:
            name = os.path.basename(f) if new.lower() == stem(r) else organize.new_name(f, new)
            to = os.path.join(folder, name)
            if f != source and os.path.exists(lib.full(to)):  # er staat al een XMP
                note(f, "", lib._move_to_trash(lib.full(f), ""))
                continue
            organize._move(f, to)
            note(f, to)

    for i in lib.track(chosen):
        try:
            b = unchanged(i["id"])
            if i["action"] == "remove":
                if i["aid"] != b["id"]:
                    a = unchanged(i["aid"])  # zonder het exemplaar dat blijft gaat niets weg
                    if not os.path.exists(lib.full(a["path"])):
                        raise OSError(0, "het exemplaar dat blijft ontbreekt")
                    if lib.same_file(lib.full(a["path"]), lib.full(b["path"])):
                        raise OSError(0, "dit is hetzelfde bestand als het exemplaar dat blijft")
                discard(b, True)
            else:  # ontbreekt in A, of is beter dan wat er staat: erbij zetten
                if i["action"] == "better":
                    unchanged(i["aid"])
                bring(b, i["target"])
            counts[i["action"]] += 1
        except (OSError, ValueError) as e:
            failed.append(f"{i['b']}: {lib.reason(e)}")
    for folder in {os.path.dirname(i["b"]) for i in chosen}:
        organize.prune(folder, b_folder or ".")
    return {**counts, "failed": failed}
