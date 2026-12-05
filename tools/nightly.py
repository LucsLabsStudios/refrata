"""The night run: the release gate (or, with nothing to release, the same batteries) while nobody
uses the PC. Started by the Windows Task Scheduler (tools/nightly.py --install registers it).

    python tools/nightly.py              # what the scheduled task runs
    python tools/nightly.py --install    # register the task: every night at 02:30
    python tools/nightly.py --uninstall
    python tools/nightly.py --dry        # say what it would do, run nothing

Why at night: the batteries drive real windows, the keyboard focus and the GPU (HDR, RTX, hardware
decoding, timed launches). In Windows Sandbox there is no GPU and the timings mean nothing; on the
PC in use, the test windows came up in front of the person's apps and their typing broke focus tests.

What it does:
1. Waits until the PC has had no keyboard or mouse input for IDLE_MIN minutes (someone up at 2 am
   keeps their PC); gives up at GIVE_UP. A locked session cannot run the tests (its input desktop
   is the sign-in screen): it says so and stops.
2. Keeps the PC and the screen awake while it runs (SetThreadExecutionState).
3. A version not yet on GitHub with its notes in build/notes-<version>.md and a clean tree:
   tools/release.py (build, every battery, publish only if all pass). Otherwise: build and every
   battery, nothing published (a nightly check of main).
4. Writes build/nightly/<date>.log and build/nightly/latest.json, and a Windows notification.
"""
import argparse
import ctypes
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "build" / "nightly"
TASK = "Refrata - testes e lançamento noturnos"
AT = "02:30"
IDLE_MIN = 10          # minutes without input before starting
GIVE_UP = (5, 30)      # still in use at 05:30: skip this night

sys.path.insert(0, str(ROOT / "tools"))


def python_exe() -> str:
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe":    # the task runs windowless; the children need python.exe
        exe = exe.with_name("python.exe")
    return str(exe)


def idle_seconds() -> float:
    class LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]
    li = LASTINPUTINFO(ctypes.sizeof(LASTINPUTINFO), 0)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(li)):
        return 0.0
    return ((ctypes.windll.kernel32.GetTickCount() - li.dwTime) & 0xFFFFFFFF) / 1000.0


def session_locked() -> bool:
    """The input desktop is not the user's ("Default") while the sign-in or lock screen is up."""
    u = ctypes.windll.user32
    h = u.OpenInputDesktop(0, False, 0x0001)   # DESKTOP_READOBJECTS
    if not h:
        return True
    try:
        buf = ctypes.create_unicode_buffer(256)
        n = ctypes.c_uint(0)
        ok = u.GetUserObjectInformationW(h, 2, buf, ctypes.sizeof(buf), ctypes.byref(n))   # UOI_NAME
        return not ok or buf.value.lower() != "default"
    finally:
        u.CloseDesktop(h)


def keep_awake(on: bool):
    ES_CONTINUOUS, ES_SYSTEM, ES_DISPLAY = 0x80000000, 0x00000001, 0x00000002
    ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ((ES_SYSTEM | ES_DISPLAY) if on else 0))


def plan() -> tuple[str, list[str]]:
    """("release", cmd) when a version waits to be published, else ("check", cmd)."""
    import release
    v = release.version()
    notes = ROOT / "build" / f"notes-{v}.md"
    dirty = release.git("status", "--porcelain")
    if notes.exists() and not dirty and not release.released(v):
        return f"release {v}", [python_exe(), "tools/release.py", "--notes-file", str(notes)]
    why = "tem alterações sem commit" if dirty else f"v{v} já publicada" if notes.exists() else f"sem build/notes-{v}.md"
    return f"check ({why})", [python_exe(), "tools/nightly.py", "--check"]


def check() -> int:
    """Build and every battery, as the release gate runs them; nothing is published."""
    import release
    from concurrent.futures import ThreadPoolExecutor
    v = release.version()
    linux = ThreadPoolExecutor(1).submit(release.linux_package, v)
    checks = release.start_source_checks()
    try:
        release.run(sys.executable, "tools/build.py", "--no-msix")
    except subprocess.CalledProcessError:
        return 1
    ok = release.run_tests(sandbox=False, source_checks=checks)
    lin = linux.result()
    if lin:
        release.linux_appimage(v)       # after the Windows batteries, as the release does
    return 0 if ok and lin is not None else 1


