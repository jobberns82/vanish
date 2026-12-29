"""Webserver van Vanish."""
import gzip
import hashlib
import hmac
import io
import json
import os
import secrets
import time
from datetime import timedelta

from flask import Flask, abort, jsonify, request, send_file, send_from_directory, session
from PIL import Image, ImageOps

import analyze
import compare
import library as lib
import organize
import sorter

VERSION = "1.18.1"
STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")

app = Flask(__name__, static_folder=None)


def secret_key():
    key = lib.get_setting("secret")
    if not key:
        key = secrets.token_hex(32)
        lib.set_setting("secret", key)
    return key


app.config.update(SECRET_KEY=secret_key(), SESSION_COOKIE_NAME="vanish",
                  SESSION_COOKIE_SAMESITE="Strict", SESSION_COOKIE_HTTPONLY=True,
                  PERMANENT_SESSION_LIFETIME=timedelta(days=30), MAX_CONTENT_LENGTH=4 * 1024 * 1024)

PUBLIC = {"/", "/api/me", "/api/login", "/api/setup"}
failures = []


def hashed(password, salt):
    return hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1).hex()


def logged_in():
    user = lib.get_setting("user")
    return bool(user) and session.get("user") == user


@app.before_request
def guard():
    # eigen header verplicht bij wijzigingen: andere sites kunnen die niet meesturen
    if request.method == "POST" and request.headers.get("X-Vanish") != "1":
        abort(403)
    if request.path in PUBLIC or request.path.startswith("/static/"):
        return
    if not logged_in():
        abort(401)


@app.after_request
def headers(resp):
    if (resp.mimetype == "application/json" and "gzip" in request.headers.get("Accept-Encoding", "")
            and (resp.content_length or 0) > 4096):
        resp.set_data(gzip.compress(resp.get_data(), 1))
        resp.headers["Content-Encoding"] = "gzip"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Content-Security-Policy"] = "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'"
    return resp


def body():
    return request.get_json(silent=True) or {}


def ids():
    return [int(i) for i in body().get("ids", [])]


@app.get("/")
def index():
    return send_from_directory(STATIC, "index.html", max_age=0)


@app.get("/static/<path:name>")
def static_files(name):
    return send_from_directory(STATIC, name, max_age=0)


@app.get("/api/me")
def me():
    return jsonify(version=VERSION, setup=not lib.get_setting("user"), user=logged_in())


def open_session(user):
    session.clear()
    session.permanent = True
    session["user"] = user


@app.post("/api/setup")
def setup():
    user, password = str(body().get("user", "")).strip(), str(body().get("password", ""))
    with lib.lock:
        if lib.get_setting("user"):
            abort(403)
        if not user or len(password) < 8:
            return jsonify(error="Wachtwoord minimaal 8 tekens"), 400
        salt = secrets.token_hex(16)
        lib.set_setting("salt", salt)
        lib.set_setting("password", hashed(password, salt))
        lib.set_setting("user", user)
    open_session(user)
    return jsonify(ok=True)


@app.post("/api/login")
def login():
    now = time.time()
    failures[:] = [t for t in failures if now - t < 300]
    if len(failures) >= 10:
        return jsonify(error="Te veel pogingen, wacht 5 minuten"), 429
    user, password = str(body().get("user", "")).strip(), str(body().get("password", ""))
    salt, stored = lib.get_setting("salt"), lib.get_setting("password")
    if salt and hmac.compare_digest(hashed(password, salt), stored) and user == lib.get_setting("user"):
        open_session(user)
        return jsonify(ok=True)
    failures.append(now)
    return jsonify(error="Onjuiste gegevens"), 401


@app.post("/api/logout")
def logout():
    session.clear()
    return jsonify(ok=True)


@app.get("/api/status")
def status():
    return jsonify(**lib.state, job=lib.job)


TABS = ("bad", "doubt", "exact", "similar", "small", "blur", "graphic", "all", "sort", "rename")


@app.get("/api/data")
def data():
    folders = {t: f for t in TABS if (f := lib.tab_folder(t)) is not None}
    return jsonify(items=lib.items(), groups={t: lib.known_groups(t) for t in ("exact", "similar")}, folders=folders,
                   trash=lib.trash_list(), trash_dir=lib.get_setting("trash_dir"), unread=sorter.unread(), moved=last("verplaatsen"))


@app.get("/api/groups")
def groups():
    tab = request.args.get("tab")
    if tab not in ("exact", "similar"):
        abort(400)
    return jsonify(groups=lib.groups(tab))


