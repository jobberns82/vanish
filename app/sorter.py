"""Sorteren in datummappen en herkennen van afbeeldingen die geen foto zijn."""
import json
import os
import re
import subprocess
from datetime import date, datetime

import numpy as np
from PIL import Image

import analyze
import library as lib
import organize

MOBILE = "Mobiel"
GRAPHICS = "Screenshots en logo's"
MONTHS = ("januari", "februari", "maart", "april", "mei", "juni", "juli",
          "augustus", "september", "oktober", "november", "december")
WHATSAPP = re.compile(r"^(?:IMG-(\d{8})-WA\d+|WhatsApp (?:Image|Afbeelding) (\d{4}-\d{2}-\d{2}))", re.I)
PHONES = ("apple", "google", "huawei", "xiaomi", "oneplus", "motorola", "lg", "lge", "oppo", "vivo",
          "realme", "nothing", "fairphone", "hmd", "nokia", "htc", "blackberry", "sony ericsson",
          "honor", "asus", "zte")
# schermmaten van telefoons; die komen bij foto's zonder cameragegevens niet voor
PHONE_SCREENS = {(640, 1136), (750, 1334), (828, 1792), (1125, 2436), (1170, 2532), (1179, 2556),
                 (1242, 2208), (1242, 2688), (1284, 2778), (1290, 2796), (1080, 2160), (1080, 2220),
                 (1080, 2280), (1080, 2340), (1080, 2400), (1440, 2960), (1440, 3040), (1440, 3200)}
SCREENS = {(720, 1280), (1080, 1920), (1440, 2560), (768, 1366), (800, 1280), (900, 1440),
           (1050, 1680), (1200, 1920), (1600, 2560), (2160, 3840), (1800, 2880), (1600, 2160),
           (1536, 2048), (1668, 2388), (2048, 2732)}


# ---------------------------------------------------------------- herkennen

def is_phone(camera):
    make, _, model = camera.lower().partition("|")
    first = make.split()[0] if make else ""
    if make in PHONES or first in PHONES:
        return True
    if first == "samsung":  # Samsung maakte ook gewone camera's
        return model.startswith(("sm-", "gt-i", "gt-n", "sch-", "sgh-", "shv-")) or "galaxy" in model
    if first == "sony":
        return "xperia" in model or bool(re.match(r"(xq-|so-|sov|[c-j]\d{4}$)", model))
    return False


def looks_drawn(thumb):
    """Grote egale vlakken in weinig kleuren: een tekening, logo of scherm."""
    with Image.open(thumb) as im:
        a = np.asarray(im.convert("RGB"), dtype=np.int16)
    if min(a.shape[:2]) < 8:
        return False
    flat = (np.abs(np.diff(a, axis=1)).max(axis=2) <= 3).mean()
    colours = (a >> 4).reshape(-1, 3) @ np.array([256, 16, 1])
    common = np.sort(np.bincount(colours, minlength=4096))[-12:].sum() / colours.size
    return bool(flat > 0.6 and common > 0.8)


def graphic_reason(r, comment):
    name = os.path.basename(r["path"]).lower()
    if "screenshot" in comment.lower() or re.search(r"screen[ _-]?shot|schermafbeelding|schermfoto|schermopname", name):
        return "Screenshot"
    if re.search(r"(^|[ _.-])(logo|icon|icoon|banner)($|[ _.-]|\d)", name):
        return "Logo"
    if WHATSAPP.match(os.path.basename(r["path"])):
        return ""
    size = tuple(sorted((r["width"] or 0, r["height"] or 0)))
    png = name.endswith(".png")
    if size in PHONE_SCREENS or (png and size in SCREENS):
        return "Schermafmeting"
    if png:
        try:
            with Image.open(lib.full(r["path"])) as im:
                if im.has_transparency_data and im.convert("RGBA").getchannel("A").getextrema()[0] < 250:
                    return "Doorzichtige afbeelding"
        except Exception:
            pass
    # Niet bij JPEG: een foto met veel lucht, sneeuw of donker is daar niet van een
    # tekening te onderscheiden. Alleen bij gave bestanden: schade is ook egaal.
    thumb = lib.thumb_path(r["path"])
    if png and r["status"] == 0 and os.path.exists(thumb) and looks_drawn(thumb):
        return "Egale vlakken"
    return ""


RULES = "3"  # ophogen als de herkenning wijzigt


def reread_after_update():
    """Eerdere automatische oordelen vervallen; eigen keuzes (nophoto) blijven."""
    if lib.get_setting("rules") != RULES:
        with lib.lock, lib.db:
            lib.db.execute("UPDATE files SET camera=NULL, graphic=NULL")
        lib.set_setting("rules", RULES)


