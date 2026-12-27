"""Twee mappen vergelijken: A is de hoofdopslag, B wordt opgeruimd en vult A aan."""
import bisect
import os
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
NEAR = 12        # verschillende bits van de 128 bij hetzelfde beeld


def folders():
    return lib.get_setting("cmp_a"), lib.get_setting("cmp_b")


def scan(a, b):
    """Scant beide mappen; pas na een volledige scan kan er vergeleken worden."""
    for f in (a, b):
        if not os.path.isdir(lib.full(f)):
            raise ValueError("Map niet gevonden")
    fa, fb = lib.full(a) + os.sep, lib.full(b) + os.sep
    if fa.startswith(fb) or fb.startswith(fa):
        raise ValueError("Kies twee mappen die niet in elkaar liggen")
    lib.set_setting("cmp_a", a)
    lib.set_setting("cmp_b", b)
    lib.set_setting("cmp_ready", "")
    lib.start_scan(a, b, done=lambda: lib.set_setting("cmp_ready", "1"))


def pixels(r):
    return r["width"] * r["height"]


def state(r):
    return 0 if r["approved"] else r["status"]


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


def same_colours(a, b):
    """Een zwart-witversie of andere bewerking is niet zomaar dezelfde foto."""
    try:
        small = []
        for r in (a, b):
            with Image.open(lib.thumb_path(r["path"])) as im:
                small.append(np.asarray(im.convert("RGB").resize((8, 8), Image.BOX), dtype=np.int16))
        return float(np.abs(small[0] - small[1]).mean()) < 10
    except OSError:
        return False


def distance(a, b):
    if not a["hash"] or not b["hash"]:
        return 128
    return bin(int(a["hash"], 16) ^ int(b["hash"], 16)).count("1")