def run_night(dry: bool) -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    day = datetime.now().strftime("%Y-%m-%d")
    log_path = OUT / f"{day}.log"
    summary = {"date": day, "started": None, "what": None, "result": None, "log": str(log_path)}

    def finish(result: str, title: str, text: str, code: int) -> int:
        summary["result"] = result
        summary["ended"] = datetime.now().isoformat(timespec="seconds")
        (OUT / "latest.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), "utf8")
        with open(log_path, "a", encoding="utf8") as f:
            f.write(f"\n[nightly] {result}\n")
        if not dry:
            import release
            release.notify(title, text)
        return code

    what, cmd = plan()
    summary["what"] = what
    if dry:
        print(f"would run: {what}: {' '.join(cmd)}; idle now {idle_seconds():.0f} s, locked {session_locked()}")
        return 0
    now = datetime.now()
    if not ((2, 0) <= (now.hour, now.minute) < GIVE_UP):
        # the task fired late (the PC was off at 02:30 and Windows caught up in the morning): never by day
        return finish("skipped: outside the night window", "Refrata: testes noturnos não rodaram",
                      "O PC estava desligado no horário. Tento de novo na próxima noite.", 5)
    # wait for the PC to be left alone; every 5 minutes the log says how long it has been idle, so a
    # night skipped as "in use" shows whether a person or a program kept it busy (on 2026-12-03 the
    # whole 02:30-05:30 window went by without 10 idle minutes)
    last_note = 0.0
    while idle_seconds() < IDLE_MIN * 60:
        now = datetime.now()
        if time.time() - last_note >= 300:
            last_note = time.time()
            with open(log_path, "a", encoding="utf8") as f:
                f.write(f"[nightly] {now:%H:%M}: idle {idle_seconds():.0f} s, waiting for {IDLE_MIN * 60} s\n")
        if (now.hour, now.minute) >= GIVE_UP and now.hour < 12:
            return finish("skipped: the PC was in use", "Refrata: testes noturnos adiados",
                          "O PC estava em uso. Tento de novo na próxima noite.", 3)
        time.sleep(30)
    if session_locked():
        return finish("skipped: the session is locked", "Refrata: testes noturnos não rodaram",
                      "A sessão estava bloqueada: os testes precisam da área de trabalho desbloqueada.", 4)
    summary["started"] = datetime.now().isoformat(timespec="seconds")
    keep_awake(True)
    try:
        with open(log_path, "a", encoding="utf8") as log:
            log.write(f"[nightly] {summary['started']}: {what}\n")
            log.flush()
            code = subprocess.run(cmd, cwd=str(ROOT), stdout=log, stderr=subprocess.STDOUT,
                                  env=dict(os.environ, PYTHONIOENCODING="utf8", PYTHONUNBUFFERED="1"),
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).returncode
    finally:
        keep_awake(False)
    if code == 0:
        msg = "Publicada no GitHub." if what.startswith("release") else "Todas as baterias passaram."
        return finish(f"ok: {what}", f"Refrata: noite ok ({what.split(' (')[0]})", msg, 0)
    return finish(f"FAILED (exit {code}): {what}", "Refrata: falha nos testes noturnos",
                  f"Nada foi publicado. Detalhes em build/nightly/{day}.log", 1)


def install():
    pyw = Path(python_exe()).with_name("pythonw.exe")
    ps = f"""
$a = New-ScheduledTaskAction -Execute '{pyw}' -Argument '"{ROOT / 'tools' / 'nightly.py'}"' -WorkingDirectory '{ROOT}'
$t = New-ScheduledTaskTrigger -Daily -At {AT}
$s = New-ScheduledTaskSettingsSet -WakeToRun -DontStopIfGoingOnBatteries -AllowStartIfOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 5) -MultipleInstances IgnoreNew
$p = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\\$env:USERNAME" -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName '{TASK}' -Action $a -Trigger $t -Settings $s -Principal $p -Force | Out-Null
Get-ScheduledTask -TaskName '{TASK}' | Get-ScheduledTaskInfo | Select-Object TaskName, NextRunTime | Format-List
"""
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True)


def uninstall():
    subprocess.run(["powershell", "-NoProfile", "-Command",
                    f"Unregister-ScheduledTask -TaskName '{TASK}' -Confirm:$false"], check=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--install", action="store_true")
    ap.add_argument("--uninstall", action="store_true")
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--check", action="store_true", help=argparse.SUPPRESS)   # the "nothing to release" night
    a = ap.parse_args()
    os.chdir(ROOT)
    if a.install:
        return install()
    if a.uninstall:
        return uninstall()
    if a.check:
        sys.exit(check())
    sys.exit(run_night(a.dry))


if __name__ == "__main__":
    main()