@app.get("/api/folders")
def folders():
    try:
        path = request.args.get("path", "")
        return jsonify(folders=lib.folders(path), up=path and os.path.dirname(path) if lib.available(os.path.dirname(path)) else "",
                       pick=lib.available(path))
    except (ValueError, OSError):
        abort(400)


@app.post("/api/scan")
def scan():
    try:
        folder, tab = str(body().get("folder", "")), body().get("tab")
        if tab not in TABS:
            abort(400)
        if not os.path.isdir(lib.full(folder)):
            abort(400)
        with lib.lock:
            if lib.job["running"]:
                return jsonify(error="Er loopt al een actie"), 409
            if not lib.start_scan(folder):
                return jsonify(error="Er loopt al een scan"), 409
        lib.set_setting("tab:" + tab, folder)
        return jsonify(ok=True)
    except ValueError:
        abort(400)


@app.post("/api/view-folder")
def view_folder():
    """Laat een ander tabblad dezelfde, al gescande map tonen."""
    tab, source = body().get("tab"), body().get("source")
    if tab not in TABS or source not in TABS or lib.tab_folder(source) is None:
        abort(400)
    lib.set_setting("tab:" + tab, lib.tab_folder(source))
    return jsonify(ok=True)


@app.post("/api/cancel")
def cancel():
    lib.cancel.set()
    return jsonify(ok=True)


def background(label, fn, *args, changes_files=False):
    with lib.lock:  # kijken en starten in een keer, zodat er niets tussendoor glipt
        if changes_files and lib.state["running"]:
            return jsonify(error="Wacht tot de scan klaar is"), 409
        job = lib.start_job(label, fn, *args)
    if job:
        return jsonify(job=job)
    return jsonify(error="Er loopt al een actie"), 409


def bad_name(name):
    """Melding als dit geen naam voor een nieuwe map kan zijn."""
    if "/" in name or "\\" in name or name.startswith((".", "@", "$")) or len(name.encode()) > 200:
        return jsonify(error="Deze mapnaam kan niet: geen / en niet beginnen met een punt, @ of $"), 400


@app.post("/api/trash")
def trash():
    return background("Naar prullenbak", lib.trash, ids(), bool(body().get("pair")))


@app.post("/api/move")
def move():
    folder, name = str(body().get("folder", "")), str(body().get("name", "")).strip()
    if error := bad_name(name):
        return error
    try:
        if not os.path.isdir(lib.full(folder)):
            abort(400)
        target = os.path.join(folder, name) if name else folder
        lib.full(target)
        if lib.in_trash(lib.full(target)):
            return jsonify(error="Dat is de prullenbak; gebruik Naar prullenbak"), 400
    except (ValueError, OSError):
        return jsonify(error="Deze map kan niet worden gebruikt"), 400
    return background("Verplaatsen", organize.move, ids(), target, bool(body().get("pair")), changes_files=True)


@app.post("/api/trash-folder")
def trash_folder():
    folder, name = str(body().get("folder", "")), str(body().get("name", "")).strip()
    if error := bad_name(name):
        return error
    if lib.job["running"] or lib.state["running"]:
        return jsonify(error="Wacht tot de scan of actie klaar is"), 409
    try:
        lib.set_trash_dir(os.path.join(folder, name) if name else folder)
    except (ValueError, OSError) as e:
        return jsonify(error=lib.reason(e)), 400
    return background("Prullenbak verhuizen", lib.move_trash)


@app.post("/api/trash-check")
def trash_check():
    return background("Prullenbak scannen", compare.check_trash)


@app.get("/api/trash-thumb/<int:i>")
def trash_thumb(i):
    with lib.lock:
        t = lib.db.execute("SELECT stored FROM trash WHERE id=?", (i,)).fetchone()
    if not t or not os.path.exists(lib.thumb_path(t["stored"])):
        abort(404)
    return send_file(lib.thumb_path(t["stored"]), mimetype="image/jpeg", max_age=0)


@app.post("/api/restore")
def restore():
    return background("Terugzetten", lib.restore, ids())


@app.post("/api/purge")
def purge():
    return background("Definitief wissen", lib.purge, ids())


@app.post("/api/approve")
def approve():
    lib.approve(ids(), body().get("value", True))
    return jsonify(ok=True)


@app.post("/api/extract")
def extract():
    return background("JPEG redden", lib.extract, ids())


