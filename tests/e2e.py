"""End-to-end test battery for Refrata.

Boots the real application (QML UI + libVLC engine) in-process with an isolated
data directory and synthetic media, then exercises every feature: library,
settings, playback, tracks, subtitles, equalizer, image adjustments, snapshots,
queue, playlists, network streams, resume, sleep timer, UI navigation with real
mouse/keyboard events, panels, fullscreen, drag & drop logic and shutdown.

Any Qt/QML warning emitted during the run fails the suite.

    python tests/e2e.py            # full run
    python tests/e2e.py -k queue   # only tests whose name contains "queue"
"""
from __future__ import annotations

import argparse
import functools
import http.server
import json
import os
import socketserver
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENTRY = ROOT / "src" / "refrata" / "__main__.py"
# `Refrata.exe --selftest` creates the temp dir before the app modules load
TMP = Path(os.environ.get("REFRATA_E2E_TMP") or tempfile.mkdtemp(prefix="refrata_e2e_"))
os.environ["REFRATA_E2E_TMP"] = str(TMP)
os.environ["REFRATA_DATA"] = str(TMP / "data")
os.environ["REFRATA_NO_HOOK"] = "1"   # no system-wide keyboard hook while the battery types
# no Windows media session either: it would take the person's keyboard media keys during the run
os.environ.setdefault("REFRATA_NO_MEDIAKEYS", "1")
# the battery checks Portuguese text: "auto" resolves to Portuguese whatever the Windows language
os.environ["REFRATA_LANG"] = "pt"
(TMP / "data").mkdir(parents=True, exist_ok=True)
FROZEN = bool(getattr(sys, "frozen", False))
if not FROZEN:
    sys.path[:0] = [str(ROOT), str(ROOT / "src")]

import refrata.__main__ as main  # noqa: E402  (configures libVLC paths + Qt message capture)
from PySide6.QtCore import QCoreApplication, QEvent, QMetaObject, QObject, QPoint, QPointF, Qt, Q_ARG, Q_RETURN_ARG  # noqa: E402
from PySide6.QtGui import QGuiApplication, QImage, QWindow  # noqa: E402
from PySide6.QtQuick import QQuickItem  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402

from tests.fixtures import make_all  # noqa: E402

# ----------------------------------------------------------------- harness
RESULTS: list[tuple[str, bool, str]] = []
CURRENT = {"test": ""}


class Fail(Exception):
    pass


def check(cond, what, detail=""):
    if not cond:
        raise Fail(f"{what}" + (f" — {detail}" if detail else ""))


def pump(seconds=0.05):
    end = time.time() + seconds
    app = QGuiApplication.instance()
    while time.time() < end:
        app.processEvents()
        time.sleep(0.005)


def wait(cond, timeout=10.0, what="condition"):
    end = time.time() + timeout
    app = QGuiApplication.instance()
    while time.time() < end:
        app.processEvents()
        try:
            if cond():
                return True
        except Exception:
            pass
        time.sleep(0.01)
    raise Fail(f"timeout waiting for {what}")


def call(obj, method, *args):
    """Invoke a QML JS function (all params are QVariant)."""
    ret = Q_RETURN_ARG("QVariant")
    ok = QMetaObject.invokeMethod(obj, method, Qt.ConnectionType.DirectConnection, ret,
                                  *[Q_ARG("QVariant", a) for a in args])
    return ok


def center_of(item: QQuickItem) -> QPoint:
    p = item.mapToScene(QPointF(item.width() / 2, item.height() / 2))
    return QPoint(int(p.x()), int(p.y()))


def click(parts, name_or_item, button=Qt.MouseButton.LeftButton, double=False, at=None):
    item = parts.find(name_or_item) if isinstance(name_or_item, str) else name_or_item
    check(item.isVisible(), f"'{name_or_item}' is visible before clicking")
    pos = center_of(item) if at is None else at
    QTest.mouseMove(parts.win, pos)
    pump(0.03)
    if double:
        QTest.mouseDClick(parts.win, button, Qt.KeyboardModifier.NoModifier, pos)
    else:
        QTest.mouseClick(parts.win, button, Qt.KeyboardModifier.NoModifier, pos)
    pump(0.08)


FOCUS_LOSSES = []


def ensure_focus(parts):
    """Window shortcuts only fire in the active window. If another app (the person using the
    PC while the suite runs) took the foreground, bring ours back before sending keys."""
    if QGuiApplication.focusWindow() is parts.win:
        return
    FOCUS_LOSSES.append(CURRENT["test"])
    end = time.time() + 4
    while time.time() < end and QGuiApplication.focusWindow() is not parts.win:
        parts.ctl.activate(parts.win)
        pump(0.15)
    check(QGuiApplication.focusWindow() is parts.win,
          "test window is active for keyboard input (another app holds the foreground)")


def key(parts, k, mod=Qt.KeyboardModifier.NoModifier):
    ensure_focus(parts)
    QTest.keyClick(parts.win, k, mod)
    pump(0.08)


def QCursorPos():
    from PySide6.QtGui import QCursor
    return QCursor.pos()


def move_mouse(parts, pos: QPoint):
    from PySide6.QtCore import QEvent
    from PySide6.QtGui import QMouseEvent
    ev = QMouseEvent(QEvent.Type.MouseMove, QPointF(pos), QPointF(parts.win.mapToGlobal(pos)),
                     Qt.MouseButton.NoButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
    QGuiApplication.sendEvent(parts.win, ev)
    pump(0.1)


def type_text(parts, text):
    """QTest.keyClicks has no QWindow overload in PySide6: send key events with text."""
    from PySide6.QtCore import QEvent
    from PySide6.QtGui import QKeyEvent
    ensure_focus(parts)
    for ch in text:
        code = ord(ch.upper()) if ch.isascii() and ch.isalnum() else Qt.Key.Key_unknown
        for typ in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
            QGuiApplication.sendEvent(parts.win, QKeyEvent(typ, code, Qt.KeyboardModifier.NoModifier, ch))
    pump(0.1)


TESTS = []


def test(fn):
    TESTS.append(fn)
    return fn


# ------------------------------------------------------------------ fixtures
class Ctx:
    parts: main.AppParts
    fx: dict
    messages: list
    http_port: int


C = Ctx()


def start_http(root: Path) -> int:
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(root))

    class Quiet(handler.func):  # type: ignore[misc]
        def log_message(self, *a):
            pass

        def do_GET(self):
            # /download/<name> answers 302 like GitHub release assets do
            if self.path.startswith("/download/"):
                self.send_response(302)
                self.send_header("Location", "/" + self.path[len("/download/"):])
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            super().do_GET()

    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(root)))
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv.server_address[1]


def eng():
    return C.parts.engine


def win():
    return C.parts.win


def quick_window():
    """The Space preview window, made with the warm-up or at the first Space (Main.qml)."""
    from PySide6.QtGui import QWindow
    root = C.parts.qml.rootObjects()[0]
    root.setProperty("quickWanted", True)
    return root.findChild(QWindow, "quickPlayer")


def stop_playback():
    eng().clearQueue()
    pump(0.3)


def picture_problem() -> str:
    """"" when the video frame on screen is a real picture; frames arriving is not enough (an empty
    YUV picture, all green, came through after every GPU-decoded item and no test looked)."""
    f = eng()._last_frame
    if f is None:
        return "no picture yet"
    img = f.toImage()
    if img.isNull():
        return "the frame does not convert to an image"
    w, h = img.width(), img.height()
    rgb = [(c.red(), c.green(), c.blue()) for c in
           (img.pixelColor(int(w * x / 6), int(h * y / 5)) for x in range(1, 6) for y in range(1, 5))]
    if all(r < 12 and b < 12 and 110 < g < 160 for r, g, b in rgb):
        return f"green screen (an empty YUV picture): {rgb[0]}"
    if max(max(abs(a - b) for a, b in zip(rgb[0], c)) for c in rgb) < 6:
        return f"a flat picture, one colour everywhere: {rgb[0]}"
    return ""


def final_picture_check():
    """After every test: a video still playing shows a real picture."""
    e = eng()
    if e.state == "playing" and not e.isAudio and e._frames_seen > 5 and e.castingTo == "":
        t_end = time.time() + 2
        while picture_problem() and time.time() < t_end:
            pump(0.05)
        p = picture_problem()
        check(not p, f"at the end, the video on screen shows a picture ({Path(e.currentPath).name})", p)


def baseline():
    """The app as it opens: nothing playing, player and side panels closed, the Home page."""
    w = C.parts.win
    pv = C.parts.find("playerView")
    if pv is not None:
        pv.setProperty("panel", "")
    if w.property("fullscreen"):
        w.showNormal()
    w.setProperty("playerOpen", False)
    w.setProperty("page", 0)
    eng().clearQueue()
    pump(0.6)


# ===================================================================== TESTS
@test
def t01_app_boots_without_qml_warnings():
    check(C.parts.win.isVisible(), "main window visible")
    check(C.parts.win.width() >= 1040, "window respects minimum width")
    check(not C.boot_messages, "no Qt/QML warnings at boot", "; ".join(C.boot_messages[:5]))
    if FROZEN and sys.platform == "win32":   # on Linux the package uses the distribution's libVLC on purpose
        app_dir = Path(sys.executable).parent
        check(main.VLC_DIR is not None and app_dir in Path(main.VLC_DIR).parents,
              "packaged build uses its bundled libVLC, not a system VLC", str(main.VLC_DIR))
        check(C.parts.ctl.about.get("vlcBundled") is True, "About reports the bundled engine")
    # pages other than the one on screen are built in the background once the window settles
    wait(lambda: win().property("pagesWarm"), 5, "background pages started")

    def found(name):
        try:
            C.parts.find(name)
            return True
        except LookupError:
            return False
    for name in ["sidebar", "homePage", "videosPage", "musicPage", "queuePage", "networkPage", "historyPage",
                 "settingsPage", "miniPlayer", "playerView", "mediaMenu", "toast", "dropArea"]:
        wait(lambda: found(name), 5, f"{name} is built")


@test
def t02_library_scan_counts_and_titles():
    lib = C.parts.library
    lib.rescan()
    wait(lambda: not lib.scanning and lib.videoCount > 0, 20, "library scan")
    check(lib.videoCount == 3, "3 videos found (2 mkv + corrupt mp4)", str(lib.videoCount))
    check(lib.audioCount == 3, "3 audio files found", str(lib.audioCount))
    info = lib.info(str(C.fx["video"]))
    check(info.get("title") == "Filme Teste 2024", "scene-style filename cleaned into a nice title", info.get("title"))
    check(info.get("ext") == "MKV" and info.get("folder") == "Filmes", "ext / folder metadata", str(info))


@test
def t03_library_durations_thumbnails_cache():
    lib = C.parts.library
    v = str(C.fx["video"])
    wait(lambda: lib.info(v).get("thumb"), 30, "video thumbnail")
    info = lib.info(v)
    thumb = Path(QUrlLocal(info["thumb"]))
    check(thumb.exists(), "thumbnail file exists", str(thumb))
    img = QImage(str(thumb))
    check(not img.isNull() and img.width() == 640, "thumbnail decodes at source width", f"{img.width()}x{img.height()}")
    check(abs(info["duration"] - 30000) < 600, "video duration parsed", str(info["duration"]))
    a = str(C.fx["tone_a"])
    wait(lambda: lib.info(a).get("duration", 0) > 0, 20, "audio duration")
    check(abs(lib.info(a)["duration"] - 3000) < 300, "audio duration ~3 s", str(lib.info(a)["duration"]))
    check(lib.totalHours > 0, "total hours stat computed")
    wait(lambda: (TMP / "data" / "library.json").exists(), 8, "library cache written")
    cache = json.loads((TMP / "data" / "library.json").read_text(encoding="utf8"))
    check(v in cache and cache[v].get("done"), "cache entry for the video")
    check(lib.revision > 0, "library revision bumps for QML bindings")


def QUrlLocal(u):
    from PySide6.QtCore import QUrl
    return QUrl(u).toLocalFile()


@test
def t04_library_filter_search_sort():
    lib = C.parts.library
    vm, mm, sm = lib.videoModel, lib.musicModel, lib.searchModel
    vm.search = "segundo"
    pump(0.1)
    check(vm.count == 1 and vm.get(0)["title"] == "Segundo Video", "video filter by text", str(vm.count))
    vm.search = ""
    pump(0.1)
    check(vm.count == 3, "filter cleared")
    sm.search = "tom"
    pump(0.1)
    check(sm.count == 3, "global search finds the 3 tones", str(sm.count))
    sm.search = "tom 660"
    pump(0.1)
    check(sm.count == 1 and "660" in sm.get(0)["title"], "multi-word search", str(sm.count))
    sm.search = ""
    mm.sortMode = "name"
    pump(0.1)
    titles = [mm.get(i)["title"] for i in range(mm.count)]
    check(titles == sorted(titles, key=str.lower), "sort by name", str(titles))
    vm.sortMode = "duration"
    pump(0.1)
    durs = [vm.get(i)["duration"] for i in range(vm.count)]
    check(durs == sorted(durs, reverse=True), "sort by duration (desc)", str(durs))
    vm.sortMode = "size"
    pump(0.1)
    sizes = [vm.get(i)["size"] for i in range(vm.count)]
    check(sizes == sorted(sizes, reverse=True), "sort by size (desc)", str(sizes))
    vm.sortMode = "recent"
    pump(0.1)
    check(len(vm.paths()) == 3, "paths() helper")
    check(vm.get(99) == {}, "get() out of range returns empty")


@test
def t05_settings_theme_accent_persistence():
    s, th = C.parts.settings, C.parts.theme
    s.theme = "light"
    pump(0.1)
    check(not th.dark and th.bg.name().lower() == "#f1eee9", "light palette applied", th.bg.name())
    s.theme = "dark"
    pump(0.1)
    check(th.dark and th.bg.name().lower() == "#0c0d10", "dark palette applied")
    s.accent = "#3E91FF"
    pump(0.1)
    check(th.accent.name().lower() == "#3e91ff", "accent applied")
    check(th.onAccent.name().lower() == "#ffffff", "readable text on accent")
    s.accent = "#FF7A2F"
    check(len(th.accents) == 8, "8 accent swatches")
    check(th.iconFont in ("Segoe Fluent Icons", "Segoe MDL2 Assets") if sys.platform == "win32"
          else th.iconFont.startswith("FluentSystemIcons") and th.iconSet == "fluent", "icon font resolved", th.iconFont)
    s.save()
    data = json.loads((TMP / "data" / "settings.json").read_text(encoding="utf8"))
    check(data["settings"]["accent"] == "#FF7A2F" and data["settings"]["theme"] == "dark", "settings persisted to disk")
    C.parts.ctl.styleWindow(C.parts.win, True, th.bg)  # DWM call must not raise


@test
def t06_settings_folders_trigger_rescan():
    s, lib = C.parts.settings, C.parts.library
    aux = str(C.fx["tone_long"].parent)
    s.addFolder(Path(aux).as_uri())
    pump(0.2)
    wait(lambda: not lib.scanning and lib.audioCount == 5, 20, "rescan after adding folder")
    check(os.path.normpath(aux) in s.folders, "folder stored normalized")
    s.addFolder(aux)  # duplicate is ignored
    check(s.folders.count(os.path.normpath(aux)) == 1, "no duplicate folder")
    s.removeFolder(os.path.normpath(aux))
    pump(0.2)
    wait(lambda: not lib.scanning and lib.audioCount == 3, 20, "rescan after removing folder")


@test
def t07_play_video_from_ui_function():
    call(win(), "playPaths", [str(C.fx["video"])], 0)
    wait(lambda: eng().state == "playing" and eng()._frames_seen > 5, 15, "video playing with frames")
    check(win().property("playerOpen") is True, "player view opened for video")
    check(eng().videoWidth == 640 and eng().videoHeight == 360, "decoded size", f"{eng().videoWidth}x{eng().videoHeight}")
    check(not eng().isAudio, "video not flagged as audio")
    check(eng().title == "Filme Teste 2024", "title shown", eng().title)
    check(eng().hasMedia and eng().seekable, "hasMedia / seekable")
    t0 = eng().time
    # the clock waits for the audio output to start: a busy machine (WSL's sound server) takes a while
    wait(lambda: eng().time > t0 + 600, 5, f"time advances while playing (from {t0})")
    check(abs(eng().length - 30000) < 600, "length known", str(eng().length))


@test
def t08_pause_resume_seek_skip_framestep():
    e = eng()
    e.togglePlay()
    wait(lambda: e.state == "paused", 5, "paused")
    t = e.time
    pump(0.6)
    check(abs(e.time - t) < 150, "time frozen while paused")
    e.togglePlay()
    wait(lambda: e.state == "playing", 5, "playing again")
    e.seek(15000)
    wait(lambda: abs(e.time - 15000) < 1500, 5, "seek to 15 s")
    e.skip(-10000)
    wait(lambda: abs(e.time - 5000) < 1500, 5, "skip back 10 s")
    e.skip(10000)
    wait(lambda: abs(e.time - 15000) < 1800, 5, "skip forward 10 s")
    e.seek(-500)
    wait(lambda: e.time < 1500, 5, "seek clamps below zero")
    e.seek(10 ** 9)
    pump(0.3)
    check(e.time <= e.length, "seek clamps past the end")
    e.seek(10000)
    pump(0.4)
    e.pause()
    wait(lambda: e.state == "paused", 5, "paused for frame step")
    f0 = e._frames_seen
    e.frameStep()
    wait(lambda: e._frames_seen > f0, 5, "frame step renders a new frame")
    e.play()
    wait(lambda: e.state == "playing", 5, "play()")


