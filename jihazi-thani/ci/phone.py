"""Small helpers to use a real Android from the outside: look at the screen, tap by text, take pictures."""
import os, re, subprocess, sys, time, xml.etree.ElementTree as ET

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "out")
os.makedirs(OUT, exist_ok=True)
_log = open(os.path.join(OUT, "log.txt"), "a", encoding="utf-8")
_n = [0]


def say(*a):
    line = " ".join(str(x) for x in a)
    print(line, flush=True)
    _log.write(line + "\n")
    _log.flush()


def adb(*a, timeout=60, raw=False):
    r = subprocess.run(["adb", *a], capture_output=True, timeout=timeout)
    return r.stdout if raw else (r.stdout + r.stderr).decode("utf-8", "replace").strip()


def sh(cmd, timeout=60):
    return adb("shell", cmd, timeout=timeout)


def shot(name):
    _n[0] += 1
    f = "%02d_%s.png" % (_n[0], name)
    data = adb("exec-out", "screencap", "-p", raw=True)
    open(os.path.join(OUT, f), "wb").write(data)
    say("  [shot]", f)


_eye = [None]


def look():
    """The screen as a tree. The quick way first; Android's own slow command when that is not there."""
    try:
        import uiautomator2
        for _ in range(3):
            try:
                if _eye[0] is None:
                    _eye[0] = uiautomator2.connect()
                x = _eye[0].dump_hierarchy()
                if "<node" in x:
                    return x
            except Exception as e:
                say("  looking again:", str(e)[:120])
                _eye[0] = None
                time.sleep(2)
    except ImportError:
        pass
    for _ in range(4):
        sh("rm -f /sdcard/w.xml; uiautomator dump /sdcard/w.xml >/dev/null 2>&1", timeout=40)
        x = adb("exec-out", "cat", "/sdcard/w.xml", raw=True).decode("utf-8", "replace")
        if "<hierarchy" in x:
            return x
        time.sleep(1)
    return ""


def nodes():
    """Everything readable on the screen: (text, x, y, clickable, package)."""
    x = look()
    out = []
    if "<hierarchy" not in x:
        return out
    try:
        root = ET.fromstring(x[x.index("<hierarchy"):])
    except Exception as e:
        say("  dump unreadable", e)
        return []
    for n in root.iter("node"):
        t = n.get("text") or n.get("content-desc") or ""
        m = re.findall(r"-?\d+", n.get("bounds", ""))
        if len(m) == 4 and n.get("package") != "com.android.systemui.navigation":
            l, tp, r, b = map(int, m)
            if r > l and b > tp:
                out.append((t.strip(), (l + r) // 2, (tp + b) // 2, n.get("clickable") == "true", n.get("package"), n.get("resource-id") or ""))
    return out


def texts():
    return [n[0] for n in nodes() if n[0]]


def find(pattern, ns=None, last=False):
    hit = [n for n in (ns if ns is not None else nodes()) if n[0] and re.search(pattern, n[0])]
    return (hit[-1] if last else hit[0]) if hit else None


def wait(pattern, seconds=20, last=False):
    end = time.time() + seconds
    while True:
        ns = nodes()
        n = find(pattern, ns, last)
        ask = find("(?i)send you notifications", ns)
        if ask and not n:                        # Android asks this once for each side; a person says yes
            b = find("^Allow$", ns)
            if b:
                sh("input tap %d %d" % (b[1], b[2]))
                time.sleep(1.5)
                continue
        if n or time.time() > end:
            return n
        time.sleep(1)


def swipe_up():
    w, h = size()
    sh("input swipe %d %d %d %d 350" % (w // 2, h * 3 // 4, w // 2, h // 3))
    time.sleep(1)


def swipe_down():
    w, h = size()
    sh("input swipe %d %d %d %d 350" % (w // 2, h // 3, w // 2, h * 3 // 4))
    time.sleep(1)


def size():
    m = re.findall(r"(\d+)x(\d+)", sh("wm size"))
    return tuple(map(int, m[-1]))


def tap(pattern, seconds=15, scroll=4, last=False):
    """Taps the first thing whose text matches; scrolls down to look for it."""
    n = find(pattern, last=last)
    if not n:
        w = find("isn't responding")
        if w:                                    # an app of the test phone itself, not ours
            say("  a system dialog was in the way:", w[0])
            b = find("^Wait$")
            if b:
                sh("input tap %d %d" % (b[1], b[2]))
                time.sleep(2)
        n = wait(pattern, 3 if scroll else seconds, last)
    k = 0
    while not n and k < scroll:
        swipe_up()
        n = find(pattern, last=last)
        k += 1
    if not n:
        say("  NOT FOUND:", pattern, "| on screen:", " | ".join(texts())[:600])
        return False
    w, h = size()
    if n[2] > h - 60:
        swipe_up()
        n = find(pattern) or n
    say("  tap:", n[0][:60])
    sh("input tap %d %d" % (n[1], n[2]))
    time.sleep(1.2)
    return True


def key(k):
    sh("input keyevent " + k)
    time.sleep(0.8)


def check(name, ok, extra=""):
    say(("PASS " if ok else "FAIL ") + name, extra)
    RESULTS.append((name, bool(ok)))
    return ok


RESULTS = []
