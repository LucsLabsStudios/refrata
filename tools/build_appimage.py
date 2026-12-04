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
# what the .deb asks the system for and a desktop has, but a minimal system may lack and the AppImage
# exclude list does not cover: carried inside (found missing in a clean Ubuntu container: libgthread)
CARRY = ["libglib-2.0.so.0", "libgthread-2.0.so.0", "libgobject-2.0.so.0", "libpcre2-8.so.0",
         "libxcb-cursor.so.0", "libxcb-icccm.so.4", "libxcb-image.so.0", "libxcb-keysyms.so.1",
         "libxcb-render-util.so.0", "libxcb-util.so.1", "libxcb-xkb.so.1", "libxkbcommon.so.0",
         "libxkbcommon-x11.so.0",
         # Python's own XML parser: Ubuntu's security update made libpython need expat 2.7
         # (XML_SetHashSalt16Bytes); Fedora 41's older one failed to start it (night of 2026-12-04)
         "libexpat.so.1"]
# libraries every desktop distribution has and that must come from the system (the AppImage
# exclude list, in prefixes): never carried. Anything else a file in the AppImage loads from the
# system is carried (carry_system_deps).
SYSTEM_PREFIXES = ("ld-linux", "libc.so", "libm.so", "libdl.so", "libpthread.so", "librt.so", "libresolv.so",
                   "libutil.so", "libgcc_s.so", "libstdc++.so", "libGL", "libEGL", "libGLX", "libGLdispatch",
                   "libOpenGL", "libdrm", "libgbm", "libX11", "libxcb.so", "libxcb-dri", "libxcb-glx", "libxcb-present",
                   "libxcb-sync", "libxcb-xfixes", "libxcb-randr", "libxcb-shape", "libxcb-shm", "libxcb-render.so",
                   "libXau", "libXdmcp", "libXext", "libXfixes", "libXrender", "libXi", "libXrandr", "libXcursor",
                   "libXinerama", "libXcomposite", "libXdamage", "libXxf86vm", "libwayland", "libfontconfig",
                   "libfreetype", "libharfbuzz", "libasound", "libpulse", "libdbus-1", "libz.so",
                   "libuuid", "libudev", "libsystemd", "libcap.so", "liblzma",
                   "libzstd", "liblz4", "libbz2", "libselinux", "libmount", "libblkid", "libffi", "libcom_err",
                   "libkrb5", "libk5crypto", "libgssapi_krb5", "libkeyutils", "libpng16", "libbrotli")