@test
def t09_audio_tracks_and_delays():
    e = eng()
    wait(lambda: len(e.audioTracks) >= 3, 10, "audio tracks listed (disable + 2)")
    names = [t["name"] for t in e.audioTracks]
    check(names[0] == "Desativado", "'Disable' translated", str(names))
    second = e.audioTracks[2]["id"]
    e.setAudioTrack(second)
    pump(0.5)
    check(e.audioTrack == second, "audio track switched", f"{e.audioTrack} != {second}")
    e.setAudioDelay(-200)
    check(e.audioDelay == -200, "audio delay", str(e.audioDelay))
    e.setAudioDelay(0)


@test
def t10_external_subtitle_load_select_delay():
    e = eng()
    video_playing_well_before_its_end()   # (run alone, nothing would be playing to add it to)
    before = len(e.subtitleTracks)
    e.addSubtitle(Path(C.fx["srt"]).as_uri())
    wait(lambda: len(e.subtitleTracks) > before, 8, "subtitle track added")
    sub = [t for t in e.subtitleTracks if t["id"] != -1][0]["id"]
    e.setSubtitleTrack(sub)
    pump(0.3)
    check(e.subtitleTrack == sub, "subtitle selected")
    e.setSubtitleDelay(500)
    check(e.subtitleDelay == 500, "subtitle delay", str(e.subtitleDelay))
    e.setSubtitleDelay(0)
    e.setSubtitleTrack(-1)
    pump(0.2)
    check(e.subtitleTrack == -1, "subtitles disabled")
    check(any("Legenda carregada" in m for m in C.messages), "toast for loaded subtitle")


@test
def t11_rate_and_volume_clamping():
    e = eng()
    e.rate = 1.5
    check(abs(e.rate - 1.5) < 1e-6, "rate 1.5")
    e.rate = 10
    check(e.rate == 4.0, "rate clamps to 4x")
    e.rate = 0.01
    check(e.rate == 0.25, "rate clamps to 0.25x")
    e.rate = 1.0
    e.volume = 50
    check(e.volume == 50, "volume 50")
    e.volume = 400
    check(e.volume == 150, "volume clamps to 150")
    e.volume = -3
    check(e.volume == 0, "volume clamps to 0")
    e.volume = 30
    check(C.parts.settings.value("volume") == 30, "volume persisted in settings")
    check(not e.muted, "changing the volume un-mutes (like every player)")
    was_muted = e.muted
    e.toggleMute()
    check(e.muted != was_muted, "mute toggles")
    e.toggleMute()
    check(e.muted == was_muted, "mute toggles back")
    if not e.muted:
        e.toggleMute()


@test
def t12_equalizer():
    e = eng()
    presets = e.eqPresets
    check(len(presets) == 18 and presets[0] == "Plano", "18 presets, translated", str(presets[:3]))
    check(len(e.eqFrequencies) == 10 and e.eqFrequencies[-1] == "16k", "10 bands", str(e.eqFrequencies))
    e.setEqPreset(3)
    check(e.eqEnabled and e.eqPreset == 3, "preset applied and EQ enabled")
    check(any(abs(b) > 0.1 for b in e.eqBands), "preset has non-flat bands", str(e.eqBands))
    e.setEqBand(0, 7.5)
    check(e.eqPreset == -1 and abs(e.eqBands[0] - 7.5) < 0.01, "manual band edit -> custom")
    e.setEqPreamp(4)
    check(abs(e.eqPreamp - 4) < 0.01, "preamp")
    e.setEqEnabled(False)
    check(not e.eqEnabled, "EQ disabled")


@test
def t13_video_adjustments():
    e = eng()
    video_playing_well_before_its_end()
    e.setAdjust("brightness", 1.4)
    e.setAdjust("hue", 90)
    check(abs(e.adjust["brightness"] - 1.4) < 1e-6 and e.adjust["hue"] == 90, "adjust values stored")
    e.setAdjust("nonsense", 3)
    check("nonsense" not in e.adjust, "unknown key ignored")
    f0 = e._frames_seen
    wait(lambda: e._frames_seen > f0 + 3, 5, "video keeps rendering with adjust filter")
    e.resetAdjust()
    check(e.adjust["brightness"] == 1.0 and e.adjust["hue"] == 0.0, "reset")


def video_playing_well_before_its_end():
    """The tests of one process share a 30 s video: by the time a later one runs it can be a second
    from its end, or over, and a test waiting for new pictures (or a pause) then waited on nothing."""
    e = eng()
    if not e.hasMedia or e.isAudio:
        e.openFiles([str(C.fx["video"])])
    if e.state not in ("playing", "paused") or e.length - e.time < 12000:
        e.playAt(max(0, e.currentIndex))
        wait(lambda: e.state == "playing" and e._frames_seen > 0, 8, "the video playing again")
        e.seek(5000)
        wait(lambda: 4000 < e.time < 20000, 5, "back near the start")
    if e.state != "playing":
        e.play()
        wait(lambda: e.state == "playing", 5, "the video playing")


@test
def t14_snapshot():
    e = eng()
    e.snapshot()
    snap = Path(e.lastSnapshot)
    check(snap.exists() and snap.parent == TMP / "snaps", "snapshot written to configured folder", str(snap))
    img = QImage(str(snap))
    check(img.width() == 640 and img.height() == 360, "snapshot has video resolution")


@test
def t15_sleep_timer():
    e = eng()
    e.setSleepTimer(30)
    check(e.sleepMinutes == 30, "sleep timer 30 min", str(e.sleepMinutes))
    e.setSleepTimer(0)
    check(e.sleepMinutes == 0, "sleep timer off")
    video_playing_well_before_its_end()
    e.setSleepTimer(1)
    e._sleep_deadline = time.time() + 0.5  # fast-forward the clock
    wait(lambda: e.state == "paused", 5, "sleep timer pauses playback")
    check(e.sleepMinutes == 0, "sleep timer cleared after firing")
    check(any("Timer de sono" in m for m in C.messages), "sleep toast")


@test
def t16_queue_operations():
    e = eng()
    a, b, c = (str(C.fx[k]) for k in ("tone_a", "tone_b", "tone_c"))
    e.openFiles([a, b, c])
    wait(lambda: e.state == "playing", 8, "queue playing")
    check(len(e.queue) == 3 and e.currentIndex == 0 and e.isAudio, "queue of 3, audio flagged")
    e.next()
    wait(lambda: e.currentIndex == 1, 3, "next")
    e.previous()
    wait(lambda: e.currentIndex == 0, 3, "previous (early in track)")
    e.playAt(2)
    wait(lambda: e.currentIndex == 2, 3, "playAt")
    e.moveItem(2, 0)
    check(e.currentIndex == 0 and e.queue[0]["path"] == c, "move current item to top")
    e.moveItem(1, 2)
    check([q["path"] for q in e.queue] == [c, b, a], "move non-current item", str([Path(q["path"]).name for q in e.queue]))
    e.removeAt(1)
    check([q["path"] for q in e.queue] == [c, a] and e.currentIndex == 0, "remove item")
    e.enqueue([b])
    check(len(e.queue) == 3 and e.queue[-1]["path"] == b, "enqueue appends")
    e.playNext(str(C.fx["tone_b"]))
    check(e.queue[1]["path"] == b and len(e.queue) == 4, "playNext inserts after current")
    e.removeAt(0)
    wait(lambda: e.currentIndex == 0 and e.queue[0]["path"] == b, 3, "removing current plays the next one")
    e.enqueue([str(TMP / "does-not-exist.mp3")])
    check(len(e.queue) == 3, "missing files are ignored")
    e.clearQueue()
    pump(0.2)
    check(not e.hasMedia and e.queue == [] and e.currentIndex == -1, "clear queue")


@test
def t17_autoplay_repeat_shuffle():
    e, s = eng(), C.parts.settings
    a, b = str(C.fx["tone_a"]), str(C.fx["tone_b"])
    e.openFiles([a, b])
    wait(lambda: e.currentIndex == 1 and e.state == "playing", 10, "auto-advance to next item")
    wait(lambda: e.state in ("ended", "stopped"), 10, "stops at end of queue (repeat off)")
    # repeat all
    e.cycleRepeat()
    check(e.repeat == 1, "repeat all")
    e.openFiles([a, b], 1)
    wait(lambda: e.currentIndex == 1 and e.state == "playing", 5)
    wait(lambda: e.currentIndex == 0 and e.state == "playing", 10, "wraps around with repeat all")
    # repeat one
    e.cycleRepeat()
    check(e.repeat == 2, "repeat one")
    e.openFiles([a, b])
    wait(lambda: e.state == "playing" and e.time > 2000, 8)
    wait(lambda: e.state == "playing" and e.time < 1500 and e.currentIndex == 0, 8, "repeat one restarts the same item")
    e.cycleRepeat()
    check(e.repeat == 0, "repeat off again")
    # autoplay disabled
    s.autoplay = False
    e.openFiles([a, b])
    wait(lambda: e.state in ("ended", "stopped"), 10, "stops after first item when autoplay is off")
    check(e.currentIndex == 0, "did not advance")
    s.autoplay = True
    # shuffle
    e.toggleShuffle()
    check(e.shuffle, "shuffle on")
    e.openFiles([a, b, str(C.fx["tone_c"])])
    wait(lambda: e.state == "playing", 5)
    for _ in range(3):
        cur = e.currentIndex
        e.next()
        wait(lambda: e.currentIndex != cur, 3, "shuffle picks a different item")
    e.toggleShuffle()
    check(not e.shuffle, "shuffle off")
    e.togglePlay()  # pause before restart test
    stop_playback()
    e.openFiles([a])
    wait(lambda: e.state in ("ended", "stopped"), 10)
    e.togglePlay()
    wait(lambda: e.state == "playing", 5, "togglePlay restarts an ended queue")
    stop_playback()


@test
def t18_resume_playback_and_history():
    e, s = eng(), C.parts.settings
    p = str(C.fx["tone_long"])
    e.openFiles([p])
    wait(lambda: e.state == "playing" and e.length > 0, 8)
    e.seek(20000)
    wait(lambda: e.time >= 19500, 5)
    e.stop()
    pump(0.2)
    pos = s.resume_position(p)
    check(18000 < pos < 23000, "resume position saved on stop", str(pos))
    C.messages.clear()
    e.openFiles([p])
    wait(lambda: e.state == "playing" and e.time > 0, 8)
    check(e.time < 5000 and not any("Continuando" in m for m in C.messages),
          "a short song starts from the top instead of resuming", str(e.time))
    e.seek(20000)
    wait(lambda: e.time >= 19500, 5)
    e.stop()
    pump(0.2)
    e.audio_resume_min = 0   # treat the tone as long audio (podcast/audiobook)
    e.openFiles([p])
    wait(lambda: e.state == "playing" and e.time > 0, 8)
    check(e.time >= 18000, "playback resumes where it stopped", str(e.time))
    check(any("Continuando" in m for m in C.messages), "resume toast")
    e.stop()
    s.resume = False
    e.openFiles([p])
    wait(lambda: e.state == "playing" and e.time > 0, 8)
    check(e.time < 5000, "resume can be disabled", str(e.time))
    s.resume = True
    e.audio_resume_min = 20 * 60_000
    e.seek(39000)
    wait(lambda: e.state in ("ended", "stopped"), 10, "finish long tone")
    # (the state can read "ended" from a poll a moment before the end event itself is handled)
    wait(lambda: s.resume_position(p) == 0, 3, "finished media resets resume point")
    hist = [h["path"] for h in s.history]
    check(p in hist and hist[0] == p, "history ordered newest first")
    row = s._store.get(p)
    check(row and row["done"] and row["plays"] >= 4, "the end marks it watched, and every play is counted", str(row))
    # the History page: the row is there, found by the search, and goes with its remove button
    win().setProperty("playerOpen", False)
    win().setProperty("page", 6)
    page = None
    def built():
        nonlocal page
        try:
            page = C.parts.find("historyPage")
            return True
        except LookupError:
            return False
    wait(built, 5, "history page built")
    hm = s.historyAll
    wait(lambda: hm.rowCount() > 0, 3, "history page lists what was played")
    first = hm.data(hm.index(0), hm.ROLE)
    check(first["path"] == p and first["done"], "newest first, marked watched", str(first))
    hm.query = Path(p).stem.upper()
    check(hm.count >= 1 and all(Path(p).stem.lower() in hm.data(hm.index(i), hm.ROLE)["path"].lower() for i in range(hm.rowCount())),
          "the search finds it, whatever the case", f"{hm.count}")
    hm.query = "zz-nothing-like-this-zz"
    check(hm.count == 0 and hm.rowCount() == 0, "and finds nothing for a made-up word")
    hm.query = ""
    # the search box itself (typed text reaches the list after its short pause)
    box = find_under(page, "historySearch")
    box.setProperty("text", Path(p).stem.upper())
    wait(lambda: hm.query == Path(p).stem.upper() and hm.count >= 1, 2, "the search box filters the list")
    box.setProperty("text", "")
    wait(lambda: hm.query == "", 2, "and an empty box shows everything again")
    pump(0.3)
    row0 = find_under(page, "historyRow0")
    menu = C.parts.find("mediaMenu")
    click(C.parts, find_under(row0, "historyMore"))
    wait(lambda: menu.property("visible") is True, 2, "the row's more button opens the file menu")
    check(menu.property("path") == p, "for that file", str(menu.property("path")))
    call(menu, "close")
    pump(0.2)
    rm = find_under(row0, "historyRemove")
    click(C.parts, rm)
    wait(lambda: s._store.get(p) is None, 2, "the remove button takes it out of the database")
    s.removeHistory(p)
    check(p not in [h["path"] for h in s.history], "remove from history")
    # clear everything: the first click only asks, the second one clears
    s.add_history(p, "again")
    clear = find_under(page, "historyClear")
    pump(0.2)
    click(C.parts, clear)
    pump(0.2)
    check(s._store.count() > 0 and page.property("confirmClear") is True, "one click on clear only asks")
    click(C.parts, clear)
    wait(lambda: s._store.count() == 0 and hm.rowCount() == 0, 2, "the second click clears the history")
    win().setProperty("page", 0)
    stop_playback()


@test
def t19_playlists_and_folder_expansion():
    ctl, e = C.parts.ctl, eng()
    a, b, c = (str(C.fx[k]) for k in ("tone_a", "tone_b", "tone_c"))
    norm = lambda xs: [os.path.normcase(os.path.normpath(x)) for x in xs]  # noqa: E731
    check(norm(ctl.expand([str(C.fx["m3u"])])) == norm([a, b]), "M3U (relative + absolute paths)")
    check(norm(ctl.expand([str(C.fx["pls"])])) == norm([a, b]), "PLS ordered by FileN")
    check(norm(ctl.expand([str(C.fx["xspf"])])) == norm([c, a]), "XSPF with file:// URIs")
    check(ctl.expand([str(C.fx["hls"])]) == [str(C.fx["hls"])], "HLS manifest stays a stream")
    folder = ctl.expand([Path(C.fx["music_dir"]).as_uri()])
    check(len(folder) == 3, "folder expanded to its media files", str(folder))
    check(ctl.isSubtitle(Path(C.fx["srt"]).as_uri()) and not ctl.isSubtitle(a), "isSubtitle")
    check(ctl.isMedia(a) and ctl.isMedia(str(C.fx["music_dir"])) and not ctl.isMedia(str(C.fx["srt"])), "isMedia")
    e.openFiles([str(C.fx["pls"])])
    wait(lambda: len(e.queue) == 2 and e.state == "playing", 8, "engine opens playlist files directly")
    stop_playback()


@test
def t20_network_stream_http():
    e = eng()
    url = f"http://127.0.0.1:{C.http_port}/Filmes/Segundo%20Video.mkv"
    e.openUrl(url)
    wait(lambda: e.state == "playing" and e._frames_seen > 5, 15, "HTTP stream playing with video")
    check(e.queue[0]["isUrl"] and e.currentPath == url, "queued as URL")
    check(e.title, "stream has a title", e.title)
    e.snapshot()
    check(Path(e.lastSnapshot).name.startswith("stream_"), "snapshot of a stream gets a safe name", e.lastSnapshot)
    stop_playback()