@app.post("/api/rotate")
def rotate():
    return background("Draaien", organize.rotate, ids(), int(body().get("turns", 1)), changes_files=True)


def last(what):
    batch = organize.last_batch(what)
    return {"count": batch["count"], "what": what}


@app.post("/api/plan")
def plan():
    return jsonify(**organize.plan(ids() or None), undo=last("hernoemen"))


@app.post("/api/rename")
def rename():
    return background("Hernoemen", organize.rename, ids() or None, changes_files=True)


@app.post("/api/sortplan")
def sortplan():
    if body().get("by") in ("month", "day"):
        lib.set_setting("sort_by", body()["by"])
    return jsonify(**sorter.plan(), unread=sorter.unread(), undo=last("sorteren"))


@app.post("/api/sort")
def sort():
    return background("Sorteren", sorter.sort, changes_files=True)


@app.get("/api/compare")
def compare_folders():
    a, b = compare.folders()
    return jsonify(a=a, b=b)


@app.post("/api/compare/scan")
def compare_scan():
    try:
        with lib.lock:
            if lib.job["running"] or lib.state["running"]:
                return jsonify(error="Er loopt al een actie"), 409
            compare.scan(str(body().get("a", "")), str(body().get("b", "")))
    except ValueError as e:
        return jsonify(error=str(e)), 400
    return jsonify(ok=True)


@app.post("/api/compare/plan")
def compare_plan():
    return jsonify(**compare.plan(), unread=sorter.unread(), undo=last("vergelijken"))


@app.post("/api/compare/run")
def compare_run():
    return background("Vergelijken uitvoeren", compare.run, ids(), changes_files=True)


@app.post("/api/event")
def event():
    sorter.name_day(str(body().get("day", "")), str(body().get("name", "")))
    return jsonify(ok=True)


@app.post("/api/read")
def read():
    return background("Fotogegevens lezen", sorter.read)


@app.post("/api/nophoto")
def nophoto():
    sorter.mark(ids(), bool(body().get("value")))
    return jsonify(ok=True)


@app.post("/api/undo")
def undo():
    what = body().get("what")
    if what not in ("hernoemen", "sorteren", "vergelijken", "verplaatsen"):
        abort(400)
    return background("Ongedaan maken", organize.undo, what, changes_files=True)


@app.get("/api/thumb/<int:file_id>")
def thumb(file_id):
    r = lib.row(file_id)
    if not r or not os.path.exists(lib.thumb_path(r["path"])):
        abort(404)
    return send_file(lib.thumb_path(r["path"]), mimetype="image/jpeg", max_age=86400)


@app.get("/api/view/<int:file_id>")
def view(file_id):
    """Grote weergave, met de schade zoals die in het bestand zit."""
    r = lib.row(file_id)
    if not r:
        abort(404)
    return large(r, r["path"])


@app.get("/api/trash-view/<int:i>")
def trash_view(i):
    with lib.lock:
        t = lib.db.execute("SELECT stored, meta FROM trash WHERE id=?", (i,)).fetchone()
    if not t or not t["meta"]:
        abort(404)
    return large(json.loads(t["meta"]), t["stored"])


def large(r, relpath):
    try:
        path = lib.full(relpath)
        with open(path, "rb") as f:
            raw = f.read()
        if r["kind"] == "raw":
            turned = analyze.raw_orientation(raw)
            raw = analyze.raw_preview(path, raw) or b""
        if r["kind"] != "other":
            with Image.open(io.BytesIO(raw)) as head:
                orientation = head.getexif().get(274, 1)
            if r["kind"] == "raw" and turned:
                orientation = turned
            img, _ = analyze.djpeg(raw, "1/2" if max(r["width"], r["height"]) > 3000 else "1/1")
            img = img or analyze.pillow_strict(raw)
            img = ImageOps.exif_transpose(analyze._with_orientation(img, orientation))
        else:
            img = Image.open(io.BytesIO(raw)).convert("RGB")
        img.thumbnail((2400, 2400))
        out = io.BytesIO()
        img.save(out, "JPEG", quality=88)
        out.seek(0)
        return send_file(out, mimetype="image/jpeg", max_age=3600)
    except Exception:
        if os.path.exists(lib.thumb_path(relpath)):
            return send_file(lib.thumb_path(relpath), mimetype="image/jpeg")
        abort(404)


if __name__ == "__main__":
    lib.adopt()
    from waitress import serve
    serve(app, host="0.0.0.0", port=int(os.environ.get("PORT", 8080)), threads=8)