TOOL_URLS = {
    "linuxdeploy": "https://github.com/linuxdeploy/linuxdeploy/releases/download/continuous/linuxdeploy-x86_64.AppImage",
    "appimagetool": "https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage",
}
# each container gets what a desktop of that distribution has (the libraries the AppImage leaves to
# the system: GL, X11/Wayland, fonts, sound) plus a virtual display, and nothing of VLC
TEST_IMAGES = {
    "ubuntu:24.04": "apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq xvfb xauth libgl1 libegl1 "
                    "libfontconfig1 libxkbcommon0 libxkbcommon-x11-0 libdbus-1-3 libharfbuzz0b libwayland-cursor0 "
                    "libwayland-client0 libwayland-egl1 libxi6 libxcb-shape0 libxinerama1 libxdamage1 libxcursor1 "
                    "libxcomposite1 libxrandr2 libasound2t64 libpulse0 >/dev/null 2>&1",
    "fedora:41": "dnf install -y -q xorg-x11-server-Xvfb mesa-libGL mesa-libEGL fontconfig libxkbcommon-x11 dbus-libs "
                 "harfbuzz libwayland-cursor libwayland-client libwayland-egl libXi libXinerama libXdamage libXcursor "
                 "libXcomposite libXrandr alsa-lib pulseaudio-libs >/dev/null 2>&1",
    "archlinux:latest": "pacman -Sy --noconfirm --quiet xorg-server-xvfb mesa fontconfig libxkbcommon-x11 harfbuzz wayland "
                        "libxi libxinerama libxdamage libxcursor libxcomposite libxrandr alsa-lib libpulse >/dev/null 2>&1",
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
    for name in CARRY:
        if (LIBDIR / name).exists():
            shutil.copy2(LIBDIR / name, lib / name, follow_symlinks=True)
        else:
            log(f"not on this machine, not carried: {name}")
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
    carry_system_deps(lib)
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


def carry_system_deps(lib: Path):
    """Every library a file in the AppImage loads from the system, unless every desktop has it
    (SYSTEM_PREFIXES), goes into usr/lib, until nothing new turns up (found the hard way: the
    PyInstaller folder's sqlite3 module needs the system's libsqlite3, Qt the system's GLib)."""
    internal = APPDIR / "usr" / "bin" / "refrata" / "_internal"
    env = dict(os.environ, LD_LIBRARY_PATH=f"{lib}:{internal}")
    seen, added = set(), 0
    while True:
        new = []
        files = [f for f in APPDIR.rglob("*") if f.is_file() and not f.is_symlink()
                 and (".so" in f.name or f.name == "refrata") and f not in seen]
        if not files:
            break
        for f in files:
            seen.add(f)
            r = subprocess.run(["ldd", str(f)], capture_output=True, text=True, env=env)
            for line in r.stdout.splitlines():
                if "=>" not in line or "not found" in line:
                    continue
                name, path = line.split("=>")[0].strip(), line.split("=>")[1].split("(")[0].strip()
                if not path or path.startswith(str(APPDIR)) or name.startswith(SYSTEM_PREFIXES):
                    continue
                if not (lib / name).exists():
                    shutil.copy2(path, lib / name, follow_symlinks=True)
                    new.append(name)
        added += len(new)
        if not new:
            break
    log(f"{added} more libraries from the system carried")


def test(img: Path) -> bool:
    """Starts the AppImage in clean containers of three distributions, none with VLC installed: it
    must open a video and show its pictures (the app's own --screenshot report)."""
    # a test video: the one the Windows batteries made (seen from WSL), else one made here
    clip = sorted(Path("/tmp/refrata_robust_cache/fx").rglob("*.mkv"))
    if not clip:
        clip = sorted(p for p in Path("/mnt/c/Users").glob("*/AppData/Local/Temp/refrata_robust_cache/fx/**/*.mkv"))
    sample = WORK / "appimage-test"
    shutil.rmtree(sample, ignore_errors=True)
    sample.mkdir(parents=True)
    shutil.copy2(img, sample / "Refrata.AppImage")
    if clip:
        shutil.copy2(clip[0], sample / "clip.mkv")
    else:   # a few seconds of test video made here
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30",
                        "-t", "6", "-pix_fmt", "yuv420p", str(sample / "clip.mkv")], check=True)
    script = ("{{ {prep}; }} || {{ echo PREP-FAILED; exit 1; }}; cd /tmp && cp /pkg/Refrata.AppImage . && chmod +x Refrata.AppImage && "
              "(Xvfb :99 -screen 0 1280x800x24 >/dev/null 2>&1 &) ; sleep 2; "
              "DISPLAY=:99 APPIMAGE_EXTRACT_AND_RUN=1 REFRATA_DATA=/tmp/data REFRATA_VLC_VERBOSE=1 QT_QPA_PLATFORM=xcb "
              "timeout 90 ./Refrata.AppImage --screenshot /tmp/shot.png --delay 7000 "
              "--log /tmp/app.log /pkg/clip.mkv >/tmp/out.txt 2>&1 || true; "
              "grep -h '\\[shot\\]' /tmp/app.log /tmp/out.txt 2>/dev/null | tail -1; "
              "test -s /tmp/shot.png && echo SHOT-OK; "
              # what this system lacks: libraries no file of the AppImage could find, and libVLC's complaints
              "./Refrata.AppImage --appimage-extract >/dev/null 2>&1; cd squashfs-root && "
              "for f in $(find usr -name '*.so*' -type f); do LD_LIBRARY_PATH=usr/lib:usr/bin/refrata/_internal "
              "ldd $f 2>/dev/null | grep 'not found'; done | sort | uniq -c | sort -rn | head -12; "
              "grep -iE 'decoder|avcodec|codec|vout|video output|error|fail|cannot|not found' /tmp/out.txt /tmp/app.log "
              "2>/dev/null | grep -viE 'pulse|dbus' | tail -25")
    # public images need no login: a config without Docker Desktop's credential helper (not on the
    # PATH inside WSL), or pulling a new image fails
    cfg = WORK / "docker-config"
    cfg.mkdir(parents=True, exist_ok=True)
    (cfg / "config.json").write_text("{}", encoding="utf8")
    env = dict(os.environ, DOCKER_CONFIG=str(cfg))
    ok = True
    for image, prep in TEST_IMAGES.items():
        r = subprocess.run(["docker", "run", "--rm", "-v", f"{sample}:/pkg:ro", image, "bash", "-c", script.format(prep=prep)],
                           capture_output=True, text=True, timeout=900, env=env)
        text = (r.stdout + r.stderr).strip()
        shot = next((ln for ln in text.splitlines() if "[shot]" in ln), "")
        frames = int(shot.split("frames=")[1].split()[0]) if "frames=" in shot else 0
        good = "SHOT-OK" in text and frames > 30
        ok &= good
        log(f"{image}: {'PASS' if good else 'FAIL'}  {shot}")
        if not good:
            print(text[-2500:], flush=True)
    return ok


def main():
    if not sys.platform.startswith("linux"):
        raise SystemExit("run on Linux (or WSL), after tools/build_linux.py")
    if "--test-only" in sys.argv:      # the AppImage already built: test it again
        img = OUT / f"Refrata-{__version__}-x86_64.AppImage"
        sys.exit(0 if img.exists() and test(img) else 1)
    app = WORK / "dist" / "refrata"
    if not (app / "refrata").exists():
        raise SystemExit(f"no app folder at {app}: run tools/build_linux.py first")
    img = build(app)
    if "--test" in sys.argv and not test(img):
        img.unlink()
        raise SystemExit("[appimage] failed in a clean container: the AppImage was removed")


if __name__ == "__main__":
    main()