reread_after_update()


def unread():
    with lib.lock:
        return lib.db.execute("SELECT COUNT(*) FROM files WHERE camera IS NULL").fetchone()[0]


def detect(paths, failed):
    """{volledig pad: (camera, reden waarom het geen foto is, onderdeel van een seconde)}."""
    found = {}
    try:
        p = subprocess.run(["exiftool", "-j", "-Make", "-Model", "-UserComment", "-SubSecTimeOriginal", *paths],
                           capture_output=True, timeout=600)
        for tags in json.loads(p.stdout.decode("utf-8", "replace") or "[]"):
            found[tags.get("SourceFile")] = tags
    except (OSError, ValueError, subprocess.TimeoutExpired) as e:
        failed.append(f"{next(iter(paths.values()))['path']}: {e}")
    out = {}
    for path, r in paths.items():
        tags = found.get(path, {})
        make, model = (str(tags.get(k, "")).strip() for k in ("Make", "Model"))
        camera = f"{make}|{model}" if make or model else ""
        try:
            reason = "" if camera or r["kind"] == "raw" else graphic_reason(r, str(tags.get("UserComment", "")))
        except Exception:
            reason = ""
        out[path] = (camera, reason, str(tags.get("SubSecTimeOriginal", "")).strip())
    return out


def read():
    """Leest per foto de camera en bepaalt of het een foto is. Wijzigt geen bestanden."""
    with lib.lock:
        rows = lib.db.execute("SELECT * FROM files WHERE camera IS NULL").fetchall()
    size, failed = 100, []
    batches = [rows[i:i + size] for i in range(0, len(rows), size)]
    lib.job.update(done=0, total=len(rows))
    for batch in batches:
        paths = {}
        for r in batch:
            try:
                paths[lib.full(r["path"])] = r
            except ValueError:
                pass
        # elke regel krijgt een uitkomst, anders blijft het lezen zich herhalen
        updates = [("", "", "", r["id"]) for r in batch if r not in paths.values()]
        updates += [(*found, paths[path]["id"]) for path, found in detect(paths, failed).items()]
        with lib.lock, lib.db:
            lib.db.executemany("UPDATE files SET camera=?, graphic=?, subsec=? WHERE id=?", updates)
        lib.job["done"] += len(batch)
    return {"read": len(rows), "failed": failed}


def mark(ids, value):
    with lib.lock, lib.db:
        lib.db.executemany("UPDATE files SET nophoto=? WHERE id=?", [(int(value), i) for i in ids])


# ---------------------------------------------------------------- namen van dagen

def clean(name):
    name = re.sub(r'[\x00-\x1f/\\:*?"<>|]', " ", name)
    return " ".join(name.split()).strip(". ")[:60]


def events():
    return json.loads(lib.get_setting("events", "{}"))


def name_day(day, name):
    date.fromisoformat(day)
    with lib.lock:
        all_events = events()
        all_events[day] = clean(name)
        lib.set_setting("events", json.dumps(all_events))


def folder_names(days, current):
    """Mapnaam per dag. Dagen vlak na elkaar met dezelfde naam komen in een map."""
    given = events()
    names, start, previous, last_name = {}, "", None, ""
    for day in sorted(days):
        name = given.get(day, current.get(day, ""))
        moment = date.fromisoformat(day)
        if not (name and name.lower() == last_name.lower() and (moment - previous).days <= 3):
            start = day
        names[day] = (f"{start} {name}" if name else day, name)
        previous, last_name = moment, name
    return names


# ---------------------------------------------------------------- sorteren

def within(path, folder):
    return not folder or path.startswith(folder + os.sep)


def places():
    """De fotomap (laatst gescand) en de map voor mobiele foto's ernaast."""
    photos = lib.tab_folder("sort") or ""
    if os.path.basename(photos) == MOBILE:
        return photos, photos
    parent = os.path.dirname(photos)
    # naast een toegevoegde map zelf kan niets: dan komt Mobiel erin
    mobile = os.path.join(parent if lib.available(parent) else photos, MOBILE)
    return photos, mobile


def moment_of(r):
    if r["taken"]:
        return r["taken"]
    m = WHATSAPP.match(os.path.basename(r["path"]))
    if m:  # WhatsApp bewaart geen opnamedatum, de naam wel de datum van verzenden
        try:
            return datetime.strptime((m[1] or m[2]).replace("-", ""), "%Y%m%d").timestamp() + 43200
        except ValueError:
            pass
    return None


def per_month():
    return lib.get_setting("sort_by") != "day"