class Main:
    """De inhoud van map A, klaar om in te zoeken."""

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
            if moment and state(r) < 2 and not lib.not_photo(r):
                self.line[phone(r)].append((moment, lib.home_folder(r["path"]), r))
        for line in self.line.values():
            line.sort(key=lambda x: x[0])

    def match(self, b):
        """(foto in A, zeker) of (None, False)."""
        a = self.sha.get(b["sha"])
        if a:
            return a, True
        if b["taken"]:
            # kapotte foto in A: het beeld is niet te vergelijken, naam en moment wel
            a = self.name.get((int(b["taken"]), stem(b), b["kind"]))
            if a and state(a) == 2:
                return a, True
            found = []
            for second in (int(b["taken"]) - 1, int(b["taken"]), int(b["taken"]) + 1):
                for a in self.moment.get(second, []):
                    if a["kind"] != b["kind"] or abs(a["taken"] - b["taken"]) >= 1:
                        continue
                    if a["subsec"] and b["subsec"] and a["subsec"] != b["subsec"]:
                        continue  # reeksopname: ander beeld in dezelfde seconde
                    d = distance(a, b)
                    if d <= NEAR and same_shape(a, b):
                        # zonder fracties van seconden is een gelijk formaat met een andere
                        # naam mogelijk het volgende beeld uit een reeks
                        sure = bool((a["subsec"] and b["subsec"]) or stem(a) == stem(b)
                                    or pixels(a) != pixels(b)) and same_colours(a, b)
                        found.append((not sure, d, -pixels(a), a["id"], a))
            if found:
                best = min(found, key=lambda f: f[:4])
                return best[4], not best[0]
        if b["kind"] in self.undated and b["hash"]:
            found, bits = self.undated[b["kind"]]
            dist = np.bitwise_count(bits ^ np.frombuffer(bytes.fromhex(b["hash"]), np.uint64)).sum(axis=1)
            for i in np.argsort(dist, kind="stable"):
                if dist[i] > 6:
                    break
                a = found[i]
                # beide met een datum zijn hierboven al beoordeeld
                if not (a["taken"] and b["taken"]) and same_shape(a, b):
                    return a, False
        return None, False

    def gap(self, b):
        """De map in A waar deze ontbrekende foto tussen hoort, of None."""
        moment, line = sorter.moment_of(b), self.line[phone(b)]
        if not moment or not line:
            return None
        i = bisect.bisect_left(line, moment, key=lambda x: x[0])
        around = [line[j] for j in (i - 1, i) if 0 <= j < len(line)]
        day = datetime.fromtimestamp(moment).date()
        same = [x for x in around if datetime.fromtimestamp(x[0]).date() == day]
        if same:
            return min(same, key=lambda x: abs(x[0] - moment))[1]
        if len(around) == 2 and around[0][1] == around[1][1] and around[1][0] - around[0][0] <= GAP:
            return around[0][1]
        return None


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
    replaced, added = set(), {}

    def item(action, b, a=None, sure=True, target=""):
        out["items"].append({"action": action, "sure": sure, "id": b["id"], "b": b["path"],
                             "bv": f'{int(b["mtime"])}-{b["rev"]}', "bw": b["width"], "bh": b["height"],
                             "bs": b["size"], "bstate": state(b), "a": a and a["path"],
                             "aid": a and a["id"], "av": a and f'{int(a["mtime"])}-{a["rev"]}',
                             "aw": a and a["width"], "ah": a and a["height"], "as": a and a["size"],
                             "astate": a and state(a), "target": target})

    for b in other:
        a, sure = main.match(b)
        if a is not None:
            exact = a["sha"] == b["sha"]
            if state(b) == 2 and not exact:
                out["skipped"] += 1
            elif not exact and better(b, a) and a["id"] not in replaced:
                replaced.add(a["id"])
                target = os.path.splitext(a["path"])[0] + os.path.splitext(b["path"])[1]
                # een veel grotere foto in A niet ongevraagd inruilen voor een kleinere
                if pixels(b) < pixels(a) * (0.98 if state(a) == 1 else 0.5):
                    sure = False
                item("replace", b, a, sure, target)
            else:
                item("remove", b, a, sure)
            continue
        if state(b) == 2 or lib.not_photo(b):
            out["skipped"] += 1
            continue
        if b["sha"] in added:
            item("remove", b, added[b["sha"]])  # dubbel binnen B
            continue
        folder = main.gap(b)
        if folder is None:
            out["only"] += 1
            continue
        if b["kind"] == "raw" and folder not in raw_beside:
            folder = os.path.join(folder, "RAW")
        added[b["sha"]] = b
        item("add", b, None, True, os.path.join(folder, os.path.basename(b["path"])))
    out["items"].sort(key=lambda i: i["b"])
    return out


def run(ids):
    """Voert de aangevinkte voorstellen uit. Alles wat weggaat, gaat naar de prullenbak."""
    wanted, b_folder = set(ids), folders()[1]
    chosen = [i for i in plan()["items"] if i["id"] in wanted]
    # eerst opruimen: dan bestaat het exemplaar waarmee vergeleken is nog
    chosen.sort(key=lambda i: ("remove", "replace", "add").index(i["action"]))
    batch, counts, failed = uuid.uuid4().hex, {"remove": 0, "replace": 0, "add": 0}, []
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
        number = lib._move_to_trash(path, lib.json.dumps(dict(r)))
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
                        raise OSError(0, "het exemplaar in A ontbreekt")
                discard(b, True)
            elif i["action"] == "add":
                bring(b, i["target"])
            else:
                a = unchanged(i["aid"])
                number = discard(a, False)
                try:
                    bring(b, i["target"])
                except (OSError, ValueError):
                    lib.restore_one(number)  # niet gelukt: A blijft zoals het was
                    with lib.lock, lib.db:
                        lib.db.execute("DELETE FROM renames WHERE trash=?", (number,))
                    raise
            counts[i["action"]] += 1
        except (OSError, ValueError) as e:
            failed.append(f"{i['b']}: {getattr(e, 'strerror', None) or e}")
    for folder in {os.path.dirname(i["b"]) for i in chosen}:
        organize.prune(folder, b_folder or ".")
    return {**counts, "failed": failed}
