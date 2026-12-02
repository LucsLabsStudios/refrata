"""Linux AppImage: one file that runs on most distributions, libVLC inside.

    python3 tools/build_appimage.py          # after tools/build_linux.py (uses its app folder)
    python3 tools/build_appimage.py --test   # and run it in clean Ubuntu, Fedora and Arch containers

The .deb leans on the distribution's libVLC; an AppImage cannot, so it carries the libVLC and the
VLC plugins of the build machine (Ubuntu 24.04) and the libraries they need, except those every
desktop has and that must come from the system (glibc, the GPU driver's GL, X11/Wayland, fonts,
sound: the AppImage exclude list, which linuxdeploy applies). Plugins Refrata does not use (VLC's
own interfaces, Lua scripts, visualisations, discovery services) stay out.

Built on glibc 2.39: Ubuntu 24.04, Debian 13, Fedora 40, Arch and newer. The file is only kept when
it started and showed a picture in every container (--test); otherwise it is deleted, and the
release goes out with the .deb and the .tar.gz alone.
"""
import os
import shutil
import stat
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from refrata import __version__  # noqa: E402

OUT = ROOT / "dist" / "linux"
WORK = Path(os.environ.get("REFRATA_LINUX_WORK", Path.home() / "refrata-build"))
APPDIR = WORK / "Refrata.AppDir"
TOOLS = WORK / "appimage-tools"
LIBDIR = Path("/usr/lib/x86_64-linux-gnu")
VLC_PLUGINS = LIBDIR / "vlc" / "plugins"
SKIP_PLUGIN_DIRS = {"gui", "lua", "visualization", "services_discovery", "control", "notify", "keystore", "logger"}
TOOL_URLS = {
    "linuxdeploy": "https://github.com/linuxdeploy/linuxdeploy/releases/download/continuous/linuxdeploy-x86_64.AppImage",
    "appimagetool": "https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage",
}
TEST_IMAGES = {
    "ubuntu:24.04": "apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq xvfb xauth libgl1 libegl1 "
                    "libfontconfig1 libxkbcommon0 libxkbcommon-x11-0 libdbus-1-3 >/dev/null",
    "fedora:41": "dnf install -y -q xorg-x11-server-Xvfb xorg-x11-xauth mesa-libGL mesa-libEGL fontconfig "
                 "libxkbcommon-x11 dbus-libs which >/dev/null",
    "archlinux:latest": "pacman -Sy --noconfirm --quiet xorg-server-xvfb xorg-xauth mesa fontconfig libxkbcommon-x11 "
                        "which >/dev/null",
}


def log(msg):
    print(f"[appimage] {msg}", flush=True)


def tool(name: str) -> Path:
    TOOLS.mkdir(parents=True, exist_ok=True)
    path = TOOLS / f"{name}.AppImage"
    if not path.exists():
        log(f"downloading {name}")
        with urllib.request.urlopen(TOOL_URLS[name], timeout=120) as r, open(path, "wb") as f:
            shutil.copyfileobj(r, f)
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


def run_tool(name: str, *args, **kw):
    env = dict(os.environ, APPIMAGE_EXTRACT_AND_RUN="1", NO_STRIP="1", ARCH="x86_64", **kw.pop("env", {}))
    return subprocess.run([str(tool(name)), *map(str, args)], env=env, check=True, **kw)


APPRUN = """#!/bin/sh
# Refrata AppImage: the app, with the libVLC and the VLC plugins that travel with it
HERE="$(dirname "$(readlink -f "$0")")"
export LD_LIBRARY_PATH="$HERE/usr/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export PYTHON_VLC_LIB_PATH="$HERE/usr/lib/libvlc.so.5"
export PYTHON_VLC_MODULE_PATH="$HERE/usr/lib"
export VLC_PLUGIN_PATH="$HERE/usr/lib/vlc/plugins"
export REFRATA_PACKAGE=appimage
exec "$HERE/usr/bin/refrata/refrata" "$@"
"""


def desktop() -> str:
    from refrata.assoc import mime_types
    return ("[Desktop Entry]\nType=Application\nName=Refrata\nGenericName=Media player\n"
            "Comment=Video and music player built on the VLC engine\nExec=refrata %F\nIcon=refrata\n"
            "Terminal=false\nCategories=AudioVideo;Video;Audio;Player;\n"
            f"MimeType={';'.join(mime_types())};\nStartupWMClass=refrata\n")