def plan():
    photos, mobile = places()
    month = per_month()
    disk = organize.Folders()
    order, graphics, undated, stale, broken = [], [], [], 0, 0
    current = {}  # dag -> naam die de map nu al heeft
    for members in organize.shots() if lib.tab_folder("sort") is not None else []:
        members = [r for r in members if within(r["path"], photos) or within(r["path"], mobile)]
        # per maand gaat alles mee wat te openen is, ook beschadigd
        usable = [r for r in members if r["status"] < 2 or r["approved"] or (month and r["width"])]
        broken += len(members) - len(usable)
        fresh = [r for r in usable if r["version"] == analyze.VERSION and r["camera"] is not None]
        stale += len(usable) - len(fresh)
        if len(fresh) != len(usable) or not usable:
            continue
        other = [r for r in usable if lib.not_photo(r)]
        graphics += other
        usable = [r for r in usable if not lib.not_photo(r)]
        if not usable:
            continue
        dated = sorted((r for r in usable if moment_of(r)), key=lambda r: r["kind"] != "raw")
        if not dated:
            undated += [r["path"] for r in usable]
            continue
        apart = max(map(moment_of, dated)) - min(map(moment_of, dated)) > 2
        for group in ([[r] for r in dated] if apart else [usable]):
            first = next(r for r in sorted(group, key=lambda r: r["kind"] != "raw") if moment_of(r))
            day = datetime.fromtimestamp(moment_of(first)).strftime("%Y-%m-%d")
            phone = any(is_phone(r["camera"]) or WHATSAPP.match(os.path.basename(r["path"]))
                        or (within(r["path"], mobile) and mobile != photos) for r in group)
            order.append((day, moment_of(first), group, phone, not apart))
            m = re.fullmatch(day + r" (.+)", os.path.basename(lib.home_folder(first["path"])))
            if m:
                current[day] = m[1]

    names = folder_names({o[0] for o in order}, current)
    days, groups, unchanged = {}, [], 0

    def add(files, folder_for):
        """Zet een opname klaar; geeft het aantal bestanden dat verhuist."""
        nonlocal unchanged
        if all(os.path.dirname(f) == folder_for(f) for f in files):
            unchanged += len(files)
            return 0
        stem = os.path.splitext(os.path.basename(files[0]))[0]
        targets = list(dict.fromkeys(folder_for(f) for f in files))
        stays = [f for f in files if os.path.dirname(f) == folder_for(f)]
        new = disk.free(targets, stem, stays)
        pairs = []
        for f in files:
            name = os.path.basename(f)
            if new != stem:
                name = organize.new_name(f, new)
            target = os.path.join(folder_for(f), name)
            if target != f:
                pairs.append((f, target))
        groups.append(pairs)
        return len(pairs)

    for day, _, members, phone, together in sorted(order, key=lambda o: (o[1], o[2][0]["path"])):
        folder, name = names[day]
        base = mobile if phone else photos
        if month:
            key, name, shown = day[:7], "", f"{day[:4]}/{MONTHS[int(day[5:7]) - 1]}"
        else:
            key, shown = day, f"{folder[:4]}/{folder[5:7]}/{folder}"
        target = os.path.join(base, *shown.split("/"))
        files = disk.with_sidecars(members, together)
        raws = {r["path"] for r in members if r["kind"] == "raw"}
        stems = {os.path.splitext(p)[0].lower() for p in raws}

        def folder_for(f):
            low = f.lower()
            is_raw = f in raws or (low.endswith(".xmp") and
                                   (os.path.splitext(f)[0] in raws or os.path.splitext(low)[0] in stems))
            return os.path.join(target, "RAW") if is_raw else target

        entry = days.setdefault(key, {"day": key, "name": name, "folder": shown, "photos": 0,
                                      "mobile": 0, "moving": 0, "thumbs": []})
        entry["mobile" if phone else "photos"] += len(members)
        if len(entry["thumbs"]) < 4:
            entry["thumbs"].append([members[0]["id"], f'{int(members[0]["mtime"])}-{members[0]["rev"]}'])
        entry["moving"] += add(files, folder_for)

    moving = 0
    target = os.path.join(photos, GRAPHICS)
    for r in graphics:
        moving += add(disk.with_sidecars([r], False), lambda f: target)

    return {"days": sorted(days.values(), key=lambda d: d["day"], reverse=True), "groups": groups,
            "graphics": {"count": len(graphics), "moving": moving}, "undated": undated,
            "stale": stale, "broken": broken, "unchanged": unchanged,
            "photos": photos, "mobile": mobile, "by": "month" if month else "day"}


def sort():
    proposal = plan()
    photos, mobile = places()
    done, failed = organize.move_all("sorteren", proposal["groups"], (photos or ".", mobile))
    return {"sorted": done, "failed": failed}