@test
def t21_errors_and_bad_input():
    e = eng()
    C.messages.clear()
    e.openFiles([str(C.fx["corrupt"])])
    wait(lambda: e.state in ("error", "ended", "stopped"), 15, "corrupt file fails gracefully")
    check(e._frames_seen == 0, "no frames from a corrupt file")
    e.togglePlay()  # must not crash
    pump(1.0)
    # a broken item inside a queue is skipped automatically
    e.openFiles([str(C.fx["corrupt"]), str(C.fx["tone_a"])])
    wait(lambda: e.currentIndex == 1 and e.state == "playing", 15, "broken item skipped, next one plays")
    stop_playback()
    e.openFiles([str(C.fx["corrupt"])])
    wait(lambda: e.state in ("error", "ended", "stopped"), 15)
    e.openFiles([str(TMP / "missing.mkv")])
    check(e.currentPath == str(C.fx["corrupt"]) or not e.hasMedia, "missing file does not replace the queue")
    e.openFiles([])
    e.openUrl("")
    e.playAt(99)
    e.removeAt(99)
    e.moveItem(5, 9)
    e.setEqBand(0, 0)
    stop_playback()
    check(not main.QT_MESSAGES, "no Qt warnings so far", "; ".join(main.QT_MESSAGES[:5]))


@test
def t22_sidebar_navigation_with_mouse():
    win().setProperty("playerOpen", False)
    pump(0.6)
    for i in [1, 2, 3, 6, 4, 5, 0]:
        click(C.parts, f"nav{i}")
        wait(lambda: win().property("page") == i, 2, f"page {i} after clicking nav{i}")
        pump(0.35)
        img = C.parts.win.grabWindow()
        check(not img.isNull(), f"page {i} renders")
        img.save(str(TMP / f"page_{i}.png"))
    click(C.parts, "navOpen")  # opens a native file dialog; close it
    pump(0.5)
    dlg = None
    for w in QGuiApplication.topLevelWindows():
        if w is not C.parts.win and w.isVisible() and w.title() == "Abrir mídia":
            dlg = w
    if dlg is not None:
        dlg.close()
    pump(0.3)
    check(not main.QT_MESSAGES, "no Qt warnings while navigating", "; ".join(main.QT_MESSAGES[:5]))


@test
def t23_home_search_typing():
    win().setProperty("page", 0)
    pump(0.4)
    field = C.parts.find("homeSearch")
    click(C.parts, field)
    type_text(C.parts, "tom")
    pump(0.3)
    check(C.parts.library.searchModel.search == "tom", "typing in the home search filters", C.parts.library.searchModel.search)
    check(C.parts.library.searchModel.count == 3, "search results")
    for _ in range(3):
        key(C.parts, Qt.Key.Key_Backspace)
    pump(0.2)
    check(C.parts.library.searchModel.search == "", "search cleared")


@test
def t24_context_menu_actions():
    menu = C.parts.find("mediaMenu")
    p = str(C.fx["tone_a"])
    call(menu, "openAt", p, 300, 300)
    pump(0.2)
    check(menu.property("visible") is True and menu.property("path") == p, "menu opens for a path")
    call(menu, "close")
    check(menu.property("visible") is False, "menu closes")
    # each page's own "menu" signal reaches the app's menu (a page signal named like the menu once
    # shadowed it: the History page's right click did nothing)
    for page_no, name in ((0, "homePage"), (1, "videosPage"), (2, "musicPage"), (6, "historyPage")):
        win().setProperty("page", page_no)
        def built(n=name):
            try:
                return C.parts.find(n)
            except LookupError:
                return None
        wait(built, 5, f"{name} built")
        pg = built()
        sig = "openMenu" if name == "historyPage" else "menu"
        QMetaObject.invokeMethod(pg, sig, Qt.ConnectionType.DirectConnection,
                                 Q_ARG(str, p), Q_ARG(float, 300.0), Q_ARG(float, 300.0))
        pump(0.2)
        check(menu.property("visible") is True and menu.property("path") == p, f"{name}: its menu signal opens the menu")
        call(menu, "close")
        pump(0.1)
    win().setProperty("page", 0)
    e = eng()
    call(win(), "handleMenu", "play", p)
    wait(lambda: e.currentPath == p and e.state == "playing", 5, "menu → play")
    call(win(), "handleMenu", "queue", str(C.fx["tone_b"]))
    check(len(e.queue) == 2, "menu → add to queue")
    call(win(), "handleMenu", "next", str(C.fx["tone_c"]))
    check(e.queue[1]["path"] == str(C.fx["tone_c"]), "menu → play next")
    check(win().property("playerOpen") is False, "audio keeps the library view (mini player)")
    mini = C.parts.find("miniPlayer")
    wait(lambda: mini.property("visible") is True, 3, "mini player visible while audio plays")
    stop_playback()


@test
def t25_drop_logic():
    e = eng()
    r = None
    ret = Q_RETURN_ARG("QVariant")
    QMetaObject.invokeMethod(win(), "handleDrop", Qt.ConnectionType.DirectConnection, ret,
                             Q_ARG("QVariant", [Path(C.fx["films_dir"]).as_uri()]))
    wait(lambda: e.state == "playing" and len(e.queue) >= 2, 8, "dropping a folder plays its media")
    check(win().property("playerOpen") is True, "video drop opens the player")
    before = len(e.subtitleTracks)
    QMetaObject.invokeMethod(win(), "handleDrop", Qt.ConnectionType.DirectConnection, ret,
                             Q_ARG("QVariant", [Path(C.fx["srt"]).as_uri()]))
    wait(lambda: len(e.subtitleTracks) > before, 8, "dropping a .srt loads it as subtitle")
    C.messages.clear()
    QMetaObject.invokeMethod(win(), "handleDrop", Qt.ConnectionType.DirectConnection, ret,
                             Q_ARG("QVariant", [Path(C.fx["tone_long"].parent / "frame.png").as_uri()]))
    pump(0.2)
    toast = C.parts.find("toast")
    check(toast.property("text") == "Nenhuma mídia reconhecida", "unsupported drop shows a toast", str(toast.property("text")))
    del r


@test
def t26_player_view_panels_and_controls():
    e, pv = eng(), C.parts.find("playerView")
    if e.state != "playing":
        e.openFiles([str(C.fx["video"])])
        wait(lambda: e.state == "playing", 8)
    win().setProperty("playerOpen", True)
    wait(lambda: abs(pv.property("y")) < 0.5, 8, "player slid in")
    pump(0.3)
    for name in ["tracks", "speed", "eq", "adjust", "sleep"]:
        call(pv, "togglePanel", name)
        pop = C.parts.find("popover")
        # fade animations advance with frames: under Xvfb's CPU rendering on a busy machine those come slowly
        wait(lambda: pop.property("opacity") > 0.95, 5, f"{name} panel visible")
        pump(0.25)
        img = C.parts.win.grabWindow()
        img.save(str(TMP / f"panel_{name}.png"))
        check(not img.isNull(), f"{name} panel renders")
        call(pv, "togglePanel", name)
        wait(lambda: pop.property("opacity") < 0.05, 5, f"{name} panel hides")
    pv.setProperty("queueOpen", True)
    qp = C.parts.find("queuePanel")
    wait(lambda: qp.property("visible") is True, 3, "up-next panel slides in")
    pump(0.4)
    C.parts.win.grabWindow().save(str(TMP / "panel_queue.png"))
    pv.setProperty("queueOpen", False)
    fill0 = pv.property("fillMode")
    pv.setProperty("fillMode", 2)
    check(pv.property("fillMode") == 2, "fill mode can change")
    pv.setProperty("fillMode", fill0)
    check(not main.QT_MESSAGES, "no Qt warnings in player panels", "; ".join(main.QT_MESSAGES[:5]))