def build(app: Path) -> Path:
    shutil.rmtree(APPDIR, ignore_errors=True)
    lib = APPDIR / "usr" / "lib"
    (APPDIR / "usr" / "bin").mkdir(parents=True)
    lib.mkdir(parents=True)
    shutil.copytree(app, APPDIR / "usr" / "bin" / "refrata", symlinks=True)
    # libVLC and its core
    for name in ("libvlc.so.5", "libvlccore.so.9"):
        shutil.copy2(LIBDIR / name, lib / name, follow_symlinks=True)
    os.symlink("libvlc.so.5", lib / "libvlc.so")
    # the plugins Refrata uses
    dst = lib / "vlc" / "plugins"
    for d in sorted(VLC_PLUGINS.iterdir()):
        if d.is_dir() and d.name not in SKIP_PLUGIN_DIRS:
            shutil.copytree(d, dst / d.name, symlinks=False)
    for f in VLC_PLUGINS.parent.glob("libvlc_*.so*"):     # helpers some plugins link to (pulse, xcb, vdpau)
        shutil.copy2(f, lib / f.name, follow_symlinks=True)
    plugins = sorted(str(p) for p in dst.rglob("*.so"))
    icon = ROOT / "src" / "refrata" / "resources" / "brand" / "icon-256.png"
    shutil.copy2(icon, APPDIR / "refrata.png")
    (APPDIR / "refrata.desktop").write_text(desktop(), encoding="utf8")
    (APPDIR / "AppRun").write_text(APPRUN, encoding="utf8")
    (APPDIR / "AppRun").chmod(0o755)
    log(f"{len(plugins)} VLC plugins; gathering the libraries they need")
    # the libraries libVLC and the plugins need (the exclude list keeps the system's own ones out);
    # the PyInstaller folder already carries Qt and Python and finds them next to itself
    args = ["--appdir", APPDIR]
    for p in [lib / "libvlc.so.5", lib / "libvlccore.so.9", *plugins, *lib.glob("libvlc_*.so*")]:
        args += ["--deploy-deps-only", p]
    run_tool("linuxdeploy", *args, stdout=subprocess.DEVNULL)
    # the plugin cache, rebuilt for these files (a stale one makes libVLC read every plugin at start)
    gen = LIBDIR / "vlc" / "vlc-cache-gen"
    if gen.exists():
        subprocess.run([str(gen), str(dst)], check=True, env=dict(os.environ, LD_LIBRARY_PATH=str(lib)))
    OUT.mkdir(parents=True, exist_ok=True)
    out = OUT / f"Refrata-{__version__}-x86_64.AppImage"
    if out.exists():
        out.unlink()
    run_tool("appimagetool", "--no-appstream", APPDIR, out, stdout=subprocess.DEVNULL)
    log(f"{out.name}: {out.stat().st_size / 1e6:.0f} MB")
    return out


def test(img: Path) -> bool:
    """Starts the AppImage in clean containers of three distributions, none with VLC installed: it
    must open a video and show its pictures (the app's own --screenshot report)."""
    clip = sorted((Path("/tmp") / "refrata_robust_cache" / "fx").rglob("*.mkv"))
    sample = WORK / "appimage-test"
    shutil.rmtree(sample, ignore_errors=True)
    sample.mkdir(parents=True)
    shutil.copy2(img, sample / "Refrata.AppImage")
    if clip:
        shutil.copy2(clip[0], sample / "clip.mkv")
    else:   # a few seconds of test video made here
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30",
                        "-t", "6", "-pix_fmt", "yuv420p", str(sample / "clip.mkv")], check=True)
    script = ("set -e; {prep}; cd /tmp && cp /pkg/Refrata.AppImage . && chmod +x Refrata.AppImage && "
              "APPIMAGE_EXTRACT_AND_RUN=1 REFRATA_DATA=/tmp/data QT_QPA_PLATFORM=xcb timeout 90 "
              "xvfb-run -a -s '-screen 0 1280x800x24' ./Refrata.AppImage --screenshot /tmp/shot.png --delay 7000 "
              "--log /tmp/app.log /pkg/clip.mkv >/tmp/out.txt 2>&1 || true; "
              "grep -h '\\[shot\\]' /tmp/app.log /tmp/out.txt 2>/dev/null | tail -1; "
              "test -s /tmp/shot.png && echo SHOT-OK || {{ tail -30 /tmp/out.txt; tail -30 /tmp/app.log 2>/dev/null; }}")
    ok = True
    for image, prep in TEST_IMAGES.items():
        r = subprocess.run(["docker", "run", "--rm", "-v", f"{sample}:/pkg:ro", image, "bash", "-c", script.format(prep=prep)],
                           capture_output=True, text=True, timeout=900)
        text = (r.stdout + r.stderr).strip()
        shot = next((ln for ln in text.splitlines() if "[shot]" in ln), "")
        frames = int(shot.split("frames=")[1].split()[0]) if "frames=" in shot else 0
        good = "SHOT-OK" in text and frames > 30
        ok &= good
        log(f"{image}: {'PASS' if good else 'FAIL'}  {shot or text[-1200:]}")
    return ok


def main():
    if not sys.platform.startswith("linux"):
        raise SystemExit("run on Linux (or WSL), after tools/build_linux.py")
    app = WORK / "dist" / "refrata"
    if not (app / "refrata").exists():
        raise SystemExit(f"no app folder at {app}: run tools/build_linux.py first")
    img = build(app)
    if "--test" in sys.argv and not test(img):
        img.unlink()
        raise SystemExit("[appimage] failed in a clean container: the AppImage was removed")


if __name__ == "__main__":
    main()