@test
def t27_controls_autohide_and_mouse():
    e, pv = eng(), C.parts.find("playerView")
    if e.state != "playing":
        e.openFiles([str(C.fx["video"])])
        wait(lambda: e.state == "playing", 8)
    win().setProperty("playerOpen", True)
    # the sheet slides up; without a GPU (CI, WSL) the animation can take a few seconds or stop a
    # fraction of a pixel short
    wait(lambda: abs(pv.property("y")) < 0.5, 8, "player visible")
    # the pointer rests on the picture (an earlier test may have left it over the control bar,
    # which rightly keeps the controls up)
    move_mouse(C.parts, QPoint(C.parts.win.width() // 2, C.parts.win.height() // 3))
    pump(0.2)
    call(pv, "poke")
    check(pv.property("controlsVisible") is True, "controls visible after activity")
    wait(lambda: pv.property("controlsVisible") is False, 6, "controls auto-hide while playing")
    # move while the fade-out is still running (regression: used to be ignored)
    check(C.parts.find("chrome").property("opacity") > 0.5, "move happens during the fade-out")
    QTest.mouseMove(C.parts.win, QPoint(400, 300))
    pump(0.1)
    move_mouse(C.parts, QPoint(420, 320))
    wait(lambda: pv.property("controlsVisible") is True, 2, "mouse move reveals controls")
    # how long they wait: about 2 s with the mouse resting on the picture...
    t0 = time.perf_counter()
    wait(lambda: pv.property("controlsVisible") is False, 6, "hidden again")
    idle = time.perf_counter() - t0
    check(1.6 < idle < 3.0, "the controls go about 2 s after the mouse stops", f"{idle:.2f} s")
    # ...and half a second once the mouse has left the window
    move_mouse(C.parts, QPoint(420, 300))
    wait(lambda: pv.property("controlsVisible") is True, 2, "mouse move reveals controls")
    t0 = time.perf_counter()
    QCoreApplication.sendEvent(C.parts.win, QEvent(QEvent.Type.Leave))
    wait(lambda: pv.property("controlsVisible") is False, 3, "hidden when the mouse leaves")
    gone = time.perf_counter() - t0
    check(gone < 1.1, "the controls go soon after the mouse leaves the window", f"{gone:.2f} s")
    move_mouse(C.parts, QPoint(440, 320))
    wait(lambda: pv.property("controlsVisible") is True, 2, "back in: controls again")
    # big play button
    click(C.parts, "bigPlay")
    wait(lambda: e.state == "paused", 3, "big play button pauses")
    click(C.parts, "bigPlay")
    wait(lambda: e.state == "playing", 3, "big play button resumes")
    # seek bar click at ~75 %
    seek = C.parts.find("seekBar")
    p = seek.mapToScene(QPointF(seek.width() * 0.75, seek.height() / 2))
    click(C.parts, seek, at=QPoint(int(p.x()), int(p.y())))
    wait(lambda: abs(e.time - e.length * 0.75) < 2500, 4, "clicking the seek bar seeks to ~75 %")
    # single click on video toggles play (after double-click window)
    click(C.parts, pv, at=QPoint(700, 300))
    wait(lambda: e.state == "paused", 3, "click on video pauses")
    click(C.parts, pv, at=QPoint(700, 300))
    wait(lambda: e.state == "playing", 3, "click on video resumes")


@test
def t28_fullscreen_toggle():
    w = C.parts.win
    call(win(), "toggleFullscreen")
    wait(lambda: w.visibility() == QWindow.Visibility.FullScreen, 4, "fullscreen")
    check(win().property("fullscreen") is True, "fullscreen flag")
    pump(0.5)
    w.grabWindow().save(str(TMP / "fullscreen.png"))
    call(win(), "toggleFullscreen")
    wait(lambda: w.visibility() != QWindow.Visibility.FullScreen, 4, "back to windowed")


@test
def t29_keyboard_shortcuts():
    e, w = eng(), C.parts.win
    w.requestActivate()
    wait(lambda: QGuiApplication.focusWindow() is w, 5, "window focused for shortcuts")
    if not e.queue:                    # run on its own (tests/e2e_parallel.py): its own video, in the player
        e.openFiles([str(C.fx["video"])])
        w.setProperty("playerOpen", True)
        pv = C.parts.find("playerView")
        wait(lambda: abs(pv.property("y")) < 0.5, 8, "player visible")
    if e.state != "playing":
        e.play()
        wait(lambda: e.state == "playing", 8)
    key(C.parts, Qt.Key.Key_Space)
    wait(lambda: e.state == "paused", 3, "Space pauses")
    key(C.parts, Qt.Key.Key_Space)
    wait(lambda: e.state == "playing", 3, "Space plays")
    e.seek(5000)
    pump(0.3)
    t = e.time
    key(C.parts, Qt.Key.Key_Right)
    wait(lambda: e.time > t + 8000, 3, "→ skips +10 s")
    key(C.parts, Qt.Key.Key_Left)
    wait(lambda: e.time < t + 6000, 3, "← skips -10 s")
    v = e.volume
    key(C.parts, Qt.Key.Key_Up)
    check(e.volume == min(150, v + 5), "↑ volume +5")
    key(C.parts, Qt.Key.Key_Down)
    check(e.volume == v, "↓ volume -5")
    m = e.muted
    key(C.parts, Qt.Key.Key_M)
    check(e.muted != m, "M toggles mute")
    key(C.parts, Qt.Key.Key_M)
    key(C.parts, Qt.Key.Key_BracketRight)
    check(abs(e.rate - 1.25) < 1e-6, "] speeds up", str(e.rate))
    key(C.parts, Qt.Key.Key_BracketLeft)
    check(abs(e.rate - 1.0) < 1e-6, "[ slows down")
    key(C.parts, Qt.Key.Key_BracketRight)
    key(C.parts, Qt.Key.Key_Equal)
    check(e.rate == 1.0, "= resets speed")
    n = len(list((TMP / "snaps").glob("*.png")))
    key(C.parts, Qt.Key.Key_S)
    check(len(list((TMP / "snaps").glob("*.png"))) == n + 1, "S takes a snapshot")
    key(C.parts, Qt.Key.Key_F)
    wait(lambda: w.visibility() == QWindow.Visibility.FullScreen, 3, "F enters fullscreen")
    key(C.parts, Qt.Key.Key_Escape)
    wait(lambda: w.visibility() != QWindow.Visibility.FullScreen, 3, "Esc leaves fullscreen")
    win().setProperty("playerOpen", True)
    pump(0.5)
    key(C.parts, Qt.Key.Key_Escape)
    wait(lambda: win().property("playerOpen") is False, 3, "Esc closes the player view")
    e.openFiles([str(C.fx["tone_a"]), str(C.fx["tone_b"])])
    wait(lambda: e.state == "playing", 5)
    key(C.parts, Qt.Key.Key_N)
    wait(lambda: e.currentIndex == 1, 3, "N → next")
    key(C.parts, Qt.Key.Key_P)
    wait(lambda: e.currentIndex == 0, 3, "P → previous")
    key(C.parts, Qt.Key.Key_L, Qt.KeyboardModifier.ControlModifier)
    wait(lambda: win().property("page") == 4, 3, "Ctrl+L opens Streams")
    key(C.parts, Qt.Key.Key_Comma, Qt.KeyboardModifier.ControlModifier)
    wait(lambda: win().property("page") == 5, 3, "Ctrl+, opens Settings")
    stop_playback()


@test
def t30_url_field_typing_plays_stream():
    e = eng()
    win().setProperty("page", 4)
    pump(0.5)
    field = C.parts.find("urlField")
    click(C.parts, field)
    type_text(C.parts, f"http://127.0.0.1:{C.http_port}/Filmes/Segundo%20Video.mkv")
    key(C.parts, Qt.Key.Key_Return)
    wait(lambda: e.state == "playing" and e._frames_seen > 3, 15, "URL typed in the Streams page plays")
    check(win().property("playerOpen") is True, "player opens for streams")
    stop_playback()
    win().setProperty("playerOpen", False)


@test
def t31_light_theme_renders_everywhere():
    s = C.parts.settings
    s.theme = "light"
    s.accent = "#22C3A6"
    pump(0.3)
    for i in range(6):
        win().setProperty("page", i)
        pump(0.8)
        check(win().property("page") == i, f"page {i} active in light theme", str(win().property("page")))
        check(C.parts.find("sidebar").property("current") == i, "sidebar highlight follows the page")
        C.parts.win.grabWindow().save(str(TMP / f"light_page_{i}.png"))
    s.theme = "dark"
    s.accent = "#FF7A2F"
    win().setProperty("page", 0)
    pump(0.3)
    check(not main.QT_MESSAGES, "no Qt warnings with the light theme", "; ".join(main.QT_MESSAGES[:5]))


def find_under(root, name):
    stack = [root]
    while stack:
        it = stack.pop()
        for c in it.childItems():
            if c.objectName() == name:
                return c
            stack.append(c)
    raise Fail(f"'{name}' not found under {root.objectName() or root}")


def reveal_setting(item):
    """Ajustes shows one tab at a time: open the tab that holds `item` (no-op elsewhere)."""
    if item.isVisible():
        return
    p = item.parentItem()
    while p is not None and p.objectName() != "settingsPage":
        p = p.parentItem()
    if p is not None:
        call(p, "reveal", item)
        pump(0.2)


def scroll_into_view(item):
    """Scroll the nearest Flickable ancestor so `item` is on screen."""
    reveal_setting(item)
    w = C.parts.win
    flick = item.parentItem()
    while flick is not None and flick.property("contentY") is None:
        flick = flick.parentItem()
    if flick is None:
        return
    top = item.mapToScene(QPointF(0, 0)).y()
    if top < 80 or top + item.height() > w.height() - 120:
        # within the page's bounds: past its end the Flickable glides back while the click lands
        end = max(0.0, (flick.property("contentHeight") or 0) - flick.height())
        flick.setProperty("contentY", min(end, max(0.0, flick.property("contentY") + top - w.height() / 3)))
        pump(0.15)


def _until_still(item, limit=1.5):
    """Wait (up to `limit` s) for an item to stop moving on screen, as a person sees it settle
    before clicking. A panel that grows around a new row (the tools panel's bookmark list) moved
    the row while the click went out; without a GPU (WSL) it hit the A-B button instead."""
    def where():
        p = item.mapToScene(QPointF(item.width() / 2, item.height() / 2))
        return round(p.x()), round(p.y()), round(item.width()), round(item.height())
    last, t_end = where(), time.time() + limit
    while time.time() < t_end:
        pump(0.04)
        now = where()
        if now == last:
            return
        last = now


def ui_click(parent_or_name, name=None, double=False, frac=None):
    """Click a named control (optionally searched under a parent), scrolling to it first."""
    if name is None:
        item = C.parts.find(parent_or_name)
    else:
        parent = C.parts.find(parent_or_name) if isinstance(parent_or_name, str) else parent_or_name
        item = find_under(parent, name)
    scroll_into_view(item)
    _until_still(item)
    at = None
    if frac is not None:
        fx, fy = frac
        p = item.mapToScene(QPointF(item.width() * fx, item.height() * fy))
        at = QPoint(int(p.x()), int(p.y()))
    click(C.parts, item, double=double, at=at)
    return item


def subtitle_on(loaded_before: int) -> bool:
    """A subtitle file was taken: the app said so, it is a track, and it is the one on. (Counting
    tracks is not enough: a file this video already had is remembered and is not added twice.)"""
    e = eng()
    return (loaded_count() > loaded_before and len(e.subtitleTracks) >= 2
            and e.subtitleTrack not in (-1, 0))


def loaded_count() -> int:
    return sum(1 for m in C.messages if "Legenda carregada" in m)


def open_player_with(paths, index=0):
    e = eng()
    e.openFiles([str(p) for p in paths], index)
    wait(lambda: e.state == "playing" and (e.isAudio or e._frames_seen > 2), 10, "media playing")
    win().setProperty("playerOpen", True)
    pv = C.parts.find("playerView")
    # the sheet slides up; without a GPU (CI, WSL) the animation can take a few seconds or stop a
    # fraction of a pixel short
    wait(lambda: abs(pv.property("y")) < 0.5, 8, "player visible")
    call(pv, "poke")
    pump(0.3)
    return pv


@test
def t33_player_controls_by_mouse():
    e = eng()
    pv = open_player_with([C.fx["video"], C.fx["video2"]])
    poke = lambda: call(pv, "poke")  # noqa: E731  keep controls up between clicks
    e.seek(5000)
    pump(0.4)
    t = e.time
    poke()      # the hand on its way to the button (opening may have taken the 2 s the controls wait)
    ui_click("pvSkipFwd"); poke()
    wait(lambda: e.time > t + 8000, 3, "skip-forward button")
    ui_click("pvSkipBack"); poke()
    wait(lambda: e.time < t + 6000, 3, "skip-back button")
    lab = ui_click("pvTimeLabel"); poke()
    check(lab.property("text").startswith("−"), "time label toggles to remaining", lab.property("text"))
    ui_click("pvTimeLabel"); poke()
    n = len(list((TMP / "snaps").glob("*.png")))
    ui_click("pvSnapshot"); poke()
    check(len(list((TMP / "snaps").glob("*.png"))) == n + 1, "snapshot button")
    modes = []
    for _ in range(3):
        ui_click("pvAspect"); poke()
        modes.append(pv.property("fillMode"))
    check(len(set(modes)) == 3, "aspect button cycles 3 fill modes", str(modes))
    check(C.parts.find("pvReveal").property("enabled") is True, "reveal-in-Explorer enabled for local files")
    m = e.muted
    ui_click("pvMute"); poke()
    check(e.muted != m, "mute button")
    ui_click("pvMute"); poke()
    ui_click("pvVolume", frac=(1 / 3, 0.5)); poke()
    check(35 <= e.volume <= 65, "volume slider click ~50 %", str(e.volume))
    e.toggleMute() if not e.muted else None
    ui_click("pvShuffle"); poke()
    check(e.shuffle, "shuffle button on")
    ui_click("pvShuffle"); poke()
    check(not e.shuffle, "shuffle button off")
    reps = []
    for _ in range(3):
        ui_click("pvRepeat"); poke()
        reps.append(e.repeat)
    check(reps == [1, 2, 0], "repeat button cycles", str(reps))
    # tracks panel
    def tracks_state():
        return (f"subs {e.subtitleTracks} chosen {e.subtitleTrack} wanted {e._spu_wanted} "
                f"libVLC spu {e._mp.video_get_spu()} {e._mp.video_get_spu_description()} state {e.state} "
                f"hw {bool(e._hw_item)} sw {len(e._sw_paths)} polled {e._tracks_polled}")

    def wait_tracks(cond, what):
        try:
            wait(cond, 8, what)
        except Fail:
            raise Fail(f"timeout waiting for {what} — {tracks_state()}")
    e.addSubtitle(Path(C.fx["srt"]).as_uri())
    wait_tracks(lambda: len(e.subtitleTracks) >= 2, "subtitle loaded")
    ui_click("pvTracks"); poke()
    check(pv.property("panel") == "tracks", "tracks panel opens")
    pop = C.parts.find("popover")
    wait(lambda: pop.property("opacity") > 0.95, 2)
    # a track change goes through libVLC, and a subtitle reopens the item in software decoding: an
    # open, so the time an open is given (open_player_with: 10 s). The Linux package's run shares
    # the CPU with the Windows release tests, and 3 s ran out there.
    ui_click(pop, "atrack_2"); poke()
    wait_tracks(lambda: e.audioTrack == e.audioTracks[2]["id"], "audio track chosen by click")
    ui_click(pop, "strack_1"); poke()
    wait_tracks(lambda: e.subtitleTrack == e.subtitleTracks[1]["id"], "subtitle chosen by click")
    ui_click(pop, "strack_0"); poke()
    wait_tracks(lambda: e.subtitleTrack == -1, "subtitles off by click")
    ui_click("pvTracks"); poke()
    check(pv.property("panel") == "", "tracks panel closes")
    # speed panel
    ui_click("pvSpeed"); poke()
    wait(lambda: pop.property("opacity") > 0.95, 2)
    ui_click(pop, "speed_1.5"); poke()
    check(abs(e.rate - 1.5) < 1e-6, "speed chip", str(e.rate))
    ui_click(pop, "speed_1"); poke()
    check(e.rate == 1.0, "speed back to 1x")
    # equalizer panel
    ui_click("pvEq"); poke()
    wait(lambda: pop.property("opacity") > 0.95, 2)
    ui_click(pop, "eqp_2"); poke()
    check(e.eqPreset == 2 and e.eqEnabled, "EQ preset chip")
    ui_click(pop, "eqband_0", frac=(0.5, 0.08)); poke()
    check(e.eqBands[0] > 12 and e.eqPreset == -1, "EQ band slider click", str(e.eqBands[0]))
    ui_click(pop, "eqToggle"); poke()
    check(not e.eqEnabled, "EQ toggle off")
    # adjust panel
    ui_click("pvAdjust"); poke()
    wait(lambda: pop.property("opacity") > 0.95, 2)
    ui_click(pop, "adj_brightness", frac=(0.75, 0.5)); poke()
    check(1.3 < e.adjust["brightness"] < 1.7, "brightness slider click", str(e.adjust["brightness"]))
    ui_click(pop, "adjReset"); poke()
    check(e.adjust["brightness"] == 1.0, "adjust reset chip")
    ui_click(pop, "seg_2"); poke()
    check(pv.property("fillMode") == 2, "fill mode segmented")
    ui_click(pop, "seg_1"); poke()
    hdrout = C.parts.qml.rootContext().contextProperty("hdrout")
    hdr_screen = bool(hdrout.property("screenInfo").get("hdr"))
    tog = find_under(pop, "adjHdrToggle")
    check(tog is not None and tog.isVisible() == hdr_screen, "real-HDR switch in the Imagem panel only on an HDR screen",
          f"visible={tog is not None and tog.isVisible()} hdr screen={hdr_screen}")
    if hdr_screen:
        was = C.parts.settings.hdrOutput
        ui_click(pop, "adjHdrToggle"); poke()
        check(C.parts.settings.hdrOutput != was, "the panel's real-HDR switch changes the setting", C.parts.settings.hdrOutput)
        C.parts.settings.hdrOutput = was
        pump(1.5); poke()
    badge = C.parts.find("pvHdrBadge")
    check(badge is not None and not badge.isVisible(), "no HDR badge on an SDR video")
    # picture panel (Realces): presets, switches that remember their strength, G / V / Shift+V
    s = C.parts.settings
    keep = (s.smoothMotion, s.lightBoost, s.detailBoost)
    ui_click(pop, "adjOpenPicture"); poke()
    wait(lambda: find_under(pop, "pictureMotionSeg") is not None and find_under(pop, "pictureMotionSeg").isVisible(), 2,
         "the adjust panel's chip opens the picture panel")
    ui_click(pop, "preset_1"); poke()        # Filme
    check((s.smoothMotion, s.lightBoost, s.detailBoost) == ("60", 15, 25), "preset chip sets motion and boosts",
          str((s.smoothMotion, s.lightBoost, s.detailBoost)))
    check(pv.property("pictureLabel").endswith("p"), "the picture button names the output rate (60p)",
          pv.property("pictureLabel"))
    ui_click(find_under(pop, "pictureMotionSeg"), "seg_2x"); poke()
    check(s.smoothMotion == "2x" and s.value("smoothMotionLast") == "2x", "2x from the picture panel", s.smoothMotion)
    check(C.parts.find("videoPipeline").property("doubleRate") is True, "2x reaches the video pipeline")
    key(C.parts, Qt.Key.Key_V)
    check(s.smoothMotion == "off", "V turns smooth motion off", s.smoothMotion)
    key(C.parts, Qt.Key.Key_V)
    check(s.smoothMotion == "2x", "V turns it back on at the strength it had", s.smoothMotion)
    before = pv.property("presetIndex")
    key(C.parts, Qt.Key.Key_V, Qt.KeyboardModifier.ShiftModifier)
    check(pv.property("presetIndex") == (before + 1) % pv.property("allPresets").property("length").toInt(), "Shift+V moves to the next preset",
          f"{before} -> {pv.property('presetIndex')}")
    s.detailBoost = 33                       # values no preset has
    poke()
    ui_click(pop, "presetSave"); poke()
    n = len(s.value("picturePresets") or [])
    check(n == 1 and pv.property("presetIndex") >= 4, "save keeps the current picture as a preset", f"{n} idx={pv.property('presetIndex')} all={pv.property('allPresets').property('length').toInt()} saved={s.value('picturePresets')} now={(s.smoothMotion, s.lightBoost, s.detailBoost)}")
    import json as _json
    saved = s.value("picturePresets")
    check(isinstance(saved, list) and _json.dumps(saved) and saved[0]["motion"] == s.smoothMotion,
          "the saved preset is plain data settings.json can hold", repr(saved)[:120])
    ui_click(pop, "presetRemove"); poke()
    check(len(s.value("picturePresets") or []) == 0, "remove deletes the user's preset")
    key(C.parts, Qt.Key.Key_G)
    wait(lambda: pop.property("opacity") < 0.05, 2, "G closes the picture panel")
    key(C.parts, Qt.Key.Key_G)
    wait(lambda: pop.property("opacity") > 0.95, 2, "G opens the picture panel")
    key(C.parts, Qt.Key.Key_G)
    wait(lambda: pop.property("opacity") < 0.05, 2, "G closes it again")
    poke()
    ui_click("pvPicture"); poke()
    wait(lambda: pop.property("opacity") > 0.95 and find_under(pop, "pictureMotionSeg") is not None, 2,
         "the Realces button opens the picture panel")
    ui_click("pvPicture"); poke()
    s.smoothMotion, s.lightBoost, s.detailBoost = keep
    s.setValue("picturePresets", [])
    poke()
    # sleep panel
    ui_click("pvSleep"); poke()
    wait(lambda: pop.property("opacity") > 0.95, 2)
    ui_click(pop, "sleep_15"); poke()
    check(e.sleepMinutes == 15, "sleep chip 15 min")
    ui_click(pop, "sleepOff"); poke()
    check(e.sleepMinutes == 0, "sleep off chip")
    ui_click("pvSleep"); poke()
    # up next panel
    ui_click("pvQueue"); poke()
    qp = C.parts.find("queuePanel")
    wait(lambda: qp.property("x") < pv.property("width") - 100, 3, "queue panel open")
    pump(0.4)
    ui_click(qp, "qitem_1"); poke()
    wait(lambda: e.currentIndex == 1, 4, "click item in up-next panel")
    ui_click("pvQueue"); poke()
    ui_click("pvPrev"); poke()
    wait(lambda: e.currentIndex == 0, 4, "previous button")
    ui_click("pvNext"); poke()
    wait(lambda: e.currentIndex == 1, 4, "next button")
    ui_click("pvFullscreen"); poke()
    wait(lambda: C.parts.win.visibility() == QWindow.Visibility.FullScreen, 3, "fullscreen button")
    pump(0.4); poke()
    ui_click("pvFullscreen"); poke()
    wait(lambda: C.parts.win.visibility() != QWindow.Visibility.FullScreen, 3, "exit fullscreen button")
    pump(0.4); poke()
    ui_click("pvMinimize")
    wait(lambda: win().property("playerOpen") is False, 3, "minimize button")
    stop_playback()


@test
def t34_mini_player_by_mouse():
    e = eng()
    win().setProperty("playerOpen", False)
    win().setProperty("page", 2)
    e.openFiles([str(C.fx[k]) for k in ("tone_a", "tone_b", "tone_c")])
    wait(lambda: e.state == "playing", 5)
    mini = C.parts.find("miniPlayer")
    wait(lambda: mini.property("y") < win().height() - 50, 3, "mini player slid in")
    pump(0.5)
    ui_click("miniPlay")
    wait(lambda: e.state == "paused", 3, "mini play/pause → pause")
    ui_click("miniPlay")
    wait(lambda: e.state == "playing", 3, "mini play/pause → play")
    ui_click("miniNext")
    wait(lambda: e.currentIndex == 1, 3, "mini next")
    ui_click("miniPrev")
    wait(lambda: e.currentIndex == 0, 3, "mini previous")
    m = e.muted
    ui_click("miniMute")
    check(e.muted != m, "mini mute")
    ui_click("miniVolume", frac=(0.5, 0.5))
    check(60 <= e.volume <= 90, "mini volume slider", str(e.volume))
    if not e.muted:
        e.toggleMute()
    ui_click("miniExpand")
    wait(lambda: win().property("playerOpen") is True, 3, "mini expand opens the player")
    win().setProperty("playerOpen", False)
    stop_playback()


@test
def t35_pages_by_mouse():
    e, s, lib = eng(), C.parts.settings, C.parts.library
    if True:
        # watch something first, so Home offers it: whatever ran before in this process (alone, in
        # tests/e2e_parallel.py) may have left a broken file as the latest video, or no history at all
        e.openFiles([str(C.fx["video"])])
        wait(lambda: e.state == "playing" and e.time > 1500, 8, "a video plays before Home is checked")
        stop_playback()
    # home
    win().setProperty("page", 0)
    pump(0.4)
    home = C.parts.find("homePage")
    home.setProperty("contentY", 0)
    pump(0.2)
    ui_click(home, "stat_1")
    wait(lambda: win().property("page") == 2, 2, "stat card navigates to Music")
    win().setProperty("page", 0)
    pump(0.4)
    ui_click(home, "heroPlay")
    wait(lambda: e.state == "playing", 8, "hero play button")
    check(win().property("playerOpen") is True, "hero opens the player for a video")
    win().setProperty("playerOpen", False)
    stop_playback()
    # videos
    win().setProperty("page", 1)
    pump(0.4)
    vp = C.parts.find("videosPage")
    ui_click(find_under(vp, "videoSort"), "seg_name")
    check(lib.videoModel.sortMode == "name", "video sort segmented")
    ui_click(vp, "video_1")
    wait(lambda: e.state in ("playing", "error") and e.currentIndex == 1, 8, "click video card plays that card")
    check(len(e.queue) == 3, "card click queues the whole grid")
    win().setProperty("playerOpen", False)
    stop_playback()
    ui_click(vp, "videosPlayAll")
    # sorted by name the corrupt file comes first: it must be skipped automatically
    check(e.queue[0]["path"] == str(C.fx["corrupt"]), "play-all queues the grid in display order")
    wait(lambda: len(e.queue) == 3 and e.currentIndex >= 1 and e.state == "playing", 10,
         "play-all skips the unplayable first item")
    win().setProperty("playerOpen", False)
    stop_playback()
    lib.videoModel.sortMode = "recent"
    # music
    win().setProperty("page", 2)
    pump(0.4)
    mp_ = C.parts.find("musicPage")
    ui_click(mp_, "musicPlayAll")
    wait(lambda: len(e.queue) == 3 and e.state == "playing", 5, "play-all music")
    check(win().property("playerOpen") is False, "music keeps the library view")
    ui_click(mp_, "music_1")
    wait(lambda: e.currentIndex == 1 and e.state == "playing", 4, "one click on a track plays it")
    ui_click(mp_, "music_1")
    check(e.state == "paused", "click on the playing track pauses at once", e.state)
    ui_click(mp_, "music_1")
    check(e.state == "playing", "click again resumes at once", e.state)
    pump(0.6)
    check(e.state == "playing", "optimistic state is confirmed by libVLC", e.state)
    ui_click(mp_, "music_2", double=True)
    wait(lambda: e.currentIndex == 2, 4, "double-click a track plays it")
    pump(0.8)
    check(e.state == "playing", "double-click does not pause the track it just started", e.state)
    ui_click(mp_, "musicShuffle")
    check(e.shuffle, "music shuffle button")
    e.toggleShuffle()
    # queue page
    win().setProperty("page", 3)
    pump(0.4)
    qpage = C.parts.find("queuePage")
    ui_click(qpage, "queue_1")
    wait(lambda: e.currentIndex == 1, 4, "one click in the queue page plays the item")
    ui_click(qpage, "queue_0", double=True)
    wait(lambda: e.currentIndex == 0, 4, "double-click in queue page")
    pump(0.8)
    check(e.state == "playing", "double-click in the queue keeps playing", e.state)
    win().setProperty("playerOpen", False)
    ui_click(qpage, "queueRemove_0")
    check(len(e.queue) == 2, "remove button in queue page")
    ui_click(qpage, "queueClear")
    check(len(e.queue) == 0, "clear queue button")
    # settings
    win().setProperty("page", 5)
    pump(0.4)
    sp = C.parts.find("settingsPage")
    sp.setProperty("contentY", 0)
    pump(0.2)
    ui_click(find_under(sp, "themeSeg"), "seg_light")
    check(s.theme == "light", "theme segmented → light")
    ui_click(find_under(sp, "themeSeg"), "seg_dark")
    check(s.theme == "dark", "theme segmented → dark")
    for v in (80, 100):
        ui_click(find_under(sp, "uiScaleSeg"), "seg_" + str(v))
        check(s.uiScale == v, f"interface size → {v}%", str(s.uiScale))
    ui_click(sp, "accent_2")
    check(s.accent.lower() == "#3e91ff", "accent swatch click", s.accent)
    ui_click(sp, "accent_0")
    for name, key in (("toggleResume", "resume"), ("toggleAutoplay", "autoplay"), ("toggleHwdec", "hwdec")):
        v = s.value(key)
        ui_click(sp, name)
        check(s.value(key) == (not v), f"{name} switch")
        ui_click(sp, name)
        check(s.value(key) == v, f"{name} switch back")
    # picture: smooth motion, light and detail boost
    check(find_under(sp, "pictureCard").isVisible(), "the picture settings card shows")
    for v in ("2x", "60", "120", "max", "off"):
        ui_click(find_under(sp, "smoothMotionSeg"), "seg_" + v)
        check(s.smoothMotion == v, f"smooth motion segmented → {v}", s.smoothMotion)
    for name, key in (("lightBoostSlider", "lightBoost"), ("detailBoostSlider", "detailBoost")):
        ui_click(sp, name)                       # the middle of the track
        check(40 <= s.value(key) <= 60, f"{name} sets about half", str(s.value(key)))
        s.setValue(key, 0)
    # HDR: real HDR output on HDR screens (auto/off), per-scene brightness for HDR10
    ui_click(sp, "hdrOutputToggle")
    check(s.hdrOutput == "off", "HDR output switch → off", s.hdrOutput)
    ui_click(sp, "hdrOutputToggle")
    check(s.hdrOutput == "auto", "HDR output switch → auto", s.hdrOutput)
    ui_click(sp, "hdrDynamicToggle")
    check(s.hdrDynamic is False, "per-scene brightness switch → off")
    ui_click(sp, "hdrDynamicToggle")
    check(s.hdrDynamic is True, "per-scene brightness switch → on")
    ui_click(sp, "rescanBtn")
    wait(lambda: not lib.scanning and lib.videoCount == 3, 15, "rescan button")
    # pickers: a second click on the pill closes the list (it used to close on press and reopen)
    for dd in ("settingsDevices", "subEncoding"):
        ui_click(sp, dd)
        wait(lambda: find_under(sp, dd).property("opened") is True, 2, f"{dd} opens on click")
        ui_click(sp, dd)
        wait(lambda: find_under(sp, dd).property("opened") is False, 2, f"{dd} closes on a second click")
        pump(0.2)
        check(find_under(sp, dd).property("opened") is False, f"{dd} stays closed after the second click")
        ui_click(sp, dd)
        wait(lambda: find_under(sp, dd).property("opened") is True, 2, f"{dd} opens again")
        pill = find_under(sp, dd).mapToScene(QPointF(0, 20))  # the row's title text, left of the pill
        click(C.parts, sp, at=QPoint(int(pill.x()) - 200, int(pill.y())))  # a press elsewhere still closes it
        wait(lambda: find_under(sp, dd).property("opened") is False, 2, f"{dd} closes on a click outside")
        pump(0.2)
    # network
    win().setProperty("page", 4)
    pump(0.4)
    url = f"http://127.0.0.1:{C.http_port}/Filmes/Segundo%20Video.mkv"
    QGuiApplication.clipboard().setText(url)
    ui_click("pasteBtn")
    check(C.parts.find("urlField").property("text") == url, "paste button fills the URL")
    ui_click("goBtn")
    wait(lambda: e.state == "playing" and e.currentPath == url, 10, "play button streams the URL")
    win().setProperty("playerOpen", False)
    stop_playback()
    win().setProperty("page", 0)


@test
def t36_open_watchdog_reports_stuck_media():
    e = eng()
    stop_playback()
    e.openFiles([str(C.fx["tone_a"])])
    wait(lambda: e.state == "playing", 5)
    e.stop()
    pump(0.2)
    C.messages.clear()
    e._state = "idle"
    e._mp.stop()
    e._open_deadline = time.time() - 1  # libVLC "never started"
    wait(lambda: e.state == "error", 3, "watchdog flips to error")
    check(any("Não foi possível abrir" in m for m in C.messages), "watchdog toast")
    stop_playback()


# ------------------------------------------------ native dialogs (real Windows file pickers)
def drive_dialog(opener, title, **kw):
    """Start a Win32 driver for `title`, run `opener` (a real mouse click), wait for it to finish."""
    from tests.windialogs import DialogDriver
    drv = DialogDriver(title, **kw).start()
    opener()
    wait(lambda: drv.done, 25, f"native dialog '{title}' handled")
    check(not drv.error, f"dialog '{title}' driven", drv.error + " | " + "; ".join(drv.steps))
    pump(0.4)
    return drv


def go_page(i):
    win().setProperty("playerOpen", False)
    win().setProperty("page", i)
    pump(0.5)


@test
def t37_native_open_files_dialog_multi_select():
    if sys.platform != "win32":
        return   # drives the Windows file dialog (tests/windialogs.py)
    e = eng()
    stop_playback()
    go_page(0)
    music = C.fx["music_dir"]
    drv = drive_dialog(lambda: click(C.parts, "navOpen"), "Abrir mídia",
                       folder=str(music), names=["Tom A 440.wav", "Tom B 660.wav"])
    check("Mídia" in drv.seen_filter, "media name filter is the default", drv.seen_filter)
    wait(lambda: len(e.queue) == 2 and e.state == "playing", 10, "two picked files queued and playing")
    check(sorted(Path(q["path"]).name for q in e.queue) == ["Tom A 440.wav", "Tom B 660.wav"],
          "exactly the picked files", str([q["path"] for q in e.queue]))
    check(all(os.path.isabs(q["path"]) and "/" not in q["path"] for q in e.queue), "native, normalized paths")
    check(not win().property("playerOpen"), "audio keeps the library visible")
    # Ctrl+O opens the same dialog; cancelling it changes nothing
    before = [q["path"] for q in e.queue]
    drive_dialog(lambda: key(C.parts, Qt.Key.Key_O, Qt.KeyboardModifier.ControlModifier), "Abrir mídia", cancel=True)
    check([q["path"] for q in e.queue] == before, "cancel leaves the queue alone")
    stop_playback()


@test
def t38_native_play_folder_dialog():
    if sys.platform != "win32":
        return   # drives the Windows file dialog (tests/windialogs.py)
    e = eng()
    stop_playback()
    go_page(0)
    films = C.fx["films_dir"]
    drive_dialog(lambda: ui_click("homeOpenFolder"), "Reproduzir pasta", path=str(films))
    wait(lambda: len(e.queue) >= 2, 10, "folder contents queued")
    names = [Path(q["path"]).name for q in e.queue]
    check("Filme.Teste.2024.1080p.x264.mkv" in names and "Segundo Video.mkv" in names, "folder videos queued", str(names))
    check(all(Path(q["path"]).parent == films for q in e.queue), "only files from the picked folder", str(names))
    wait(lambda: e.state == "playing" and e._frames_seen > 2, 10, "first video plays")
    wait(lambda: win().property("playerOpen") is True, 3, "player view opens for video")
    stop_playback()
    go_page(0)


@test
def t39_native_add_folder_dialogs_and_cancel():
    if sys.platform != "win32":
        return   # drives the Windows file dialog (tests/windialogs.py)
    s, lib = C.parts.settings, C.parts.library
    extra = TMP / "extra lib"
    extra.mkdir(exist_ok=True)
    (extra / "Extra Tom.wav").write_bytes(C.fx["tone_c"].read_bytes())
    go_page(5)
    before = list(s.folders)
    C.messages.clear()
    drive_dialog(lambda: ui_click("settingsAddFolder"), "Adicionar pasta à biblioteca", path=str(extra))
    wait(lambda: str(extra) in list(s.folders), 5, "picked folder added to settings")
    toast = C.parts.find("toast")
    check(toast.property("text") == "Pasta adicionada à biblioteca" and toast.property("shown"), "confirmation toast",
          str(toast.property("text")))
    wait(lambda: not lib.scanning and lib.audioCount == 4, 20, "rescan picks up the new folder")
    # the Videos page button opens the same picker; cancel must not add anything
    go_page(1)
    drive_dialog(lambda: ui_click("videosAddFolder"), "Adicionar pasta à biblioteca", cancel=True)
    check(list(s.folders) == before + [str(extra)], "cancel adds nothing", str(list(s.folders)))
    s.removeFolder(str(extra))
    wait(lambda: not lib.scanning and lib.audioCount == 3, 20, "library back to the fixtures")
    go_page(0)


@test
def t40_native_subtitle_dialog():
    if sys.platform != "win32":
        return   # drives the Windows file dialog (tests/windialogs.py)
    e = eng()
    stop_playback()
    pv = open_player_with([C.fx["video"]])
    loaded0 = loaded_count()
    pv.setProperty("panel", "tracks")
    pump(0.6)
    from PySide6.QtCore import SIGNAL
    requests = []
    QObject.connect(pv, SIGNAL("loadSubtitle()"), lambda: requests.append(time.time()))
    drv = drive_dialog(lambda: ui_click("playerView", "addSubBtn"), "Carregar legenda",
                       folder=str(C.fx["srt"].parent), names=[C.fx["srt"].name])
    check(len(requests) == 1, "one click asks for one dialog", str(len(requests)))
    check("Legendas" in drv.seen_filter, "subtitle name filter is the default", drv.seen_filter)
    wait(lambda: subtitle_on(loaded0), 8, "picked subtitle becomes a track, turned on")
    pv.setProperty("panel", "")
    stop_playback()
    go_page(0)


@test
def t52_player_tools_by_mouse():
    """Ferramentas (frame back/forward, bookmarks, skip intro/outro, clip and GIF) and Faixas › Mais
    legendas (second subtitle through the Windows dialog, subtitles from the sound), by real clicks."""
    e = eng()
    stop_playback()
    pv = open_player_with([C.fx["video"], C.fx["video2"]])
    poke = lambda: call(pv, "poke")  # noqa: E731
    tools = C.parts.qml.rootContext().contextProperty("tools")
    e.seek(6000)
    pump(0.5)
    e.pause()
    wait(lambda: e.state == "paused", 5, "paused")
    ui_click("pvTools"); poke()
    check(pv.property("panel") == "tools", "tools panel opens")
    pop = C.parts.find("popover")
    wait(lambda: pop.property("opacity") > 0.95, 2)
    n0, t0 = e._frames_seen, e._mp.get_time()
    ui_click(pop, "frameBackBtn"); poke()
    wait(lambda: e._frames_seen > n0, 5, "frame back button shows the previous frame")
    check(e._mp.get_time() < t0, "the time went back", f"{e._mp.get_time()} vs {t0}")
    n1 = e._frames_seen
    ui_click(pop, "frameStepBtn"); poke()
    wait(lambda: e._frames_seen > n1, 5, "frame step button")
    ui_click(pop, "addBookmarkBtn"); poke()
    wait(lambda: len(tools.property("bookmarks")) == 1, 3, "bookmark added by click")
    e.seek(1000)
    pump(0.4); poke()
    ui_click(pop, "bookmark_0"); poke()
    # paused, the distributions' libVLC (Linux) may stop on the keyframe before the mark (5080 for a
    # mark at 5960 seen in WSL) instead of decoding up to it; the bundled one (Windows) is exact
    lead = 1500 if sys.platform != "win32" else 500
    try:
        wait(lambda: -lead < e.time - tools.property("bookmarks")[0] < 500, 4, "a click on the bookmark jumps there")
    except Exception:
        raise AssertionError(f"a click on the bookmark jumps there: bookmark {tools.property('bookmarks')}, "
                             f"engine {e.time}, libVLC {e._mp.get_time()}, state {e.state}")
    ui_click(pop, "bookmarkDel_0"); poke()
    wait(lambda: tools.property("bookmarks") == [], 3, "bookmark removed by click")
    e.seek(3000)
    pump(0.5); poke()
    ui_click(pop, "markIntroBtn"); poke()
    check(tools.property("introEnd") > 0, "opening end marked by click")
    e.seek(e.length - 4000)
    pump(0.5); poke()
    ui_click(pop, "markOutroBtn"); poke()
    check(tools.property("outroLength") > 0, "ending marked by click")
    ui_click(pop, "clearSkipBtn"); poke()
    check(tools.property("introEnd") == 0 and tools.property("outroLength") == 0, "skip marks cleared by click")
    e.seek(2000)
    pump(0.4); poke()
    clips0 = len(list((TMP / "snaps").glob("*.mp4")))
    ui_click(pop, "saveClipBtn"); poke()
    wait(lambda: tools.property("exporting") == "", 40, "clip saved")
    check(len(list((TMP / "snaps").glob("*.mp4"))) == clips0 + 1, "the clip button saves an MP4")
    poke()
    wait(lambda: find_under(pop, "saveGifBtn").property("enabled"), 5, "GIF button ready")
    pump(0.3); poke()
    ui_click(pop, "saveGifBtn"); poke()
    wait(lambda: tools.property("exporting") == "gif" or list((TMP / "snaps").glob("*.gif")), 3, "the GIF button starts the GIF")
    wait(lambda: tools.property("exporting") == "", 40, "GIF saved")
    check(list((TMP / "snaps").glob("*.gif")), "the GIF button saves a GIF")
    ui_click("pvTools"); poke()
    # Faixas › Mais legendas
    ui_click("pvTracks"); poke()
    wait(lambda: pop.property("opacity") > 0.95, 2)
    if sys.platform == "win32":
        drive_dialog(lambda: ui_click(pop, "secondSubBtn"), "Segunda legenda",
                     folder=str(C.fx["srt"].parent), names=[C.fx["srt"].name])
        wait(lambda: tools.property("cuesName") == C.fx["srt"].name, 5, "second subtitle picked in the dialog")
        poke()
        ui_click(pop, "secondSubClear"); poke()
        wait(lambda: tools.property("cuesName") == "", 3, "second subtitle removed by click")
    aisubs = C.parts.qml.rootContext().contextProperty("aisubs")
    status = find_under(pop, "aiSubsStatus")
    # what it does is under the switch; the status line speaks only when on, or when it cannot run
    check(status is not None, "the AI subtitles status line is there")
    check((status.property("text") != "") == (not aisubs.property("available") or C.parts.settings.aiSubs),
          "the AI subtitles line speaks when on or unavailable, and is quiet when off",
          repr(status.property("text")))
    if aisubs.property("available"):
        s = C.parts.settings
        ui_click(pop, "aiTranslateToggle"); poke()
        check(s.aiSubsTranslate is True, "translate switch on")
        ui_click(pop, "aiTranslateToggle"); poke()
        ui_click(pop, "aiSubsToggle"); poke()
        check(s.aiSubs is True, "AI subtitles switch on")
        ui_click(pop, "aiSubsToggle"); poke()
        check(s.aiSubs is False, "AI subtitles switch off")
    ui_click("pvTracks"); poke()
    stop_playback()
    go_page(0)


@test
def t53_settings_sound_and_rtx_by_mouse():
    s = C.parts.settings
    e = eng()
    go_page(5)
    sp = C.parts.find("settingsPage")
    for v in ("on", "hd", "off"):
        ui_click(find_under(sp, "passthroughSeg"), "seg_" + v)
        check(e.passthrough == v and s.value("passthrough") == v, f"passthrough → {v}", e.passthrough)
    if C.parts.ctl.property("nvidiaRtx"):
        for name, key in (("rtxVsrToggle", "rtxVsr"), ("rtxHdrToggle", "rtxHdr")):
            v = s.value(key)
            ui_click(sp, name)
            check(s.value(key) == (not v), f"{name} switch")
            ui_click(sp, name)
            check(s.value(key) == v, f"{name} switch back")
    go_page(0)


# ------------------------------------------------ single instance / command line
def _child_cmd(*args):
    if FROZEN:
        return [sys.executable, *args]
    return [sys.executable, str(ENTRY), *args]


def local_request(name: str, payload: bytes) -> bytes:
    """Non-blocking QLocalSocket round trip on the GUI thread (the server lives here too)."""
    from PySide6.QtNetwork import QLocalSocket
    s = QLocalSocket()
    s.connectToServer(name)
    wait(lambda: s.state() == QLocalSocket.LocalSocketState.ConnectedState, 3, "local socket connected")
    s.write(payload)
    s.flush()
    wait(lambda: s.bytesAvailable() > 0, 3, "server reply")
    data = bytes(s.readAll().data())
    s.disconnectFromServer()
    return data


@test
def t41_second_launch_hands_files_to_running_instance():
    import subprocess
    e = eng()
    stop_playback()
    inst = C.parts.instance
    check(inst is not None, "single-instance server running")
    # a real second process, exactly what Explorer does on double-click
    child = subprocess.Popen(_child_cmd(str(C.fx["tone_c"])), env=dict(os.environ),
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        wait(lambda: child.poll() is not None, 30, "second launch exits after handing over")
    finally:
        if child.poll() is None:
            child.kill()
    check(child.returncode == 0, "second launch exit code", str(child.returncode))
    # the app is open: the file plays right here (no quick player floating over it)
    from PySide6.QtGui import QWindow
    quick = quick_window()
    wait(lambda: e.state == "playing" and e.queue and Path(e.queue[0]["path"]) == C.fx["tone_c"], 10,
         "handed-over file plays here")
    check(not quick.isVisible(), "no quick player over the open app")
    stop_playback()
    # app off screen (in the tray): a double-click brings the full app back and plays there; the
    # quick player is only for Space
    with main_hidden():
        child = subprocess.Popen(_child_cmd(str(C.fx["tone_c"])), env=dict(os.environ),
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        wait(lambda: child.poll() is not None, 30, "second launch exits after handing over")
        wait(lambda: C.parts.win.isVisible() and e.queue and Path(e.queue[0]["path"]) == C.fx["tone_c"], 10,
             "with the app in the tray, the file opens in the full app")
        pump(0.3)
        check(not quick.isVisible(), "no quick player on a double-click")
        stop_playback()
        C.parts.win.close()
        pump(0.4)
        # a plain relaunch (no file) brings the window back
        reply = local_request(inst.name, json.dumps({"open": []}).encode("utf8") + b"\n")
        check(reply.startswith(b"ok"), "plain relaunch acknowledged")
        wait(lambda: C.parts.win.isVisible(), 3, "a plain relaunch shows the window")
        # ... and closing it goes back to the tray (Qt and Windows agree it is hidden)
        C.parts.win.close()
        pump(0.4)
        check(not C.parts.win.isVisible(), "close sends the shown window back to the tray")
        C.parts.ctl.activate(C.parts.win)
        pump(0.3)
        check(C.parts.win.isVisible(), "activate shows a hidden window through Qt")
        C.parts.win.close()
        pump(0.4)
        check(not C.parts.win.isVisible(), "and it hides again on close")
    # a subtitle handed over while a video plays is attached, not queued
    open_player_with([C.fx["video"]])
    loaded0 = loaded_count()
    reply = local_request(inst.name, json.dumps({"open": [str(C.fx["srt"])]}).encode("utf8") + b"\n")
    check(reply.startswith(b"ok"), "running instance acknowledged", repr(reply))
    wait(lambda: subtitle_on(loaded0), 8, "handed-over subtitle attached, turned on")
    check(len(e.queue) == 1, "subtitle not queued")
    # garbage on the pipe is rejected without side effects
    reply = local_request(inst.name, b"this is not json\n")
    check(reply.startswith(b"bad"), "garbage rejected", repr(reply))
    pump(0.3)
    check(len(e.queue) == 1, "queue untouched by garbage")
    stop_playback()
    go_page(0)


@test
def t42_command_line_files_route_to_the_ui():
    e, ctl = eng(), C.parts.ctl
    stop_playback()
    go_page(0)
    from PySide6.QtGui import QWindow
    quick = quick_window()
    with main_hidden():
        ctl.handOver([str(C.fx["video"])])
        wait(lambda: C.parts.win.isVisible() and e.state == "playing" and win().property("playerOpen") is True, 10,
             "video from argv opens in the full app")
        check(not quick.isVisible(), "never the quick player for argv files")
    stop_playback()
    win().setProperty("playerOpen", False)
    ctl.handOver([str(C.fx["video"])])
    wait(lambda: e.state == "playing" and win().property("playerOpen") is True, 10, "with the app open, the video plays in it")
    check(not quick.isVisible(), "no quick player over the open app")
    loaded0 = loaded_count()
    ctl.handOver([str(C.fx["srt"])])
    wait(lambda: subtitle_on(loaded0), 8, "subtitle from argv attaches, turned on")
    ctl.handOver([str(C.fx["m3u"])])
    wait(lambda: len(e.queue) == 2 and e.state == "playing", 8, "playlist from argv expands")
    ctl.handOver([str(TMP / "nao existe.txt")])
    pump(0.3)
    check(len(e.queue) == 2, "unknown argument ignored")
    stop_playback()
    go_page(0)


# ------------------------------------------------ brand / about
@test
def t43_brand_logo_and_about_card():
    go_page(0)
    logo = C.parts.find("brandLogo")
    wait(lambda: logo.property("progress") == 1.0 and logo.property("implicitWidth") > 0, 5, "brand logo image loaded")
    click(C.parts, logo)
    wait(lambda: win().property("page") == 5, 3, "logo opens Ajustes")
    card = C.parts.find("aboutCard")
    pump(0.6)
    top = card.mapToScene(QPointF(0, 0)).y()
    check(-1 <= top and top + card.height() <= win().height() + 1, "About card scrolled fully into view", str(top))
    about = C.parts.ctl.about
    from refrata import __version__
    check(about["version"] == __version__ and about["studio"] == "LucsLabs Studios", "about metadata", str(about))
    check(about["vlcVersion"].startswith("3."), "libVLC 3 reported", about["vlcVersion"])
    chip = find_under(card, "aboutChip_0")
    check(chip.isVisible(), "version chip shown")
    check(C.parts.find("aboutDefaults").isVisible() == bool(about["installed"]), "default-apps button only when installed")
    img = QImage(C.parts.win.grabWindow())
    check(not img.isNull(), "window renders with the brand card")
    go_page(0)


@test
def t44_legacy_best_vlc_data_is_migrated():
    import refrata.settings as rs
    legacy, new = TMP / "legacy" / "BestVLC", TMP / "legacy" / "Refrata"
    legacy.mkdir(parents=True)
    (legacy / "settings.json").write_text(json.dumps({"theme": "light", "history": [{"path": "C:/x.mkv"}]}), "utf8")
    (legacy / "crash.log").write_text("old", "utf8")
    saved = rs.DATA_DIR, rs.LEGACY_DIR, os.environ.pop("REFRATA_DATA")
    try:
        rs.DATA_DIR, rs.LEGACY_DIR = new, legacy
        rs._migrate_legacy()
        check(json.loads((new / "settings.json").read_text("utf8"))["theme"] == "light", "settings copied over")
        check(not (new / "crash.log").exists(), "old logs left behind")
        (new / "settings.json").write_text("{}", "utf8")
        rs._migrate_legacy()
        check((new / "settings.json").read_text("utf8") == "{}", "migration runs only once")
        os.environ["REFRATA_DATA"] = str(TMP / "legacy" / "explicit")
        rs.DATA_DIR = TMP / "legacy" / "explicit"
        rs._migrate_legacy()
        check(not rs.DATA_DIR.exists(), "an explicit REFRATA_DATA is never seeded")
    finally:
        rs.DATA_DIR, rs.LEGACY_DIR, os.environ["REFRATA_DATA"] = saved


@test
def t45_volume_slider_marks_and_snaps_to_100():
    e = eng()
    pv = open_player_with([C.fx["video"]])
    poke = lambda: call(pv, "poke")  # noqa: E731
    if e.muted:
        e.toggleMute()
    slider = C.parts.find("pvVolume")
    mark = slider.findChild(QQuickItem, "sliderMark")
    boost = slider.findChild(QQuickItem, "boostFill")
    check(mark is not None and mark.isVisible(), "100 % mark drawn on the volume slider")
    x_mark = mark.x() + mark.width() / 2
    check(abs(x_mark / slider.width() - 100 / 150) < 0.02, "mark sits at 100 %", f"{x_mark}/{slider.width()}")
    ui_click("pvVolume", frac=(0.68, 0.5)); poke()  # ≈102 %
    check(e.volume == 100, "a click near the mark snaps to 100 %", str(e.volume))
    ui_click("pvVolume", frac=(0.62, 0.5)); poke()  # ≈93 %, outside the snap zone
    check(88 <= e.volume <= 97, "no snapping away from the mark", str(e.volume))
    check(not boost.isVisible(), "no boost fill at or below 100 %")
    ui_click("pvVolume", frac=(0.9, 0.5)); poke()  # ≈135 %
    check(130 <= e.volume <= 140, "boost range still reachable", str(e.volume))
    check(boost.isVisible() and boost.width() > 0, "boost fill shown above 100 %")
    mini = C.parts.find("miniVolume")
    # the mini player is hidden while the full player is open: check the slider's own setup
    check(mini.property("hasMark") is True and mini.property("mark") == 100, "mini player volume has the mark too")
    e.volume = 30
    pump(0.2)
    check(not boost.isVisible(), "boost fill hides again")
    if not e.muted:
        e.toggleMute()  # silent run
    stop_playback()


@test
def t46_music_mode_carousel_and_dock_by_mouse():
    e = eng()
    tracks = [C.fx["tone_long"], C.fx["tone_alt"], C.fx["tone_a"]]
    pv = open_player_with(tracks, 1)
    stage, dock = C.parts.find("musicStage"), C.parts.find("musicDock")
    check(stage.isVisible() and dock.isVisible(), "music stage and dock shown for audio")
    check(not C.parts.find("pvSnapshot").isVisible(), "video-only tools hidden in music mode")
    check(not C.parts.find("pvVolume").isVisible(), "volume lives in the dock in music mode")
    for i in range(3):
        C.parts.find(f"mcard_{i}")
    pump(0.8)  # carousel slide
    cur = C.parts.find("mcard_1")
    side = C.parts.find("mcard_0")
    check(cur.property("z") > side.property("z") and cur.property("scale") > side.property("scale"),
          "current track is the front card", f"z {cur.property('z')}/{side.property('z')}")
    check(C.parts.find("mpTitle").property("text") != "", "dock shows the title")

    # dock controls
    was = e.playing
    ui_click("mpPlay")
    wait(lambda: e.playing != was, 3, "dock play/pause")
    ui_click("mpPlay")
    wait(lambda: e.playing == was, 3, "dock play/pause back")
    wait(lambda: e.length > 0, 5, "track length known")
    ui_click("mpSeek", frac=(0.5, 0.5))
    wait(lambda: 0.35 * e.length < e.time < 0.65 * e.length, 3, "progress line seeks to the middle")
    ui_click("mpNext")
    wait(lambda: e.currentIndex == 2, 3, "dock next")
    ui_click("mpPrev")
    wait(lambda: e.currentIndex == 1, 3, "dock previous")

    # a stray click on the music backdrop must not pause the song
    wait(lambda: e.state == "playing", 3)
    eyebrow_at = (0.5, 0.04)
    ui_click("playerView", frac=eyebrow_at)
    pump(0.5)
    check(e.state == "playing", "background click in music mode keeps playing", e.state)

    # the progress line glides between engine polls (60 fps clock, never backwards)
    track_fill = []
    clock_items = [c for c in C.parts.find("musicStage").findChildren(QObject) if c.metaObject().className().startswith("SmoothTime")]
    check(len(clock_items) >= 1, "music stage has a smooth clock")
    for _ in range(30):
        pump(0.02)
        track_fill.append(clock_items[0].property("value"))
    steps = len(set(round(v) for v in track_fill))
    back = [(round(a), round(b)) for a, b in zip(track_fill, track_fill[1:]) if b < a]
    check(steps >= 15 and not back, "progress advances every frame and monotonically",
          f"{steps} distinct values; backwards: {back[:5]}")

    # hovering a card shows what a click will do (topmost card only)
    pump(0.8)
    side0 = C.parts.find("mcard_0")
    sp = side0.mapToScene(QPointF(side0.width() * 0.3, side0.height() * 0.4))
    for dx in (0, 3, 6):
        QTest.mouseMove(C.parts.win, QPoint(int(sp.x()) + dx, int(sp.y())), 15)
    pump(0.5)
    check(C.parts.find("mcardPlay_0").property("opacity") > 0.9, "hovering a side card shows its play button")
    check(C.parts.find("mcardPlay_2").property("opacity") < 0.1, "other cards stay clean")

    # clicking a side card plays it
    pump(0.3)
    ui_click("mcard_0")
    wait(lambda: e.currentIndex == 0, 3, "side card click plays that track")
    pump(0.8)
    check(C.parts.find("mcard_0").property("scale") > C.parts.find("mcard_1").property("scale"),
          "carousel brings the new track to the front")

    # panels and queue from the dock
    ui_click("mpEq")
    check(pv.property("panel") == "eq", "dock opens the equalizer")
    wait(lambda: C.parts.find("popover").property("opacity") > 0.9, 5, "equalizer popover visible")
    ui_click("mpEq")
    check(pv.property("panel") == "", "equalizer closes again")
    ui_click("mpQueue")
    check(pv.property("queueOpen") is True, "dock opens the queue")
    pump(0.6)  # the dock slides left to make room for the queue panel
    ui_click("mpQueue")
    pump(0.6)  # the dock slides back to the centre once the queue panel closes
    ui_click("mpShuffle")
    check(e.shuffle, "dock shuffle")
    ui_click("mpShuffle")
    ui_click("mpVolume", frac=(0.4, 0.5))
    check(50 <= e.volume <= 70, "dock volume slider", str(e.volume))

    # music mode keeps its controls while playing
    pump(3.4)
    check(pv.property("controlsVisible") is True, "dock does not auto-hide in music mode")
    if not e.muted:
        e.toggleMute()
    win().setProperty("playerOpen", False)
    stop_playback()


@test
def t47_in_app_update_check_download_verify_install():
    """Updater against a fake GitHub Releases API served locally (no real network)."""
    import hashlib
    from refrata import updater as U
    up = C.parts.updater
    check(U.parse_version("v1.10.2") > U.parse_version("1.9.9") and U.parse_version("1.1") == (1, 1, 0),
          "version comparison is numeric")
    trusted = U.Updater._trusted_url
    check(trusted("https://github.com/LucsLabsStudios/refrata/releases/download/v1/Refrata-Setup-1.exe")
          and trusted("https://objects.githubusercontent.com/x") and not trusted("http://github.com/x")
          and not trusted("https://github.com.evil.example/x") and not trusted("https://evil.example/x"),
          "installers only come over https from GitHub")
    rel = TMP / "release"
    rel.mkdir(exist_ok=True)
    blob = os.urandom(400_000)
    (rel / "Refrata-Setup-9.9.9.exe").write_bytes(blob)
    sha = hashlib.sha256(blob).hexdigest()
    port = start_http(rel)
    base = f"http://127.0.0.1:{port}"

    # releases are signed (Ed25519): a test key stands in for the one in .env
    from refrata import ed25519
    test_key, other_key = os.urandom(32), os.urandom(32)
    os.environ["REFRATA_UPDATE_PUBKEY"] = ed25519.public_key(test_key).hex()

    def publish(tag, digest, signer=test_key, signed=True):
        name = "Refrata-Setup-9.9.9.exe"
        assets = [{"name": name, "size": len(blob), "digest": "sha256:" + digest,
                   "browser_download_url": base + "/download/" + name}]
        if signed:
            sig = ed25519.sign(signer, U.update_message(name, digest, tag.lstrip("vV")))
            (rel / (name + ".sig")).write_text(sig.hex(), "ascii")
            assets.append({"name": name + ".sig", "size": 128, "browser_download_url": base + "/" + name + ".sig"})
        (rel / "latest.json").write_text(json.dumps({
            "tag_name": tag, "body": "Notas de teste", "html_url": base + "/page", "assets": assets}), "utf8")

    up._url = base + "/latest.json"
    up._kind = "installer"
    dry = TMP / "update_dryrun.json"
    os.environ["REFRATA_UPDATE_DRYRUN"] = str(dry)
    try:
        # newer release → banner + settings, all by mouse
        publish("v9.9.9", sha)
        win().setProperty("page", 5)
        pump(0.4)
        sp = C.parts.find("settingsPage")
        ui_click(sp, "updateCheck")
        wait(lambda: up.state == "available", 5, "check finds the newer release")
        check(up.latest == "9.9.9" and up.canSelfUpdate, "latest version parsed", up.latest)
        banner = C.parts.find("updateBanner")
        wait(lambda: banner.property("opacity") > 0.95, 5, "update banner slides in")
        title = C.parts.find("updateTitle")
        offered = title.property("text")
        check("9.9.9" in offered, "the banner names the version on offer", offered)
        ui_click("updateAction")
        wait(lambda: up.state in ("ready", "error"), 10, "download finished")
        check(up.state == "ready", "installer downloaded and verified", up.error)
        check("9.9.9" in title.property("text") and title.property("text") != offered,
              "the banner's title follows the download to 'ready'", title.property("text"))
        target = Path(up.downloadedPath)
        check(target.exists() and hashlib.sha256(target.read_bytes()).hexdigest() == sha,
              "downloaded file matches the published SHA-256")
        check(abs(up.progress - 1.0) < 1e-6, "progress reaches 100%")
        pump(0.5)  # the pill re-sizes to "Reiniciar e atualizar" before the click (it missed mid-animation)
        ui_click("updateAction")   # "Reiniciar e atualizar"
        try:
            wait(lambda: dry.exists(), 3, "installer launched")
        except Exception:
            act = C.parts.find("updateAction")
            raise AssertionError(f"installer not launched: state={up.state} error={up.error!r} "
                                 f"button={act.property('text')!r} visible={act.isVisible()}")
        cmd = json.loads(dry.read_text("utf8"))
        check(cmd["exe"] == str(target) and "/VERYSILENT" in cmd["args"] and "/relaunch=1" in cmd["args"],
              "setup runs silently and relaunches the app", str(cmd["args"]))
        check(up.state == "installing", "state shows installing")

        # tampered download is refused
        up._set("idle")
        publish("v9.9.9", "0" * 64)
        up.checkNow()
        wait(lambda: up.state == "available", 5)
        up.download()
        wait(lambda: up.state == "error", 10, "bad checksum is rejected")
        check("SHA-256" in up.error and not any((TMP / "data" / "updates").glob("*.exe")),
              "nothing is kept after a checksum mismatch", up.error)
        check(banner.property("opacity") > 0.5, "banner explains the failure")
        pump(0.4)  # the pill re-sizes to the error text before the click
        ui_click("updateDismiss")
        wait(lambda: banner.property("opacity") < 0.05, 5, "banner can be dismissed")

        # not signed, or signed by another key: refused before downloading anything
        for label, kw in (("unsigned", {"signed": False}), ("signed by another key", {"signer": other_key})):
            up._set("idle")
            publish("v9.9.9", sha, **kw)
            up.checkNow()
            wait(lambda: up.state == "available", 5)
            up.download()
            wait(lambda: up.state == "error", 10, f"{label} release is refused")
            check("assinado" in up.error and not any((TMP / "data" / "updates").glob("*.exe*")),
                  f"{label}: nothing is downloaded", up.error)

        # a broken download is reported as such (never as a checksum problem)
        up._set("idle")
        publish("v9.9.9", sha)
        data = json.loads((rel / "latest.json").read_text("utf8"))
        data["assets"][0]["browser_download_url"] = base + "/download/missing.exe"
        (rel / "latest.json").write_text(json.dumps(data), "utf8")
        up.checkNow()
        wait(lambda: up.state == "available", 5)
        up.download()
        wait(lambda: up.state == "error", 10, "missing asset fails")
        check("download falhou" in up.error, "missing asset reads as a failed download", up.error)

        # same version → up to date, no banner
        publish("v" + up.current, sha)
        ui_click(sp, "updateCheck")
        wait(lambda: up.state == "uptodate", 5, "same version reports up to date")
        check(not up.bannerVisible, "no banner when up to date")

        # offline: a manual check explains, a background one stays quiet
        up._url = "http://127.0.0.1:9/none.json"
        up.checkNow()
        wait(lambda: up.state == "error", 20, "manual check reports the network error")
        up.check(False)
        wait(lambda: up.state == "idle", 20, "background check fails silently")
    finally:
        os.environ.pop("REFRATA_UPDATE_DRYRUN", None)
        up._url = U.API_LATEST
        up._set("idle")
        win().setProperty("page", 0)


class main_hidden:
    """The main window off screen (as when Refrata was started for a file from Explorer); the
    tray mode keeps the app alive meanwhile so closing the quick player does not quit the run."""
    def __enter__(self):
        self.bg = C.parts.tray.background
        C.parts.tray.background = True
        C.parts.win.hide()
        pump(0.2)

    def __exit__(self, *exc):
        QMetaObject.invokeMethod(C.parts.qml.rootObjects()[0], "showMain")
        wait(lambda: C.parts.win.isVisible(), 3)
        C.parts.tray.background = self.bg
        pump(0.2)


def soft_focus(window, what):
    """Ask for the window's focus; when another app (the person using the PC) holds the
    foreground, Windows refuses on purpose: note it, like ensure_focus does, instead of failing."""
    if window.isActive():
        return True
    QMetaObject.invokeMethod(C.parts.ctl, "activateWindow", Q_ARG(QObject, window))
    end = time.time() + 3
    while time.time() < end and not window.isActive():
        pump(0.1)
    if not window.isActive():
        FOCUS_LOSSES.append(CURRENT["test"] + f" ({what})")
    return window.isActive()


def wkey(window, k):
    """A key the way the keyboard delivers it: to the window that has the focus, through Qt's
    shortcut matching. (This used to hand the key straight to the preview's key handler, around
    the focus and the shortcuts: the main window's shortcuts eating the preview's keys never showed.)"""
    soft_focus(window, "keys")
    target = QGuiApplication.focusWindow()
    check(target is window, f"the {window.objectName()} window has the keyboard",
          str(target and target.objectName()))
    QTest.keyClick(target, k)
    pump(0.08)


def wclick(window, item):
    """Real mouse click at the centre of `item`, on its own window (not the main one)."""
    c = item.mapToScene(QPointF(item.width() / 2, item.height() / 2)).toPoint()
    QTest.mouseMove(window, c)
    pump(0.05)
    QTest.mouseClick(window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, c)
    pump(0.08)


@test
def t48_quick_player_preview_compact_and_background():
    """Space preview / quick player window and background (tray) mode."""
    from PySide6.QtGui import QWindow
    from refrata import quicklook as Q
    e, ql, tray = eng(), C.parts.quicklook, C.parts.tray
    root = C.parts.qml.rootObjects()[0]
    quick = quick_window()
    video, video2 = str(C.fx["video"]), str(C.fx["video2"])

    # the hook's decision: only Explorer / desktop file lists, never while typing
    check(Q.should_preview("explorer", "DirectUIHWND", 5) and Q.should_preview("desktop", "SysListView32", 5),
          "Space previews from Explorer and the desktop")
    check(not Q.should_preview("explorer", "DirectUIHWND", 0.2), "Space while typing a name does nothing")
    check(not Q.should_preview("explorer", "Edit", 5) and not Q.should_preview("other", "DirectUIHWND", 5),
          "search box, rename box and other apps are left alone")
    sib = Q.media_siblings(video)
    check(video in sib and video2 in sib, "folder siblings for ← →", str(len(sib)))

    # previewing while Refrata plays music: the music waits, then resumes
    e.openFiles([str(C.fx["tone_long"])], 0)
    wait(lambda: e.state == "playing", 8)
    QMetaObject.invokeMethod(quick, "open", Q_ARG("QVariant", video), Q_ARG("QVariant", sib))
    wait(lambda: quick.isVisible(), 3)
    wait(lambda: e.state == "paused", 3, "Refrata's music pauses during a preview")
    QMetaObject.invokeMethod(quick, "close")
    wait(lambda: not quick.isVisible() and e.state == "playing", 4, "and resumes when the preview closes")
    stop_playback()

    # preview: opens, plays, browses, closes with Space
    QMetaObject.invokeMethod(quick, "open", Q_ARG("QVariant", video), Q_ARG("QVariant", sib))
    wait(lambda: quick.isVisible(), 3, "preview window shows")
    card = C.parts.find("quickCard")
    # 340 ms of animation; animations advance with frames, slow under Xvfb's CPU rendering when busy
    wait(lambda: card.property("opacity") > 0.99 and abs(card.property("scale") - 1) < 0.01, 5, "preview grows in")
    check(quick.property("path") == video, "previews the selected file")
    wait(lambda: quick.findChild(QObject, "quickSeek").property("value") > 300, 8, "preview plays")
    check(e.state in ("idle", "stopped", "ended") or not e.playing, "the main player is left alone")
    pump(0.35)   # past the guard for the Space that opened it
    soft_focus(quick, "preview focus")
    i0 = quick.property("index")
    wkey(quick, Qt.Key.Key_Right)
    wait(lambda: quick.property("index") == (i0 + 1) % len(sib), 2, "→ goes to the next file in the folder")
    wkey(quick, Qt.Key.Key_Left)
    wait(lambda: quick.property("index") == i0, 2, "← goes back")
    # tooltips of the top-right buttons stay inside the small window
    close_btn = C.parts.find("quickClose")
    c = close_btn.mapToScene(QPointF(close_btn.width() / 2, close_btn.height() / 2)).toPoint()
    QTest.mouseMove(quick, c)
    tip = next(ch for ch in close_btn.childItems() if ch.property("shown") is not None)
    wait(lambda: tip.property("opacity") > 0.9, 5, "close button shows its tooltip")
    pump(0.15)
    # inside the rounded card (the window has a transparent shadow margin that the card mask cuts)
    tl = tip.mapToScene(QPointF(0, 0))
    cl = card.mapToScene(QPointF(0, 0))
    check(tl.x() >= cl.x() + 4 and tl.y() >= cl.y() + 4 and tl.x() + tip.width() <= cl.x() + card.width() - 4
          and tl.y() + tip.height() <= cl.y() + card.height() - 4,
          "tooltip fits inside the quick player's card",
          f"{tl.x():.0f},{tl.y():.0f} {tip.width():.0f}x{tip.height():.0f} in card {cl.x():.0f},{cl.y():.0f} {card.width():.0f}x{card.height():.0f}")
    QTest.mouseMove(quick, QPoint(int(quick.width() / 2), int(quick.height() / 2)))
    pump(0.2)
    wkey(quick, Qt.Key.Key_Space)
    wait(lambda: not quick.isVisible(), 2, "Space closes the preview")

    # an immediate Space right after opening (the key that triggered it) must not close it
    QMetaObject.invokeMethod(quick, "open", Q_ARG("QVariant", video), Q_ARG("QVariant", sib))
    wait(lambda: quick.isVisible(), 3)
    wkey(quick, Qt.Key.Key_Space)
    pump(0.3)
    check(quick.isVisible(), "the Space that opened the preview does not close it")
    wkey(quick, Qt.Key.Key_Escape)
    wait(lambda: not quick.isVisible(), 2, "Esc closes")

    # a double-clicked file from Explorer goes straight to the full app, even with Refrata hidden in
    # the tray; the floating window is only the Space preview (the option to open files there is gone)
    check(C.parts.settings.value("quickOpen") is None, "no 'open files in the quick player' setting")
    tray.background = True       # keeps the app alive while its window is hidden
    C.parts.win.hide()
    pump(0.2)
    C.parts.ctl.handOver([video])
    wait(lambda: C.parts.win.isVisible() and e.currentPath == video and e.state == "playing", 8,
         "a double-clicked file opens in the full app")
    check(win().property("playerOpen") is True, "it opens on the full player")
    pump(0.3)
    check(not quick.isVisible(), "the quick player stays closed on a double-click")
    win().setProperty("playerOpen", False)
    stop_playback()
    C.parts.win.hide()
    pump(0.2)

    # from the Space preview, "open in Refrata" hands over to the app at the same point
    QMetaObject.invokeMethod(quick, "open", Q_ARG("QVariant", video), Q_ARG("QVariant", sib))
    wait(lambda: quick.isVisible(), 3, "the preview again, the app in the tray")
    wait(lambda: quick.findChild(QObject, "quickSeek").property("value") > 1200, 8, "the preview plays")
    at = quick.findChild(QObject, "quickSeek").property("value")
    wclick(quick, C.parts.find("quickExpand"))
    wait(lambda: e.state == "playing" and e.currentPath == video, 8, "opened in Refrata")
    wait(lambda: e.time > 0, 5)
    check(e.time >= at - 1500, "Refrata continues where the preview was", f"{e.time} vs {at}")
    wait(lambda: not quick.isVisible(), 2, "the preview leaves")
    check(win().property("playerOpen") is True and C.parts.win.isVisible(), "full player is shown")
    tray.background = False
    # with the app open on a video, a second file from Explorer replaces it in the app
    C.parts.ctl.handOver([video2])
    wait(lambda: e.currentPath == video2 and e.state == "playing", 8, "the new file replaces the old one in the app")
    check(not quick.isVisible(), "no floating window over the open app")
    win().setProperty("playerOpen", False)
    stop_playback()

    # background mode: closing the window keeps the app (and the preview) alive in the tray
    from PySide6.QtWidgets import QApplication
    tray.background = True
    check(QApplication.instance().quitOnLastWindowClosed() is False, "background mode keeps the app running")
    C.parts.win.close()
    pump(0.4)
    check(not C.parts.win.isVisible(), "closing the window hides it to the tray")
    QMetaObject.invokeMethod(root, "showMain")
    wait(lambda: C.parts.win.isVisible(), 2, "tray brings the window back")
    tray.background = False
    check(QApplication.instance().quitOnLastWindowClosed() is True, "background mode off restores normal quitting")
    check(tray.autostart is False, "the battery never sees or touches the real start-with-Windows entry")


@test
def t49_ab_repeat_and_always_on_top():
    e = eng()
    pv = open_player_with([C.fx["tone_long"], C.fx["tone_alt"]])
    wait(lambda: e.state == "playing" and e.length > 0, 8)
    if not e.muted:
        e.toggleMute()
    e.seek(5000)
    wait(lambda: e.time >= 5000, 3)
    key(C.parts, Qt.Key.Key_L)
    check(e.loopA >= 4500 and e.loopB < 0, "L marks the start of the stretch", str(e.loopA))
    wait(lambda: e.time >= e.loopA + 2200, 10, "plays past the start")   # a busy machine slows the audio clock
    ui_click("mpLoop")   # music mode: the dock button
    a, b = e.loopA, e.loopB
    check(b > a + 1500, "second press marks the end", f"{a}-{b}")
    check(C.parts.find("loopRange").property("visible") is True or e.isAudio, "the stretch shows on the seek bar")
    t_end = time.time() + 4.5
    seen_max = 0
    while time.time() < t_end:
        pump(0.1)
        seen_max = max(seen_max, e.time)
        check(e.time <= b + 700, "never plays past the end of the stretch", f"{e.time} > {b}")
    check(e.time >= a - 300, "jumps back to the start", f"{e.time} vs {a}")
    key(C.parts, Qt.Key.Key_L)
    check(e.loopA < 0 and e.loopB < 0, "third press turns it off")
    key(C.parts, Qt.Key.Key_L)
    e.next()
    wait(lambda: e.currentIndex == 1, 4)
    check(e.loopA < 0, "a new track clears the stretch")

    # always on top: T toggles the window flag
    from PySide6.QtCore import Qt as _Qt
    key(C.parts, Qt.Key.Key_T)
    pump(0.3)
    check(bool(C.parts.win.flags() & _Qt.WindowType.WindowStaysOnTopHint), "T keeps the window on top")
    check(C.parts.find("pvOnTop").property("checked") is True or e.isAudio, "the pin shows it")
    key(C.parts, Qt.Key.Key_T)
    pump(0.3)
    check(not (C.parts.win.flags() & _Qt.WindowType.WindowStaysOnTopHint), "T again releases it")
    win().setProperty("playerOpen", False)
    stop_playback()


@test
def t50_language_switch_live_and_complete():
    import refrata.__main__ as M
    from refrata.i18n import CODES, tr
    i18n, tray = C.parts.i18n, C.parts.tray
    check(i18n.property("language") == "auto" and i18n.property("current") == "pt", "starts in Portuguese (auto)")
    if not FROZEN:
        sys.path.insert(0, str(ROOT / "tools"))
        import i18n as tool  # noqa: PLC0415
        problems = tool.check(verbose=False)
        check(not problems, "every language covers every string", "; ".join(problems[:5]))
    go_page(5)
    row = C.parts.find("updateStatusRow")
    check(row.property("title").startswith("Versão"), "Portuguese text", row.property("title"))
    warnings_before = len(M.QT_MESSAGES)

    # a click on a language switches the whole app on the spot, Python text included
    ui_click("lang_en")
    wait(lambda: i18n.property("current") == "en", 2, "English picked")
    pump(0.3)
    check(row.property("title").startswith("Version "), "QML text follows", row.property("title"))
    check(C.parts.find("lang_en").property("checked") is True, "the chosen language is highlighted")
    check(tr("Timer de sono desligado") == "Sleep timer off", "Python messages follow")
    check(tr("%n item(ns) adicionado(s) à fila", 1) == "1 item added to the queue"
          and tr("%n item(ns) adicionado(s) à fila", 3) == "3 items added to the queue", "English plurals")
    check(tray._a_quit.text() == "Quit", "the tray menu follows", tray._a_quit.text())
    check(C.parts.settings.value("language") == "en", "the choice is saved")

    # Russian and Polish have three plural forms
    i18n.setProperty("language", "ru")
    pump(0.3)
    check([tr("%n faixa(s)", n) for n in (1, 3, 5, 21)] == ["1 трек", "3 трека", "5 треков", "21 трек"],
          "Russian plural forms", str([tr("%n faixa(s)", n) for n in (1, 3, 5, 21)]))
    i18n.setProperty("language", "pl")
    pump(0.3)
    check([tr("%n vídeo(s)", n) for n in (1, 2, 5, 22)] == ["1 film", "2 filmy", "5 filmów", "22 filmy"],
          "Polish plural forms", str([tr("%n vídeo(s)", n) for n in (1, 2, 5, 22)]))

    # every language loads, switches and renders without a single QML warning
    for code in CODES:
        i18n.setProperty("language", code)
        pump(0.15)
        check(i18n.property("current") == code, f"{code} loads")
    i18n.setProperty("language", "ja")
    pump(0.3)
    check(row.property("title").startswith("バージョン"), "Japanese", row.property("title"))
    check(len(M.QT_MESSAGES) == warnings_before, "no warnings while switching",
          "; ".join(M.QT_MESSAGES[warnings_before:][:3]))

    # back to automatic: Windows' language (pinned to Portuguese for the battery)
    ui_click("lang_auto")
    wait(lambda: i18n.property("current") == "pt", 2)
    pump(0.3)
    check(row.property("title").startswith("Versão"), "automatic goes back to Portuguese", row.property("title"))
    check(tray._a_quit.text() == "Sair", "tray back in Portuguese")
    go_page(0)


@test
def t51_linux_media_keys_over_dbus():
    """Linux: the desktop's media keys, media widget and lock screen talk to players through MPRIS
    (refrata/mpris.py). Asked here from outside, over the session bus, the way the desktop asks."""
    if not sys.platform.startswith("linux"):
        return
    import re
    import shutil
    import subprocess
    import threading
    from PySide6.QtCore import QUrl
    from refrata import mpris as M
    if not (M.AVAILABLE and os.environ.get("DBUS_SESSION_BUS_ADDRESS") and shutil.which("dbus-send")):
        print("        (no session bus or no dbus-send here: MPRIS not exercised)")
        return
    e = eng()
    saved = os.environ.pop("REFRATA_NO_MEDIAKEYS", None)   # the battery runs without it; this test brings one up
    try:
        from refrata import mpris_wire as W
        m = W.make(e, C.parts.library, C.parts.app)   # what the app runs: typed (jeepney) when bundled
        typed = isinstance(m, W.WireMpris)
        if FROZEN:
            check(typed, "the package carries jeepney: the typed MPRIS service runs", type(m).__name__)
    finally:
        if saved is not None:
            os.environ["REFRATA_NO_MEDIAKEYS"] = saved
    check(m.available, "with a session bus, the MPRIS service comes up")
    opened, volume = [], e.volume
    m.openRequested.connect(lambda uris: opened.append(list(uris)))

    def bus(*args, dest=None):
        """dbus-send, while the app keeps answering."""
        box = {}

        def work():
            r = subprocess.run(["dbus-send", "--session", "--print-reply", f"--dest={dest or m.service}", M.PATH, *args],
                               capture_output=True, text=True, timeout=15)
            box["out"], box["ok"] = r.stdout + r.stderr, r.returncode == 0
        t = threading.Thread(target=work, daemon=True)
        t.start()
        while t.is_alive():
            pump(0.01)
        return box

    def props(iface):
        got = bus("org.freedesktop.DBus.Properties.GetAll", f"string:{iface}")
        check(got["ok"], f"{iface}: its properties can be read", got["out"][-300:])
        return " ".join(got["out"].split())

    def value(text, name):
        mt = re.search(rf'string "{re.escape(name)}" variant (?:string |boolean |double |int32 |int64 |uint32 |uint64 |object path )("[^"]*"|\S+)', text)
        return mt.group(1).strip('"') if mt else None

    def player(method, *args):
        got = bus(f"{M.PLAYER_IFACE}.{method}", *args)
        check(got["ok"], f"{method} is accepted", got["out"][-300:])
        pump(0.15)

    try:
        names = bus("org.freedesktop.DBus.ListNames", dest="org.freedesktop.DBus")["out"]
        check(m.service in names, "the player is on the bus under an MPRIS name", m.service)
        root = props(M.ROOT_IFACE)
        check(value(root, "Identity") == "Refrata" and value(root, "DesktopEntry") == "refrata", "it says who it is", root[:300])
        check('"video/mp4"' in root and '"audio/mpeg"' in root and '"file"' in root, "and what it opens")

        # nothing loaded
        stop_playback()
        idle = props(M.PLAYER_IFACE)
        check(value(idle, "PlaybackStatus") == "Stopped" and value(idle, "CanPlay") == "false" and "TrackList/NoTrack" in idle,
              "nothing loaded: stopped, nothing to play, no track", idle[:400])

        # a queue of two; what the desktop shows about the first
        mon = None
        if shutil.which("dbus-monitor"):
            mon = subprocess.Popen(["dbus-monitor", "--session", f"type='signal',path='{M.PATH}'"],
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            pump(0.6)
        a, b = str(C.fx["tone_long"]), str(C.fx["video"])
        e.openFiles([a, b])
        wait(lambda: e.state == "playing" and e.length > 0 and e.time > 200, 15, "a song playing")
        pump(0.3)
        now = props(M.PLAYER_IFACE)
        check(value(now, "PlaybackStatus") == "Playing" and value(now, "CanPause") == "true" and value(now, "CanSeek") == "true"
              and value(now, "CanGoNext") == "true", "playing: says so, and what can be done", now[:500])
        check(value(now, "xesam:title") == e.title, "the title on screen is the title sent", f"{value(now, 'xesam:title')!r} vs {e.title!r}")
        check(value(now, "mpris:length") == str(int(e.length) * 1000), "the length, in microseconds",
              f"{value(now, 'mpris:length')} vs {int(e.length) * 1000}")
        if typed:
            check('"mpris:length" variant int64' in now, "the length is an int64, as MPRIS says",
                  now.split('"mpris:length"')[1][:40])
            if shutil.which("playerctl"):
                box = {}

                def ask():   # while the app keeps answering (its replies come from this thread)
                    box["r"] = subprocess.run(["playerctl", "-p", m.service.removeprefix("org.mpris.MediaPlayer2."),
                                               "metadata", "--format", "{{duration(mpris:length)}}"],
                                              capture_output=True, text=True, timeout=15)
                t = threading.Thread(target=ask, daemon=True)
                t.start()
                while t.is_alive():
                    pump(0.01)
                pc = box["r"]
                want = "%d:%02d" % divmod(int(e.length) // 1000, 60)
                check(pc.returncode == 0 and pc.stdout.strip() == want, "playerctl reads it as a duration",
                      f"{pc.stdout.strip()!r} {pc.stderr.strip()[:120]!r} (want {want})")
        check(value(now, "xesam:url") == QUrl.fromLocalFile(a).toString(), "the file as a URL", str(value(now, "xesam:url")))
        track = value(now, "mpris:trackid")
        check(track and track.startswith("/org/mpris/MediaPlayer2/Track/"), "a track id", str(track))
        pos = int(value(now, "Position") or -1)
        check(0 <= pos <= int(e.time) * 1000 + 2_000_000 and "int64" in now.split('"Position"')[1][:30],
              "the position, 64-bit microseconds", f"{pos} vs {e.time} ms")

        # the media keys
        player("Pause")
        wait(lambda: e.state == "paused", 5, "the Pause key pauses")
        check(value(props(M.PLAYER_IFACE), "PlaybackStatus") == "Paused", "and the desktop is told")
        player("Play")
        wait(lambda: e.state == "playing", 5, "the Play key plays")
        player("PlayPause")
        wait(lambda: e.state == "paused", 5, "Play/Pause toggles")
        player("PlayPause")
        wait(lambda: e.state == "playing", 5, "and toggles back")
        player("Stop")
        wait(lambda: e.state == "paused", 5, "Stop holds the item where it is")
        player("Play")
        wait(lambda: e.state == "playing", 5, "playing again")
        t0 = e.time
        player("Seek", "int64:4000000")
        wait(lambda: e.time >= t0 + 3000, 6, "Seek moves forward by the microseconds given")
        player("SetPosition", f"objpath:{track}", "int64:1500000")
        wait(lambda: 1000 <= e.time <= t0 + 2500, 6, "SetPosition goes to that point")
        t1 = e.time
        player("SetPosition", "objpath:/org/mpris/MediaPlayer2/Track/99999", "int64:9000000")
        pump(0.5)
        check(e.time < 8000 and e.time >= t1 - 300, "a position for a track that is not this one is ignored", f"{t1} -> {e.time}")
        got = bus("org.freedesktop.DBus.Properties.Set", f"string:{M.PLAYER_IFACE}", "string:Volume", "variant:double:0.35")
        check(got["ok"], "the volume can be set", got["out"][-200:])
        wait(lambda: e.volume == 35, 3, "the desktop's volume slider sets the app's volume")
        check(value(props(M.PLAYER_IFACE), "Volume") == "0.35", "and reads it back")
        player("Next")
        wait(lambda: e.currentIndex == 1 and e.state == "playing", 10, "the Next key goes to the next item")
        after = props(M.PLAYER_IFACE)
        check(value(after, "mpris:trackid") != track and value(after, "xesam:title") == e.title, "a new track id and title for it",
              f"{value(after, 'mpris:trackid')} {value(after, 'xesam:title')!r}")
        # (Previous goes back an item only in an item's first seconds; later it restarts the item,
        # and on a slow machine the checks above take that long)
        e.seek(0)
        wait(lambda: e.time < 2500, 5, "back at the start of the second item")
        player("Previous")
        wait(lambda: e.currentIndex == 0 and e.state == "playing", 10, "the Previous key goes back")
        e.seek(6000)
        wait(lambda: e.time >= 5500, 6, "well into the first item")
        player("Previous")
        wait(lambda: e.time < 4000 and e.currentIndex == 0, 6, "later in an item, Previous restarts it")
        player("OpenUri", "string:" + QUrl.fromLocalFile(b).toString())
        pump(0.3)
        check(opened == [[QUrl.fromLocalFile(b).toString()]], "OpenUri hands the address to the app", str(opened))
        if mon is not None:
            pump(0.5)
            mon.terminate()
            try:
                seen = " ".join(mon.communicate(timeout=5)[0].split())
            except Exception as exc:
                seen = f"(monitor: {exc})"
            check("PropertiesChanged" in seen and '"PlaybackStatus" variant string "Paused"' in seen
                  and '"PlaybackStatus" variant string "Playing"' in seen, "every change of state is announced (the widget follows)", seen[-600:])
            check('"xesam:title"' in seen and "member=Seeked" in seen, "so are the track's details and the jumps")
    finally:
        m.shutdown()
        e.volume = volume
        stop_playback()
    pump(0.3)
    gone = bus("org.freedesktop.DBus.Properties.GetAll", f"string:{M.PLAYER_IFACE}")
    check(not gone["ok"], "leaving, the app takes its name off the bus")


@test
def t99_shutdown_persists_state():
    e, s = eng(), C.parts.settings
    p = str(C.fx["tone_long"])
    e.openFiles([p])
    wait(lambda: e.state == "playing" and e.length > 0, 8)
    e.seek(25000)
    wait(lambda: e.time >= 24500, 5)
    C.parts.engine.save_state()
    s.save()
    C.parts.library.shutdown()
    import sqlite3
    db = sqlite3.connect(str(TMP / "data" / "history.db"))
    try:
        pos = db.execute("SELECT pos FROM history WHERE path = ?", (p,)).fetchone()[0]
    finally:
        db.close()
    check(24000 < pos < 28000, "resume position written on shutdown (history.db)", str(pos))
    check("history" not in json.loads((TMP / "data" / "settings.json").read_text(encoding="utf8")),
          "and the history is no longer in settings.json")
    check((TMP / "data" / "library.json").exists(), "library cache written on shutdown")
    check(not C.parts.library._thumbs.is_alive(), "thumbnailer thread stopped")
    C.parts.engine.shutdown()
    check(not main.QT_MESSAGES, "zero Qt warnings during the whole run", "; ".join(main.QT_MESSAGES[:5]))


# ====================================================================== run
def run(filter_text="", report=None):
    print(f"Refrata E2E — temp dir: {TMP} — {'frozen build' if FROZEN else 'source tree'} — libVLC: {main.VLC_DIR}")
    from PySide6.QtWidgets import QApplication
    app = QGuiApplication.instance() or QApplication(sys.argv)
    t = time.time()
    C.fx = make_all(TMP / "fx")
    print(f"fixtures ready in {time.time() - t:.1f}s")
    (TMP / "data" / "settings.json").write_text(json.dumps({
        "settings": {"folders": [str(C.fx["media_root"])], "snapshotDir": str(TMP / "snaps"), "volume": 30},
        "history": [],
    }), encoding="utf8")
    C.http_port = start_http(C.fx["media_root"])
    C.parts = main.build(sys.argv)
    C.parts.win.setWidth(1440)
    C.parts.win.setHeight(900)
    C.messages = []
    C.parts.engine.message.connect(C.messages.append)
    C.parts.engine.toggleMute()  # silent run
    C.parts.library.rescan()
    pump(1.5)
    C.boot_messages = list(main.QT_MESSAGES)

    keys = [k for k in filter_text.split(",") if k] or [""]
    selected = sorted((f for f in TESTS if any(k in f.__name__ for k in keys)), key=lambda f: f.__name__)
    order = sorted(f.__name__ for f in TESTS)
    ok = 0
    prev = None
    for fn in selected:
        name = fn.__name__
        t0 = time.time()
        CURRENT["test"] = name
        try:
            main.QT_MESSAGES.clear()
            # a share of the battery (tests/e2e_parallel.py) starts a chain without the test that
            # usually runs before it: back to the state the app opens in first
            i = order.index(name)
            if prev is not None and i > 0 and order[i - 1] != prev:
                baseline()
            prev = name
            fn()
            final_picture_check()
            # zero-warning policy: any Qt/QML warning during a test fails it
            check(not main.QT_MESSAGES, "no Qt/QML warnings during the test", "; ".join(main.QT_MESSAGES[:4]))
            RESULTS.append((name, True, ""))
            ok += 1
            print(f"  PASS  {name}  ({time.time() - t0:.1f}s)")
        except Exception as exc:
            detail = str(exc) if isinstance(exc, Fail) else traceback.format_exc()
            RESULTS.append((name, False, detail))
            print(f"  FAIL  {name}  ({time.time() - t0:.1f}s)\n        {detail}")
            e = C.parts.engine
            print(f"        state={e.state} idx={e.currentIndex} queue={[Path(q['path']).name for q in e.queue]} "
                  f"time={e.time}/{e.length} frames={e._frames_seen} playerOpen={C.parts.win.property('playerOpen')} "
                  f"msgs={C.messages[-3:]}")
            if main.QT_MESSAGES:
                print("        qt:", main.QT_MESSAGES[-3:])
            main.QT_MESSAGES.clear()
    if FOCUS_LOSSES:
        print(f"\nnote: window focus was taken by another app and restored {len(FOCUS_LOSSES)}x "
              f"(in {sorted(set(FOCUS_LOSSES))})")
    print(f"\n{ok}/{len(selected)} tests passed")
    if report:
        Path(report).write_text(json.dumps({
            "passed": ok, "total": len(selected), "frozen": FROZEN, "vlc": str(main.VLC_DIR),
            "package": main.package_family(), "about": dict(C.parts.ctl.about) if C.parts else {},
            "results": [{"name": n, "ok": good, "detail": d} for n, good, d in RESULTS],
        }, indent=2, ensure_ascii=False), encoding="utf8")
    sys.stdout.flush()
    # shut down like the real app does (__main__.py runs this on aboutToQuit): unhook the Space hook,
    # stop the quick player and release libVLC, so no native thread is still running mid-teardown
    if C.parts:
        try:
            C.parts.cleanup()
        except Exception:
            traceback.print_exc()
    main.hard_exit(0 if ok == len(selected) else 1)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("-k", default="")
    ap.add_argument("--report", default="")
    a = ap.parse_args()
    run(a.k, a.report or None)
