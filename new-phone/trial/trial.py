#!/usr/bin/env python3
"""Tries the app out on a running device or emulator, by tapping, the way its user does.

What the app promises is not read from its own screens: an ordinary app, Probe, is put into the new phone and asked
what it can reach from there, and the same is asked of it in the main phone.

    trial.py --app app-debug.apk --probe probe-plain-debug.apk --vpn probe-vpn-debug.apk --out <folder> [--server <conf>] [step ...]
"""
import argparse, functools, http.server, json, os, re, shutil, socket, subprocess, sys, tempfile, threading, time, traceback
import xml.etree.ElementTree as ET

US, PROBE, VPN = "app.hatif.jadid", "app.hatif.probe", "app.hatif.probe.vpn"
a = argparse.ArgumentParser()
a.add_argument("--app", required=True)
a.add_argument("--probe", required=True)
a.add_argument("--part", default="", help="a second part of Probe, see part.sh")
a.add_argument("--vpn", required=True)
a.add_argument("--out", required=True)
a.add_argument("--abi", default="", help="which of the app's network cores to run, for an emulator that can run an ARM phone's too")
a.add_argument("--server", help="a WireGuard file; its server must answer http://<its address>:8080 with the caller's address")
a.add_argument("--server-off", default="", help="command that silences the server")
a.add_argument("--server-on", default="", help="command that brings it back")
a.add_argument("--real-vpn", default="", help="the APK of a VPN app people use; only the step real_vpn needs it")
a.add_argument("steps", nargs="*")
args = a.parse_args()
os.makedirs(args.out, exist_ok=True)
results, started = [], time.time()
at_first = {"https": "?"}                                     # what the main phone could reach before anything was done


# ---------------------------------------------------------------- the device

def adb(*c, timeout=60, check=False):
    try:
        r = subprocess.run(["adb", *c], capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        if check:
            raise
        return ""
    if check and r.returncode:
        raise RuntimeError(f"adb {' '.join(c)}: {(r.stdout + r.stderr).decode(errors='replace')[-400:]}")
    return r.stdout.decode(errors="replace")


def sh(command, timeout=60):
    return adb("shell", command, timeout=timeout).replace("\r", "").strip()


def say(*s):
    print(f"[{time.time() - started:6.1f}]", *s, flush=True)


def check(name, ok, detail=""):
    results.append((name, bool(ok), str(detail)))
    say("PASS" if ok else "FAIL", name, "|", str(detail)[:600])
    if not ok:
        shot("FAIL-" + re.sub(r"\W+", "-", name)[:50])
        evidence()
    return ok


told = 0


def evidence(lines=40):
    """What Android itself says when something has gone wrong, for whoever looks for the reason. Not more than once a minute."""
    global told
    if time.time() - told < 60:
        return
    told = time.time()
    for m in re.finditer(r"NetworkAgentInfo\{.*?(?=NetworkAgentInfo\{|\Z)", sh("dumpsys connectivity --short") or sh("dumpsys connectivity"), re.S):
        t, i, c = (re.search(x, m[0]) for x in (r"Transports: (\S+)", r"InterfaceName: (\S+)", r"Capabilities: (\S+)"))
        if t and i and c:
            say("  network:", t[1], i[1], "works" if "VALIDATED" in c[1] else "does not work, says Android")
    say("  bytes in:", counters())
    say("  its processes:", " ".join(sh(f"ps -A -o USER,PID,ETIME,NAME | grep {US}").split()))
    firewall(US)
    log = sh("logcat -d -v time | grep -E '/(NewPhone|PROBE|Vpn|VpnManagerService|AndroidRuntime) *\\(|ActivityManager.*(Start proc|Killing|died|crash).*hatif'"
             " | grep -vE 'I/AndroidRuntime|D/AndroidRuntime'").splitlines()
    ours = re.compile(r"AndroidRuntime\( *(\d+)\)")          # (uiautomator, which reads the screens, crashes on a busy device)
    noise = {m[1] for line in log if (m := ours.search(line)) and "uiautomator" in line}
    for line in [x for x in log if not ((m := ours.search(x)) and m[1] in noise)][-lines:]:
        say("  log:", line[:260])
    # Whether Android itself has gone down meanwhile, and who waited for whom.
    down = sh("for t in watchdog crash; do dumpsys dropbox --print system_server_$t; done 2>/dev/null")
    for line in [x for x in down.splitlines() if re.search(r"^Subject|waiting to lock|^[a-z.]+(Exception|Error)", x)][:25]:
        say("  Android went down:", line.strip()[:260])
    holders = re.findall(r"held by thread (\d+)", down)
    for thread in sorted(set(holders), key=holders.count, reverse=True)[:3]:
        for line in next((b for b in re.split(r"\n\s*\n", down) if re.match(rf'\s*".*tid={thread} ', b)), "").splitlines()[:30]:
            say(f"  whom {holders.count(thread)} waited for:", line.strip()[:200])


def firewall(app):
    """What Android's firewall holds against an app of the new phone. IIF_MATCH on a VPN app: it hears nothing but its own tunnel."""
    kind = (re.search(r"(?:userId|appId)=(\d+)", sh(f"dumpsys package {app}")) or [0, "-"])[1]
    uid = f"{user()}{int(kind):05d}" if kind != "-" and user() else kind
    rules = " ".join(sh(f"dumpsys connectivity trafficcontroller | grep -E '^ *{uid} '; dumpsys netd trafficcontroller 2>/dev/null | grep -E '^ *{uid} '").split())
    say(f"  firewall, {app} ({uid}):", rules or "nothing")
    for line in sh(f"dumpsys connectivity | grep -iE '(package|uid).*{uid}' | grep -iE 'add|remov|replac' | tail -8").splitlines():
        say("    ", line.strip()[:200])
    return "IIF_MATCH" in rules


def shot(name):
    n = f"{len(os.listdir(args.out)):02d}-{name}.png"
    with open(os.path.join(args.out, n), "wb") as f:
        try:
            f.write(subprocess.run(["adb", "exec-out", "screencap", "-p"], capture_output=True, timeout=40).stdout)
        except subprocess.TimeoutExpired:
            pass


class Node(dict):
    @property
    def xy(self):
        x = list(map(int, re.findall(r"-?\d+", self["bounds"])))
        return (x[0] + x[2]) // 2, (x[1] + x[3]) // 2

    @property
    def name(self):
        return self["resource-id"].split("/")[-1]


unread = ""


def ui():
    global unread
    for _ in range(4):
        x = adb("exec-out", "uiautomator dump /dev/tty 2>&1", timeout=40)
        unread = "(unreadable: " + x[:300].strip() + ")"
        if "<hierarchy" in x:
            x = x[x.index("<?xml") if "<?xml" in x else x.index("<hierarchy"):x.rindex("</hierarchy>") + 12]
            try:
                return [Node(n.attrib) for n in ET.fromstring(x).iter("node")]
            except ET.ParseError:
                pass
        time.sleep(0.7)
    return []


def find(what, nodes=None):
    """By resource id, text or description. "~x" finds x inside a text."""
    for n in ui() if nodes is None else nodes:
        if what.startswith("~") and (what[1:] in n["text"] or what[1:] in n["content-desc"]):
            return n
        if what in (n.name, n["text"], n["content-desc"]):
            return n
    return None


def tap(*what, timeout=25, quiet=False):
    end = time.time() + timeout
    while True:
        nodes = ui()
        for w in what:
            n = find(w, nodes)
            if n is not None and n["enabled"] == "true":
                sh("input tap %d %d" % n.xy)
                return n
        if time.time() > end:
            if quiet:
                return None
            raise RuntimeError(f"nothing to tap for {what}; on the screen: {words(nodes)}")
        time.sleep(0.5)


def words(nodes=None):
    nodes = ui() if nodes is None else nodes
    return " / ".join(n["text"] or n["content-desc"] for n in nodes if n["text"] or n["content-desc"])[:700] or unread


def wait(what, timeout=30, every=0.7):
    """Until what() gives something true. What it gave last, either way."""
    end = time.time() + timeout
    while True:
        r = what()
        if r or time.time() > end:
            return r
        time.sleep(every)


def top():
    return (re.search(r"(?:topResumedActivity|mResumedActivity|ResumedActivity)[=:]\s*ActivityRecord\{\S+ (u\d+ \S+)", sh("dumpsys activity activities")) or [0, ""])[1]


def user():
    ids = [int(x) for x in re.findall(r"UserInfo\{(\d+):", sh("pm list users"))]
    return max(ids) if len(ids) > 1 else None


count = 0


def probe(who, do, with_="", timeout=40):
    """Has the ordinary app do something, in the main phone (who = 0) or in the new one."""
    global count
    count += 1
    mark = f"n{count}x{int(time.time())}"
    sh(f"am start --user {who} -n {PROBE}/.Probe --es id {mark} --es do {do}" + (f" --es with '{with_}'" if with_ else ""))

    def answer():
        m = re.search(rf"PROBE\s*(?:\(\s*\d+\))?:?\s*{mark} (\{{.*)", sh("logcat -d -s PROBE:I | tail -20"))
        return m and json.loads(m[1])
    r = wait(answer, timeout, 0.5) or {"error": "the app did not answer; on the screen: " + words()}
    say(f"  probe in user {who}: {do} -> {json.dumps(r, ensure_ascii=False)}")
    return r


def can(r, *ways):
    return all(str(r.get(w, "")).startswith("yes") or w == "names" and re.match(r"\d+\.", str(r.get(w, ""))) for w in ways)


def cannot(r, *ways):
    return "error" not in r and all(str(r.get(w, "")).startswith("no") for w in ways)


def around(r):
    return [k for k in r if k.startswith("around")]


def icon():
    """The app's icon in the main phone."""
    sh("input keyevent KEYCODE_HOME")
    time.sleep(1.5)                                           # (Android goes home a moment later, over whatever has opened since)
    sh(f"am start -n {US}/.MainActivity")


def home():
    """The new phone's home screen."""
    icon()
    if not wait(lambda: find("dock"), 40):
        raise RuntimeError("the new phone did not open: " + top() + " " + words())


def counters():
    r = {}
    for line in sh("cat /proc/net/dev").splitlines():
        m = re.match(r"\s*(\S+):\s*(\d+)(?:\s+\d+){7}\s+(\d+)", line)
        if m:
            r[m[1]] = int(m[2])
    return r


def networks():
    """Name of the interface of each connected network, by kind."""
    r = {}
    for m in re.finditer(r"NetworkAgentInfo\{.*?(?=NetworkAgentInfo\{|\Z)", sh("dumpsys connectivity --short") or sh("dumpsys connectivity"), re.S):
        t, i = re.search(r"Transports: (\w+)", m[0]), re.search(r"InterfaceName: (\S+)", m[0])
        if t and i:
            r.setdefault(t[1], i[1])
    return r


# ---------------------------------------------------------------- the steps

def install():
    adb("install", "-r", "-t", *(["--abi", args.abi] if args.abi else []), args.app, timeout=180, check=True)


crashed = []


def crashes():
    """What has crashed of this app since the last time this was asked. A restart takes Android's own list of them away."""
    crashed.extend(c for c in sh("logcat -d -b crash").split("FATAL EXCEPTION")[1:] if f"Process: {US}," in c and "shell-induced" not in c and c not in crashed)
    return crashed


tight = True                                                  # whether Android may be short of memory of its own: see roomy


def roomy():
    """
    The emulator tells Android 9 and 10 how much memory an app may use when they have already begun to start. Now and then every
    app there has to do with 16 MB, and so has Android itself, which goes down in the middle of its work; no phone is like that.
    Then it is started again, until it knows better.
    """
    global tight
    for _ in range(5):
        tight = False
        mb = probe(0, "room").get("mb", 0)
        if not 0 < mb < 64:
            return
        say(f"  an app may use {mb} MB here, and Android itself too: again")
        start_again()
        wait(lambda: not user() or "RUNNING_UNLOCKED" in state(user()), 90, 1)


def start_again():
    global tight
    tight = True
    crashes()
    adb("reboot")
    time.sleep(8)
    adb("wait-for-device", timeout=240)
    sh("logcat -G 8M")                                        # (what is said while it starts would be gone again soon)
    wait(lambda: sh("getprop sys.boot_completed") == "1", 240, 2)
    for c in ("logcat -G 8M", "input keyevent KEYCODE_WAKEUP", "wm dismiss-keyguard"):
        sh(c)


def prepare():
    for s in ("settings put global hide_error_dialogs 1", "settings put global window_animation_scale 0",
              "settings put global transition_animation_scale 0", "settings put global animator_duration_scale 0",
              "settings put system screen_off_timeout 1800000", "svc power stayon true", "svc wifi enable", "svc data enable",
              "input keyevent KEYCODE_WAKEUP", "wm dismiss-keyguard", "logcat -G 8M"):
        sh(s)
    if (not args.steps or "sim" in args.steps) and not wait(lambda: "CELLULAR" in networks(), 40, 2):
        say("  the emulator has come up without its SIM; again")
        start_again()
        wait(lambda: "CELLULAR" in networks(), 60, 2)
    install()
    if args.part:                                             # as the Play Store installs an app, and claims it for itself
        claims = ["--update-ownership"] if int(sh("getprop ro.build.version.sdk")) >= 34 else []
        adb("install-multiple", "-r", "-t", "-i", "com.android.vending", *claims, args.probe, args.part, timeout=180, check=True)
        say("  Probe is", sh(f"pm path {PROBE}").split(), sh(f"dumpsys package {PROBE} | grep -iE 'installerPackageName|updateOwner'").split())
    else:
        adb("install", "-r", "-t", args.probe, timeout=180, check=True)
    roomy()
    abi = (re.search(r"primaryCpuAbi=(\S+)", sh(f"dumpsys package {US}")) or [0, ""])[1]
    say("device", sh("getprop ro.build.version.release"), sh("getprop ro.product.model"), "| networks", networks(), "| runs", sh("getprop ro.product.cpu.abilist"), "| core", abi)
    check("the network core of the kind asked for is used", not args.abi or abi == args.abi, abi)

    def on_its_modem():
        at_first.update(probe(0, "net"))
        return re.search("wifi|cable", at_first.get("active", "")) and can(at_first, "https", "tcp")
    if not wait(on_its_modem, 40, 2):
        say("  the emulator has come up without a Wi-Fi that works; again")
        start_again()
        wait(on_its_modem, 90, 2)
    check("the main phone is online (before anything)", can(at_first, "https", "tcp"), at_first)


def by_hand(arabic=False):
    """
    Installs the app the way its user does: somebody has sent the file, a touch opens it, and then there are all of
    Android's questions, and Google's.
    """
    read = set()

    def in_arabic():
        """The same window in the user's language, for the README to name its buttons as they are."""
        app = re.search(r"([\w.]+)/", top())
        for language in "ar-EG", "en-US":
            sh(f"cmd locale set-app-locales {app and app[1]} --user 0 --locales {language}")
            time.sleep(4)
            if language != "en-US":
                say("  in Arabic:", words()[:900])
                shot("by-hand-in-arabic")
    folder = tempfile.mkdtemp()
    shutil.copy(args.app, os.path.join(folder, "new-phone.apk"))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(http.server.SimpleHTTPRequestHandler, directory=folder))
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def asks():
        return re.search("packageinstaller|settings|finsky|vending", top().lower())

    def touch():
        probe(0, "open", f"http://10.0.2.2:{server.server_port}/new-phone.apk")
        return wait(asks, 20)
    adb("uninstall", US)
    touch()
    end, seen, touched = time.time() + 300, "", 1
    while time.time() < end:
        nodes = ui()
        now = words(nodes)
        if now != seen:
            say("  Android's window:", now[:400])
            shot("by-hand")
        seen = now
        if arabic and asks() and now not in read:
            read.add(now)
            in_arabic()
            continue
        if any(find(x, nodes) for x in ("Open", "OPEN")):
            break
        if not asks():                                        # some versions end the app that has just been allowed to
            if touched == 4:
                break
            touched += 1
            touch()
            continue
        if find("~Allow from this source", nodes) or find("switch_widget", nodes):
            def allowed():
                return "allow" in sh(f"appops get {PROBE} REQUEST_INSTALL_PACKAGES")
            if not allowed():
                tap("~Allow from this source", "switch_widget")
                if not wait(allowed, 10):
                    say("    not allowed:", sh(f"appops get {PROBE} REQUEST_INSTALL_PACKAGES"))
            if not wait(lambda: "settings" not in top().lower(), 5):        # (Android goes on by itself, or has to be led back)
                sh("input keyevent KEYCODE_BACK")
                time.sleep(2)
            continue
        if "ConsentDialog" in top():                          # (Android 9: "Turn on Play Protect?". Its buttons cannot be read)
            w, h = map(int, re.findall(r"(\d+)x(\d+)", sh("wm size"))[-1])
            sh(f"input tap {w * 54 // 100} {h * 597 // 1000}")
            time.sleep(3)
            continue
        n = find("~Install without scanning", nodes)
        if n is not None:                                     # the last line of a longer text
            x1, y1, x2, y2 = map(int, re.findall(r"-?\d+", n["bounds"]))
            sh(f"input tap {(x1 + x2) // 2} {y2 - 30 if y2 - y1 > 200 else (y1 + y2) // 2}")
            time.sleep(3)
            continue
        for b in ("Only this time", "Settings", "SETTINGS", "Continue", "CONTINUE", "More details", "Install anyway", "Install", "INSTALL", "Don’t send", "Don't send"):
            n = find(b, nodes)
            if n is not None and n["enabled"] == "true":
                sh("input tap %d %d" % n.xy)
                break
        time.sleep(1.5)
    tap("Open", "OPEN", timeout=5, quiet=True)
    server.shutdown()
    if not check("the file can be installed by hand, and opened", wait(lambda: US in top() and find("create"), 30), top() + " " + words()):
        for line in sh("logcat -d | grep -iE 'PackageInstaller|InstallSta|InstallStart|Verif' | tail -30").splitlines():
            say("  installer:", line[:240])
        install()


def by_hand_in_arabic():
    by_hand(True)


# Phones differ: name, how to make this one into such a phone, and how to undo it.
SMALL = "small", ("wm size 720x1280", "wm density 320", "settings put system font_scale 1.3"), ("settings put system font_scale 1.0", "wm density reset", "wm size reset")
DARK = "dark", ("cmd uimode night yes",), ("cmd uimode night no",)
SIDEWAYS = ("sideways", ("settings put system accelerometer_rotation 0", "settings put system user_rotation 1", "wm set-user-rotation lock 1; wm user-rotation lock 1"),
            ("settings put system user_rotation 0", "wm set-user-rotation lock 0; wm user-rotation lock 0"))


def turned_into(phone):
    """Runs the body of a "for" once on such a phone, and gives its name."""
    name, on, off = phone
    for c in on:
        sh(c)
    time.sleep(4)
    try:
        yield name
    finally:
        for c in off:
            sh(c)
        time.sleep(4)


def fits(*what):
    """Whether all of these can be seen and tapped without scrolling."""
    nodes = ui()
    found = [find(w, nodes) for w in what]
    h = max([int(n["bounds"].split(",")[-1].rstrip("]")) for n in nodes] or [0])
    boxes = [list(map(int, re.findall(r"-?\d+", n["bounds"]))) if n else None for n in found]
    fits.last = f"{h} high, {boxes}"
    if sh("getprop ro.build.version.sdk") == "31":            # (what lies under a line of its own is cut off there, in the report only)
        return all(boxes)
    return all(b and b[3] - b[1] > 20 and b[3] <= h for b in boxes) and boxes


fits.last = ""


def reach(what):
    """Scrolls down until it is on the screen."""
    blind = sh("getprop ro.build.version.sdk") == "31"        # (see "fits")
    for k in range(6):
        if fits(what) and not (blind and k < 2):
            return
        w, h = (max(int(n["bounds"].rstrip("]").split("[")[-1].split(",")[k]) for n in ui()) for k in (0, 1))
        sh(f"input swipe {w // 2} {h * 3 // 4} {w // 2} {h // 4} 300")
        time.sleep(1)


def looks():
    for phone in SMALL, DARK, SIDEWAYS:
        for name in turned_into(phone):
            home()
            wait(shown, 30)
            check(f"{name}: the home screen has room for the address and the buttons", wait(lambda: fits("clock", "address", "dock"), 20), words())
            shot(f"{name}-home")
            reach("Probe")
            shot(f"{name}-home-below")
            tap("Probe")
            check(f"{name}: and every app can be reached and opens", wait(lambda: f"u{user()} {PROBE}" in top(), 20), top() + " " + words())
            home()
            tap("أضف تطبيقًا")
            wait(lambda: find("copy"), 10)
            check(f"{name}: so has the sheet for adding apps", find("store") and find("copy") and find("file"), words())
            shot(f"{name}-add")
            sh("input keyevent KEYCODE_BACK")
            address_screen()
            wait(shown, 20)
            shot(f"{name}-address")
            settings()
            reach("delete")
            tap("delete")
            check(f"{name}: and the question before deleting", wait(lambda: fits("yes", "no"), 10), fits.last + " " + words())
            shot(f"{name}-ask")
            tap("no")


def given_up():
    """Android's own screens end without a new phone, as on a device that cannot do it. The user is not left alone with that."""
    icon()
    wait(lambda: find("create"), 30)
    for title, times in ("هاتف جديد داخل هاتفك", "once"), ("هاتفك يرفض إنشاء مساحة جديدة", "twice"):
        tap("create")
        wait(lambda: "provisioning" in top() or "clouddpc" in top(), 30)
        time.sleep(3)
        for _ in range(8):
            sh("input keyevent KEYCODE_BACK")
            time.sleep(1)
            if f"{US}/.SetupActivity" not in top():           # (it may ask whether to stop)
                say("  Android's screen:", top(), words()[:200])
                tap("Stop", "Yes", "OK", "Ok", "Cancel setup", timeout=2, quiet=True)
            if wait(lambda: f"{US}/.SetupActivity" in top(), 4):
                break
        check(f"given up {times}, the user is told what to do", wait(lambda: find(title) and find("أعد المحاولة"), 15), words())
        shot("given-up")
    sh("input keyevent KEYCODE_HOME")
    sh(f"am force-stop {US}")                                 # (closed, and opened again another time)


def clock():
    """What the device's own clock says."""
    return float(sh("date +%s") or 0)


def opened(since):
    """How long after that the new phone's home screen was there. (Reading the screen of a busy device takes long.)"""
    lines = [x.split(None, 1) for x in sh("logcat -d -v epoch | grep -E 'NewPhone|Displayed .*(hatif|provisioning)|START u.*hatif|Start proc.*hatif|"
                                          "[Ll]ong monitor contention|Slow (dispatch|delivery|operation)' | cut -c1-260").splitlines()]
    lines = [(float(t) - since, what) for t, what in lines if float(t) >= since]
    took = next((t for t, what in lines if re.search(r"NewPhone *: open$", what)), None)
    if took is None or took > 10:
        for t, what in lines[:40]:
            say(f"  after {t:.1f} s:", what)
    return took


ONWARD = ("Accept & continue", "Accept and continue", "I agree", "Agree", "Agree and continue", "Continue", "Next", "Set up", "Done", "Got it", "OK")


def onward(nodes, before=lambda b: None):
    """Presses what leads on in Android's own screens, if there is anything."""
    if words(nodes).startswith("(unreadable") and "managedprovisioning" in top():
        # On Android 9 a picture there never stands still, and nothing beside it can be read. Its button is here:
        w, h = map(int, re.findall(r"(\d+)x(\d+)", sh("wm size"))[-1])
        sh(f"input tap {w // 2} {h * 67 // 100}")
    for b in ONWARD:
        n = find(b, nodes)
        if n is not None and n["enabled"] == "true":
            before(b)
            sh("input tap %d %d" % n.xy)
            return True
    return False


class Patience:
    """
    True for so many seconds, and for longer while Android is still converting its own apps, as it does for some minutes after a
    start: whoever wants to add an app then, or a whole phone, has to wait until it is done.
    """
    def __init__(self, seconds):
        self.end = time.time() + seconds
        self.last = self.end + 900

    def __bool__(self):
        if self.end < time.time() < self.last and wait(lambda: sh("pidof dex2oat dex2oat32 dex2oat64"), 5, 1):
            say("  Android is still busy with its own apps")
            self.end = time.time() + 60
        return time.time() < self.end


class Android:
    """
    Before version 12 it goes down itself when converting a single app takes it more than ten minutes, and removes what there
    was of a new phone. Its user finds the home screen then, and begins once more.
    """
    def __init__(self):
        self.process = sh("pidof system_server")

    def went_down(self):
        now = sh("pidof system_server")
        if now == self.process:
            return False
        say("  Android itself has gone down in the middle of it, and the user begins once more")
        wait(lambda: "auncher" in top(), 300, 2)
        self.process = sh("pidof system_server")
        icon()
        if wait(lambda: find("create") or find("dock"), 90) and find("create"):
            tap("create")
        return True


def create(briefly=False, hard=False):
    icon()
    n = wait(lambda: find("create"), 30)
    if not n:
        say("  ", sh("logcat -d -s ActivityTaskManager NewPhone AndroidRuntime:E | tail -40"))
    check("the first screen", n and "أنشئ" in n["text"], words())
    shot("first-screen")
    if not args.real_vpn and not briefly:
        for phone in SMALL, DARK, SIDEWAYS:
            for name in turned_into(phone):
                for _ in range(3):                            # (Android's home screen may come to the front again, for its new size)
                    icon()
                    ok = wait(lambda: fits("title", "create"), 20) or name == "sideways" and find("title")
                    if ok:
                        break
                check(f"{name}: the first screen fits", ok, fits.last + " " + words())
                shot(f"{name}-first-screen")
    icon()
    wait(lambda: find("create"), 30)
    tap("create")
    busy, pressed, then, sdk = None, time.time(), clock(), int(sh("getprop ro.build.version.sdk"))
    more, last, android = Patience(900 if hard else 360), "", Android()

    def load(b):
        nonlocal busy
        if b == "Next" and sdk < 31 and not busy and (hard or not briefly):
            # A device in its first minutes updates its own apps, and until that is done whoever changes anything about apps has to wait.
            say("  and now the device is busy with its apps")
            busy = subprocess.Popen(["adb", "shell", "time cmd package compile -m speed -f com.android.chrome"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            time.sleep(1)
    while more:
        nodes = ui()
        if find("dock", nodes):
            break
        if android.went_down():
            more, pressed, then = Patience(360), time.time(), clock()
            continue
        now = words(nodes)
        if now != last and "managedprovisioning" in top():
            say("  Android's screen:", now[:300])
            shot("android-creates")
        last = now
        if re.search(r"Can.t (set up|add|create)", now):
            break
        if find("أنشئ الهاتف الجديد", nodes) and time.time() - pressed > 20:
            say("  nothing has happened; the button once more")
            for line in sh("logcat -d -v time | grep -E 'NewPhone|START u0|InputDispatcher|ManagedProvisioning' | tail -30 | cut -c1-240").splitlines():
                say("   ", line)
            tap("create")
            pressed, then = time.time(), clock()
        if onward(nodes, load):
            pressed, then = time.time(), clock()
        time.sleep(1)
    took = opened(then) or time.time() - pressed
    say(f"  opened {took:.0f} s after the last button")
    if busy:
        check("it opens soon, however busy the device is", took < 25 and find("dock"), f"{took:.0f} s, done with its apps: {busy.poll() is not None}")
    if not check("the new phone was created and opened", find("dock") and user(), f"user {user()}, {top()} {words()}"):
        for c in (f"settings --user {user()} get secure android_id 2>&1 | head -c 500", "dumpsys user | grep -nE 'UserInfo|no_debugging'",
                  "dumpsys window | grep -iE 'mCurrentFocus|mFocusedApp'",
                  "logcat -d -v time | grep -iE 'dex2oat|DexOpt|installd|UserManagerService' | tail -30 | cut -c1-240"):
            say("  ", c, "\n", sh(c))
    wait(lambda: find("choose"), 10)
    shot("new-phone")
    check("Android locks its internet from the start", carried_by() == (US, "1"), carried_by())
    check("the card names the modem's address, the one to stay away from", wait(lambda: (find("modem") or {}).get("text") == at_first["https"].split()[-1], 30), words())
    shot("new-phone-modem")


def flags():
    """What Android has noted about the new phone. 0x10: that it has started once."""
    m = re.search(rf"UserInfo\{{{user()}:.*:([0-9a-f]+)\}}", sh("pm list users"))
    return int(m[1], 16) if m else 0


def story(lines=45):
    """What Android did with its screens, step by step."""
    for line in sh("logcat -b events -d -v time | grep -E '^.{18} ./(wm|am)_' | grep -E 'hatif|Confirm(Lock|Device)|WorkLock|_task_(removed|to_front)'"
                   f" | tail -{lines} | cut -c1-210").splitlines():
        say("  events:", line)
    for line in sh("logcat -d -v time | grep -E 'START u|Background activity|SendIntentException|ActivityTaskManager.*(Abort|blocked)' | grep -vE 'adbd'"
                   f" | tail -{lines // 2} | cut -c1-400").splitlines():
        say("  starts:", line)


def close_everything():
    """What the user does with the list of the last apps, and more: neither this app nor Android's own screens for it go on."""
    for app in {US, *re.findall(r"^\s*\*?\s*(com\.[\w.]*(?:managedprovisioning|clouddpc))$", sh("pm list packages | sed 's/package://'"), re.M)}:
        sh(f"am force-stop --user 0 {app}")


def cut_short():
    """
    In the middle of it the user closes everything; or the device starts again, its battery empty. The new phone is there by
    then, but Android has told nobody, and shows it to no app. The icon still has to lead into it.
    """
    def lives():
        u = user()
        return u and "RUNNING_UNLOCKED" in state(u)
    for how in "closed", "restarted":
        icon()
        wait(lambda: find("create"), 30)
        tap("create")
        more, android = Patience(300), Android()
        while not lives() and more:
            nodes = ui()                                      # (that takes a while)
            if android.went_down():
                more = Patience(300)
                continue
            if not lives() and onward(nodes):
                wait(lives, 6, .2)
        done = sh("logcat -d | grep -c 'START u.*PROVISIONING_SUCCESSFUL'")
        say(f"  {how}: user {user()} {state(user())}, over {top()}, said to be done {done} times")
        if how == "closed":
            close_everything()
        else:                                                 # (Android notes only some seconds later that it has started it once: see cut_off)
            wait(lambda: flags() & 0x10, 60)
            time.sleep(5)
            start_again()
        icon()
        shot("cut-short")
        check(f"{how} in the middle of it, and the icon still leads into the new phone", wait(lambda: find("dock"), 90), top() + " " + words())
        shot("cut-short")
        check("its internet is locked", carried_by() == (US, "1"), carried_by())
        for line in sh("logcat -d -v time | grep -E 'NewPhone|Start proc.*hatif.jadid/u1|User 1[0-9] state|PROVISIONING_SUCCESSFUL|has no Vpn'").splitlines()[-14:]:
            say("  log:", line[:200])
        delete()


def by_accounts(goal):
    """The user's way from where the app's button leads to `goal`, as the app says: the accounts, and there the part for work."""
    been, high = set(), int(re.findall(r"\d+x(\d+)", sh("wm size"))[-1])
    for _ in range(16):
        nodes = ui()
        for step in [goal] + [s for s in ("~ccounts and backup", "Work", "Manage accounts") if s not in been]:
            n = find(step, nodes)
            if n is not None and n.xy[1] < high * .9:         # (not under the buttons of the device)
                sh("input tap %d %d" % n.xy)
                time.sleep(2)
                if step == goal:
                    return True
                been.add(step)
                break
        else:
            sh("input swipe 300 1300 300 700 300")
            time.sleep(1.5)
    return False


def to_the_switch():
    return by_accounts("~ork profile settings") and wait(lambda: the_switch() and not find("~emove work profile"), 10)


def the_switch(nodes=None):
    """The first one on the page is the one for the new phone."""
    return next((n for n in nodes or ui() if n["checkable"] == "true" or "switch" in n["resource-id"].lower()), None)


def switch(what):
    n = the_switch()
    if n is None:
        return False
    sh("input tap %d %d" % n.xy)
    time.sleep(2)
    for b in "Turn off", "TURN OFF", "OK":
        if tap(b, timeout=.5, quiet=True):
            break
    return wait(lambda: bool(flags() & 0x80) == (what == "off"), 20)


def accounts():
    """The app's button leads to Android's page of accounts. Whether the words there are the ones that this app uses, can be read below."""
    tap("create")
    check("the button leads into Android's settings", wait(lambda: "settings" in top().lower(), 15), top() + " " + words())
    if int(sh("getprop ro.build.version.sdk")) < 33:
        return
    for language in "ar-EG", "en-US":
        sh(f"cmd locale set-app-locales com.android.settings --user 0 --locales {language}")
        time.sleep(4)
        if language == "ar-EG":
            tap("تطبيقات العمل", "ملف العمل", timeout=5, quiet=True)
            time.sleep(2)
        say(f"  Android's settings, {language}:", words())
        shot("accounts")


def by_switch(why):
    """The new phone is there, and Android has not started it. The user does what this app says: at the very last, removes it."""
    there = lambda: find("dock") or find("هاتفك الجديد ناقص")
    icon()
    if not check(f"{why}: the user is told what to do", wait(lambda: find("~لم يبدأ أندرويد الهاتف الجديد") or find("dock"), 60), top() + " " + words()):
        return
    if find("dock"):
        return say("  Android has started it")
    shot("not-started")
    accounts()
    check("and from there it is not far to its switch", to_the_switch(), top() + " " + words())
    shot("not-started-switch")
    off = switch("off")
    on = switch("on")
    shot("not-started-switch")
    check("it can be switched off and on there", off and on, f"{off} {on} {flags():x} {words()}")
    icon()
    if int(sh("getprop ro.build.version.sdk")) == 34 and not wait(there, 30):
        say(f"  Android 14 only takes the apps away with its switch, and starts nothing; noted {flags():x}")
        start_again()
        icon()
        if not wait(there, 60) and not flags() & 0x10:        # (one that has never been ready is not started again)
            return take_away()
    if not check("and then the icon leads into it", wait(there, 60), top() + " " + words()):
        for line in sh("logcat -d -v time | grep -E 'UserController|UserManager|ActivityManager.*[Uu]ser|QuietMode|User 1[0-9]' | grep -v 'Start proc' | tail -40 | cut -c1-260").splitlines():
            say("  user:", line)
    check("its internet is locked", wait(lambda: carried_by() == (US, "1"), 15), carried_by())


def by_removal():
    """What Android has left behind will never start, and no app can see or remove it. The user does what this app says."""
    if not check("the user is told what was left, and where to remove it", find("~وبقي منه ملف ناقص"), words()):
        return
    if int(sh("getprop ro.build.version.sdk")) < 37:
        return take_away()
    # Android 17 has a page for it no more, until it is one that works.
    for name in turned_into(SMALL):
        check(f"{name}: so much to say fits too", wait(lambda: find("~وإذا لم تجد قسم العمل"), 100) and fits("title", "create"), fits.last + " " + words())
        shot(f"{name}-left-behind")
    check("and what to do when it is not to be found there", wait(lambda: find("~وإذا لم تجد قسم العمل"), 100), words())
    shot("left-behind")
    elsewhere(PRIVATE)


def take_away():
    """From the app's button to Android's own page, and there the new phone is taken away."""
    shot("left-behind")
    accounts()
    check("and from there it is not far to its removal", by_accounts("~emove work profile"), top() + " " + words())
    shot("left-behind")
    tap("Delete", "DELETE", "Remove", timeout=10, quiet=True)
    check("it can be removed there", wait(lambda: user() is None, 60, 1), top() + " " + words())
    icon()
    check("and the app offers to create one again", wait(lambda: find("أنشئ الهاتف الجديد"), 20), words())


def pages():
    """Where this Android has its own switch for the new phone, and what it calls it: for whoever writes the words of this app."""
    sdk = int(sh("getprop ro.build.version.sdk"))
    for language in ("en-US", "ar-EG") if sdk >= 33 else ("en-US",):
        if sdk >= 33:
            sh(f"cmd locale set-app-locales com.android.settings --user 0 --locales {language}")
        for page in "SYNC_SETTINGS", "MANAGED_PROFILE_SETTINGS", "USER_SETTINGS", "SETTINGS":
            sh("am force-stop com.android.settings")
            say(f"  {page}:", sh(f"am start -a android.settings.{page} 2>&1").strip()[-160:])
            time.sleep(4)
            shot("page")
            for _ in range(5 if page == "SETTINGS" else 1):
                say(f"  {page}, {language}:", top(), words())
                if page == "SETTINGS":
                    sh("input swipe 300 1500 300 600 300")
                    time.sleep(1.5)
        for title in "~asswords", "~كلمات المرور", "~ccounts", "~الحسابات":
            sh("am force-stop com.android.settings")
            sh("am start -a android.settings.SETTINGS")
            time.sleep(3)
            for _ in range(6):
                if tap(title, timeout=1, quiet=True):
                    time.sleep(3)
                    say(f"  under {title}, {language}:", top(), words())
                    if tap("Work", "العمل", timeout=2, quiet=True):
                        time.sleep(2)
                        say("    and its part for work:", words())
                    sh("input swipe 300 1500 300 500 300")
                    time.sleep(1.5)
                    say("    and further down:", words())
                    shot("page")
                    break
                sh("input swipe 300 1500 300 900 300")
                time.sleep(1)
    sh("cmd statusbar expand-settings")
    time.sleep(3)
    say("  from the top of the screen:", words())
    shot("page")
    sh("cmd statusbar collapse")


def by_android():
    """Android has stopped the new phone, or not started it: see by_switch."""
    u = user()
    sh(f"am stop-user -w -f {u}", timeout=90)
    wait(lambda: not re.search("RUNNING|STOPPING", state(u)), 100)
    by_switch("it does not run")
    check("and it is online by itself", wait(lambda: can(probe(u, "net"), "https"), 60, 2), state(u))


def look_around():
    """What this Android shows of one that was left behind, wherever a user may look for it. For whoever writes the words of this app."""
    u, high = user(), int(re.findall(r"\d+x(\d+)", sh("wm size"))[-1])
    say("  there is:", sh("dumpsys user | grep -A3 'UserInfo{1'").replace("\n", " / ")[:600])
    say("  its owner:", sh("dumpsys device_policy | grep -iE 'owner|User 1[0-9]|admin=' | head -20").replace("\n", " / ")[:900])

    def begin():
        sh("am force-stop com.android.settings")
        sh("am start -a android.settings.SETTINGS")
        time.sleep(3)

    def go(x):
        for _ in range(8):
            n = find(x)
            if n is not None and n.xy[1] < high * .9:
                sh("input tap %d %d" % n.xy)
                time.sleep(3)
                return True
            sh("input swipe 300 1300 300 700 300")
            time.sleep(1)

    def page(name, *way, deep=2):
        begin()
        for x in way:
            if not go(x):
                return say(f"  {name}: no way to {x}", words())
        for _ in range(deep):
            say(f"  {name}:", top(), words())
            shot("look")
            sh("input swipe 300 1500 300 600 300")
            time.sleep(1.5)

    page("accounts", "~ccounts and backup", "~anage accounts", deep=1)
    for way in ("-n com.android.settings/.DeviceAdminSettings", "-n com.android.settings/.Settings\\$DeviceAdminSettingsActivity",
                "-a android.settings.MANAGED_PROFILE_SETTINGS"):
        sh("am force-stop com.android.settings")
        say(f"  {way}:", sh(f"am start {way} 2>&1").strip()[-200:])
        time.sleep(4)
        say("   ", top(), words())
        shot("look")
        n = find("هاتف جديد")
        if n is not None:
            sh("input tap %d %d" % n.xy)
            time.sleep(4)
            say("    its page:", top(), words())
            shot("look")
            for b in "~emove work profile", "~eactivate":
                if tap(b, timeout=2, quiet=True):
                    time.sleep(3)
                    say(f"    after {b}:", top(), words())
                    shot("look")
    page("special access", "Apps", "~pecial app access", "~evice admin", deep=1)
    say("  and the user is still", u, state(u))
    sh(f"am start-user {u}")
    time.sleep(30)
    say("  started by hand:", state(u), f"{flags():x}")
    icon()
    time.sleep(10)
    say("   ", top(), words())
    shot("look")


def cut_and_look():
    """As in cut_at_once, and then what is there to be seen of it."""
    icon()
    wait(lambda: find("create"), 30)
    tap("create")
    end = time.time() + 300
    lives = lambda: user() and "RUNNING" in state(user())
    while time.time() < end and not lives():
        nodes = ui()
        if not lives() and onward(nodes):
            wait(lives, 6, .2)
    say(f"  user {user()} {state(user())}, noted {flags():x}")
    start_again()
    say(f"  user {user()} {state(user())}, noted {flags():x}")
    look_around()


def removed():
    """The very last thing the app says, when Android will not start the new phone: it is removed in Android's own settings."""
    u = user()
    sh(f"am stop-user -w -f {u}", timeout=90)
    wait(lambda: not re.search("RUNNING|STOPPING", state(u)), 100)
    icon()
    if not check("it does not run, and the user is told where it can be removed", wait(lambda: find("~فأزل ملف العمل"), 60), top() + " " + words()):
        return
    for name in turned_into(SMALL):
        check(f"{name}: so much to say fits too", wait(lambda: find("~فأزل ملف العمل") and fits("title", "create"), 60), fits.last + " " + words())
        shot(f"{name}-not-started")
    wait(lambda: find("~فأزل ملف العمل"), 60)
    take_away()


def cut_at_once():
    """The device starts again in the very moment in which the new phone was there. Android then does not start it any more by itself."""
    def lives():
        u = user()
        return u and "RUNNING_UNLOCKED" in state(u)
    icon()
    wait(lambda: find("create"), 30)
    tap("create")
    end = time.time() + 300
    while time.time() < end and not lives():
        nodes = ui()
        if not lives() and onward(nodes):
            wait(lives, 6, .2)
    say(f"  user {user()} {state(user())}, noted {flags():x}")
    start_again()
    say(f"  user {user()} {state(user())}, noted {flags():x}")
    icon()
    wait(lambda: find("dock") or find("~لم يبدأ أندرويد الهاتف الجديد") or find("~وبقي منه ملف ناقص"), 100)
    if find("~وبقي منه ملف ناقص"):
        return by_removal()
    if find("dock"):
        say("  it has started all the same")
    else:
        by_switch("restarted at once")
        if user() is None:
            return
    if find("هاتفك الجديد ناقص"):                              # (Android has not given the apps in it their rights)
        delete_broken()
    else:
        delete()


def broken():
    """
    Android has left the new phone without the rights every app has: seen once, on Android 13, after a restart in the second of its
    birth. Here they are taken away on purpose, which only an image that lets adb be root allows.
    """
    u = user()
    say("  ", adb("root").strip())
    time.sleep(5)
    adb("wait-for-device")
    f = f"/data/misc_de/{u}/apexdata/com.android.permission/runtime-permissions.xml"
    say("  ", sh(f"ls -lZ {f}; head -c 600 {f}"))
    sh("stop")
    time.sleep(3)
    text = adb("exec-out", f"cat {f}")
    text = re.sub(r"<(package|shared-user) [^>]*/>|<(package|shared-user) .*?</\2>", "", text, flags=re.S)
    subprocess.run(["adb", "shell", f"cat > {f}"], input=text.encode(), timeout=60)      # (it stays the file it was, with its owner)
    say("  ", sh(f"ls -lZ {f}; head -c 600 {f}"))
    start_again()
    wait(lambda: "RUNNING_UNLOCKED" in state(u), 90, 1)
    say("  its rights:", sh(f"dumpsys package {US} | sed -n '/User {u}:/,/^$/p' | head -30").replace("\n", " / ")[:900])
    icon()
    if not check("the user is told that it is not whole", wait(lambda: find("هاتفك الجديد ناقص"), 60), top() + " " + words()):
        return
    delete_broken()


def delete_broken():
    shot("broken")
    tap("create")
    time.sleep(1)
    shot("broken")
    tap("yes")
    check("it can be deleted there", wait(lambda: user() is None, 60, 1), top() + " " + words())
    icon()
    check("and the app offers to create one again", wait(lambda: find("أنشئ الهاتف الجديد"), 20), words())
    check("nothing of it has crashed", not crashes(), "")


def cut_off():
    """
    The device goes down right at the start of it, and what Android had begun with never starts. No app can see or remove
    that. The user has to be told the truth, and get on by what it says.
    """
    sdk = int(sh("getprop ro.build.version.sdk"))
    icon()
    wait(lambda: find("create"), 30)
    tap("create")
    end = time.time() + 300
    while time.time() < end and user() is None:
        if onward(ui()):
            wait(user, 20, .1)
    if sdk < 31:
        close_everything()                                    # (there it is one of Android's apps that does it step by step)
    else:
        sh("am restart", timeout=60)
        time.sleep(15)
        wait(lambda: "auncher" in top(), 200, 2)
        sh("input keyevent KEYCODE_WAKEUP")
        sh("wm dismiss-keyguard")
    u = user()
    say("  left behind:", u, state(u) if u else "", sh("dumpsys user | grep -A1 'UserInfo{1'"))
    icon()
    time.sleep(6)
    shot("cut-off")
    say("  what the user sees:", words())
    def settled():
        nodes = ui()                                          # (one of Android's own screens may still be over it)
        return any(find(x, nodes) for x in ("dock", "~وبقي منه ملف ناقص", "أنشئ الهاتف الجديد")) or onward(nodes) and False
    if wait(settled, 100) and find("dock"):
        say("  it has got ready by itself")
        check("its internet is locked", carried_by() == (US, "1"), carried_by())
        return
    if sdk >= 31:
        by_removal()
    tap("create")
    end = time.time() + 300
    while time.time() < end and not find("dock"):
        nodes = ui()
        say("  Android's screen:", top(), words(nodes)[:200])
        if not onward(nodes):
            tap("Delete", "Remove", timeout=1, quiet=True)
        time.sleep(1.5)
    check("and then a new phone can be created", find("dock"), top() + " " + words())
    check("its internet is locked", carried_by() == (US, "1"), carried_by())
    shot("cut-off")


def births(rounds=5, hard=False):
    """Created again and again while the device is busy with something else. It must never open before its internet is locked."""
    for _ in range(rounds):
        delete()
        load = subprocess.Popen(["adb", "shell", f"for i in $(seq {8 if hard else 3}); do timeout 300 sh -c 'while :; do :; done' & done; wait"],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        create(briefly=True, hard=hard)
        sh("pkill -f 'while :'")
        load.kill()
        for line in sh("logcat -d -v time | grep -E 'NewPhone.*(locked after|busy for)|has no Vpn configuration|User 1[0-9] state'").splitlines()[-10:]:
            say("  lock:", line[:200])


def overload():
    """The same beyond what a device bears, its installer busy for minutes. This app must not be what brings Android down."""
    for _ in range(3):
        before = sh("pidof system_server")
        births(1, hard=True)
        check("Android itself stays up", sh("pidof system_server") == before, "")


def carried_by():
    """The app Android ties the new phone's internet to, and whether it blocks everything else."""
    return tuple(sh(f"settings --user {user()} get secure {k}") for k in ("always_on_vpn_app", "always_on_vpn_lockdown"))


def add_sheet():
    home()
    for _ in range(3):
        tap("أضف تطبيقًا")
        if wait(lambda: find("copy"), 6):
            return
        say("  the sheet did not open; again")
        shot("no-sheet")


def copy():
    add_sheet()
    shot("add")
    tap("copy")
    if not check("the list of the main phone's apps opens", wait(lambda: find("list"), 25), top() + " " + words()):
        return
    time.sleep(1.5)
    shot("pick")
    look_for("Probe")
    wait(lambda: len([n for n in ui() if n["text"] == "انسخ"]) == 1, 15)
    tap("انسخ")
    android_installs()
    shot("installed")
    u = user()
    check("an app was copied into the new phone", PROBE in sh(f"pm list packages --user {u}"), words())
    check("and its yes was not taken for a no", not taken_for_a_no(), words())
    check("with every part of it", len(sh(f"pm path --user {u} {PROBE}").split()) == (2 if args.part else 1), sh(f"pm path --user {u} {PROBE}"))
    say("  and now", sh(f"dumpsys package {PROBE} | grep -iE 'installerPackageName|updateOwner'").split())
    tap("act")
    check("and opens there", wait(lambda: f"u{u} {PROBE}" in top(), 20), top())
    home()
    check("and is on its home screen", wait(lambda: find("Probe"), 15), words())
    shot("home-with-app")


def store():
    """Android forgets who has an app if it is just then updating it, as it does with the store of a device in its first minutes."""
    if "com.android.vending" not in sh("pm list packages --user 0"):
        return say("  this device has none")

    def there():
        return find("Play Store") or find("Google Play Store")
    home()
    check("the new phone has a store of its own", wait(there, 180), words())
    sh(f"pm uninstall --user {user()} com.android.vending")
    say("  taken away:", wait(lambda: not there(), 15))
    home()
    more = Patience(60)
    while not there() and more:
        time.sleep(1)
    check("and gets it back when Android has lost it", there(), words())


def look_for(name):
    """Types a name into the search field over the list."""
    tap("search")
    for _ in range(4):
        sh(f"input text {name}")
        if wait(lambda: any(n["text"] == name for n in ui()), 8):
            return
        sh("input keyevent KEYCODE_MOVE_END" + " KEYCODE_DEL" * 30)        # (a slow emulator may type a letter twice)


def pick(name):
    """Chooses an app in the list of the main phone's apps."""
    add_sheet()
    tap("copy")
    wait(lambda: find("list"), 25)
    look_for(name)
    wait(lambda: len([n for n in ui() if n["text"] in ("انسخ", "موجود")]) == 1, 15)
    tap("انسخ")


def taken_for_a_no():
    """The app has found out by itself that a window of Android's has gone without an answer. Never after a yes."""
    return "without an answer" in sh("logcat -d -s NewPhone:W")


def android_installs(answer=True):
    """Android's own questions before an installation, however many this version asks. Without an answer it stops at the one that counts."""
    began, end = time.time(), time.time() + 120
    while time.time() < end:
        nodes = ui()
        if find("ثُبّت في هاتفك الجديد", nodes):
            break
        if find("يُثبَّت الآن…", nodes):                          # (minutes, while Android is updating its own apps)
            if end < began + 400:
                say("  it says that Android is at it")
                shot("installing")
            end = began + 400
        if find("افتح الإذن", nodes):
            time.sleep(1)                                     # (some versions only then darken what is behind it)
            shot("permit")
            tap("افتح الإذن")
            tap("~Allow from this source", "switch_widget", "~Allow app installs", "Always allow", timeout=25)
            time.sleep(1)
            shot("android-permission")
            sh("input keyevent KEYCODE_BACK")
            continue
        for b in ("Install", "INSTALL", "Update", "UPDATE", "Update anyway", "Install anyway", "Install without scanning", "Don’t send", "Don't send"):
            n = find(b, nodes)
            if n is not None and n["enabled"] == "true":
                shot("android-asks")
                if not answer:
                    return
                sh("input tap %d %d" % n.xy)
                break
        else:
            if find("More details", nodes) is not None:
                tap("More details")
        time.sleep(0.7)


def put(file, name):
    """A file among the main phone's downloads."""
    adb("push", file, f"/sdcard/Download/{name}", check=True)
    sh(f"am broadcast -a android.intent.action.MEDIA_SCANNER_SCAN_FILE -d 'file:///sdcard/Download/{name.replace(' ', '%20')}'")


def choose_file(name):
    """In Android's own list of files."""
    def row():                                                # (not the button beside it, "Preview the file ...")
        return next((n for n in ui() if name in n["text"]), None)
    n = wait(row, 12)
    if n is None:                                             # not among the recent ones: in Downloads then
        tap("Show roots", timeout=10, quiet=True)
        tap("Downloads", timeout=10, quiet=True)
        n = wait(row, 12)
    shot("android-files")
    if not check(f"the file {name} can be found", n, words()):
        return False
    # On Android 11 "input" says that its touch comes from no finger, and this list wants one. The emulator's own touch is real.
    for finger in False, True, False, True:
        time.sleep(1.5)                                       # (the list is still moving when its first row appears)
        n = row()
        if n is not None and finger:
            for down in "1", "0":
                adb("emu", "event", "mouse", *map(str, n.xy), "0", down)
                time.sleep(0.1)
        elif n is not None:
            sh("input tap %d %d" % n.xy)
        if wait(lambda: "documentsui" not in top(), 8):
            return True
        say("  the file was not taken", "by a real touch" if finger else "by input tap")
    for _ in range(15):                                       # and with the keys of a keyboard
        sh("input keyevent KEYCODE_TAB")
        n = next((x for x in ui() if x["focused"] == "true"), None)
        if n is not None and name in words([x for x in ui() if inside(x, n)]):
            sh("input keyevent KEYCODE_ENTER")
            if wait(lambda: "documentsui" not in top(), 8):
                return True
    return False


def wide(n):
    x = list(map(int, re.findall(r"-?\d+", n["bounds"])))
    return x[2] - x[0]


def inside(a, b):
    a, b = (list(map(int, re.findall(r"-?\d+", x["bounds"]))) for x in (a, b))
    return a[0] >= b[0] and a[1] >= b[1] and a[2] <= b[2] and a[3] <= b[3]


def file():
    put(args.vpn, "Probe VPN.apk")
    add_sheet()
    tap("file")
    if not choose_file("Probe VPN"):
        return
    android_installs()
    u = user()
    check("an app was installed from a file of the main phone", VPN in sh(f"pm list packages --user {u}"), words())
    check("being a VPN app, it is offered as this phone's address", find("خذ العنوان منه"), words())
    shot("installed-vpn")
    tap("close")


def locked():
    r = probe(user(), "net")
    check("before an address is chosen nothing in the new phone is online", cannot(r, "https", "names", "tcp", "udp", "six", *around(r)), r)
    r = probe(0, "net")
    check("while the main phone is", can(r, "https", "names", "tcp", "udp"), r)


def address_screen():
    home()
    tap("address")
    # (Android 12's tool sees only the upper part of a screen)
    if not wait(lambda: find("sim_mark") or find("عنوان الإنترنت") and "AddressActivity" in top(), 20):
        raise RuntimeError("the address screen did not open: " + words())


def shown():
    n = find("ip")
    return n and re.fullmatch(r"[0-9a-f.:]{7,}", n["text"]) and n["text"]


def over_wifi(u):
    """
    The bytes that have reached this phone's apps over the Wi-Fi itself, as Android counts them. Without this app, which asks
    there for the modem's address, and without the VPN app. (The main phone's apps download there whenever they like.)
    """
    known = [int(x) for x in re.findall(r"uid:(\d+)", sh(f"pm list packages -U --user {u} | grep -E '{US}|{VPN}'"))]
    total, counts = 0, False
    for line in sh("dumpsys netstats --poll --uid", timeout=60).splitlines():
        m = re.search(r"ident=\[(.*)\] uid=(-?\d+) ", line)
        if m:
            counts = int(m[2]) // 100_000 == u and int(m[2]) not in known and re.search(r"\btype=(WIFI|1)\b", m[1])
        elif counts:
            total += sum(map(int, re.findall(r"\brb=(\d+)", line)))
    return total


def private_dns():
    """
    The user has set "Private DNS" in the main phone, as many do to see fewer advertisements: Android then asks one server
    for all names, in the new phone too, and only encrypted.
    """
    sh("settings put global private_dns_specifier dns.google; settings put global private_dns_mode hostname")
    time.sleep(2)
    r = {}
    for _ in range(4):
        r = probe(user(), "net")
        if can(r, "https", "names"):
            break
        time.sleep(4)
    check("with Private DNS set, the new phone is online too", can(r, "https", "names"), r)
    check("and still has no way around", around(r) and cannot(r, "six", *around(r)), {k: r[k] for k in around(r) + ["six"]})
    sh("settings put global private_dns_mode opportunistic; settings delete global private_dns_specifier")
    time.sleep(2)


def sim():
    address_screen()
    shot("address")
    tap("sim")
    ip = wait(shown, 60)
    check("the SIM is connected and its address is shown", ip and find("sim_mark"), words())
    shot("sim")
    r = probe(user(), "net")
    check("apps in the new phone are online", can(r, "https", "names", "tcp", "udp") and "vpn" in r.get("active", ""), r)
    check("and have no way around the SIM", around(r) and cannot(r, "six", *around(r)), {k: r[k] for k in around(r) + ["six"]})
    check("the address on the screen is the one sites see", ip and r.get("https", "").endswith(str(ip)), f"{ip} / {r.get('https')}")
    for again in True, False:
        n, before, wifi = networks(), counters(), over_wifi(user())
        d = probe(user(), "load", "https://speed.cloudflare.com/__down?bytes=20000000", timeout=90)
        after, wifi = counters(), over_wifi(user()) - wifi
        used = {i: after.get(i, 0) - before.get(i, 0) for i in after if after.get(i, 0) - before.get(i, 0) > 200_000}
        if d.get("bytes") == 20_000_000 or not again:
            break
        # (ours when much more has come in over the SIM than went on to the app; else it never reached the emulator)
        say("  the download stopped halfway, bytes by interface", used, "; once more")
    check("a download came through the SIM's own interface and not the Wi-Fi's", d.get("bytes") == 20_000_000 and used.get(n.get("CELLULAR"), 0) > 19e6
          and wifi < 1e6, f"networks {n}, bytes by interface {used}, of the new phone's apps over the Wi-Fi {wifi}, {d.get('bytes', 0) * 8 / 1000 / max(1, d.get('ms', 1)):.0f} Mbit/s")
    private_dns()


def sim_lost():
    sh("svc data disable")
    wait(lambda: "CELLULAR" not in networks(), 30)
    r = probe(user(), "net")
    check("without the SIM the new phone is offline, and does not fall back to the Wi-Fi", cannot(r, "https", "names", "tcp", "udp", "six", *around(r)), r)
    r = probe(0, "net")
    check("while the main phone stays online", can(r, "https", "tcp"), r)
    address_screen()
    check("the screen says what to do", wait(lambda: find("sim_settings"), 15), words())
    shot("sim-off")
    tap("sim_settings")
    wait(lambda: "settings" in top() or "phone" in top(), 15)
    check("the button opens the main phone's SIM settings", re.search(r"u0 com\.(android|google\.android)\.(settings|phone)", top()), top())
    shot("android-sim-settings")
    sh("svc data enable")
    ok = wait(lambda: can(probe(user(), "net"), "https"), 60, 2)
    check("and it is back by itself when the SIM is", ok)


def crash():
    """The process that carries the connection ends, as after a mistake in it or when a device saves its battery."""
    u, last = user(), 0

    def pid():
        return (re.search(rf"u{u}_\S+\s+(\d+)\s.*{US}$", sh("ps -A -o USER,PID,NAME"), re.M) or [0, 0])[1]

    def online():
        return can(probe(u, "net"), "https")

    def end():
        nonlocal last
        time.sleep(max(0, last + 65 - time.time()))           # (Android gives an app up that crashes twice in a minute)
        before, last = pid(), time.time()
        sh(f"run-as {US} --user {u} kill -ABRT {before}")
        if not before or not wait(lambda: pid() != before, 10):
            return False
        r = probe(u, "net")
        check("right after a crash there is no way around", "error" not in r and cannot(r, "six", *around(r)) and (not can(r, "https") or "vpn" in r["active"]), r)
        return True

    before = pid()
    sh(f"am force-stop --user {u} {US}")
    time.sleep(2)
    say("  stopped by force:", "no, Android protects it" if pid() == before else "yes")
    if end():
        time.sleep(20)
        say("  after a crash Android", "started it again by itself" if online() else "did not start it again by itself")
        sh(f"cmd jobscheduler run -f -u {u} {US} 1")          # (what Android does every quarter of an hour)
        check("after a crash it is started again within a quarter of an hour", wait(online, 40, 3))
        end()
        home()
        check("or when the new phone is opened", wait(online, 40, 3))
    else:                                                     # (a release build on an Android as it is sold)
        say("  its process cannot be ended here:", sh(f"run-as {US} --user {u} id 2>&1")[:300])
    address_screen()
    shot("battery")
    tap("battery_allow")
    tap("Allow", "ALLOW")
    check("Android lets it run in the background", wait(lambda: US in sh("dumpsys deviceidle whitelist"), 10), top() + " " + words())
    check("and is not asked again", wait(lambda: find("sim_mark"), 10) and not find("battery_allow"), words())
    if end():
        check("then Android itself starts it again after a crash", wait(online, 45, 3))


def server():
    conf = open(args.server).read()
    who = re.search(r"# who (\S+)", conf)[1]
    put(args.server, "Trial Paris.conf")
    address_screen()
    tap("server_add")
    check("the main phone asks for the server's file", wait(lambda: find("paste"), 20), top() + " " + words())
    shot("server-add")
    tap("file")
    if not choose_file("Trial Paris"):
        return
    ok = wait(lambda: find("Trial Paris") and shown(), 60)
    check("the server was added, chosen and connected", ok, words())
    shot("server")
    check("it says that this server, which is behind the same modem, changes nothing", wait(lambda: find("~لا يغيّر العنوان"), 30), words())
    r = probe(user(), "net", who)
    check("apps in the new phone are online through it", can(r, "https", "names", "tcp", "udp") and "vpn" in r.get("active", ""), r)
    check("a site sees the address the server gave", r.get("who") == re.search(r"Address\s*=\s*([\d.]+)", conf)[1], r.get("who"))
    check("and there is no way around it", around(r) and cannot(r, *around(r)), {k: r[k] for k in around(r)})
    d = probe(user(), "load", "https://speed.cloudflare.com/__down?bytes=20000000", timeout=90)
    check("a large download arrives whole", d.get("bytes") == 20_000_000, f"{d.get('bytes', 0) * 8 / 1000 / max(1, d.get('ms', 1)):.0f} Mbit/s")
    private_dns()


def server_lost():
    subprocess.run(args.server_off, shell=True, check=True)
    r = probe(user(), "net")
    check("without the server the new phone is offline, and does not fall back", cannot(r, "https", "names", "tcp", "udp", *around(r)), r)
    r = probe(0, "net")
    check("while the main phone stays online (server)", can(r, "https", "tcp"), r)
    address_screen()
    end = time.time() + 60
    while time.time() < end and not find("~لا يجيب"):
        sh(f"am start --user {user()} -n {PROBE}/.Probe --es id quiet --es do net")   # (an app that keeps trying)
        time.sleep(5)
        address_screen()
    check("the screen says that the server is silent", find("~لا يجيب"), words())
    shot("server-silent")
    subprocess.run(args.server_on, shell=True, check=True)
    ok = wait(lambda: can(probe(user(), "net"), "https"), 90, 2)
    check("and it is back by itself when the server is", ok)


def switching():
    """The source changed again and again, faster than Android is done with the one before."""
    address_screen()
    tap("sim")
    wait(shown, 40)
    a, b = find("sim").xy, find("server").xy
    for pause in 0, 0.4, 1.5:
        sh("; ".join(f"input tap {x} {y}; sleep {pause}" for _ in range(4) for x, y in (b, a)), timeout=60)
    address_screen()
    say("  chosen in the end:", words()[:200])
    tap("sim")
    ok = wait(lambda: can(probe(user(), "net"), "https"), 40, 2)
    check("after many changes in a row everything is online", ok)
    for _ in range(2):                                        # (once in some hundred times a site does not answer, in the main phone too)
        r = probe(user(), "net")
        if can(r, "https", "names", "tcp", "udp"):
            break
        say("  not all of it answered; once more")
    check("through the tunnel", can(r, "https", "names", "tcp", "udp") and "from 172.19.0.1" in r["tcp"] and cannot(r, "six", *around(r)), r)


def steady():
    """
    Many connections in a row through the SIM and through the server, each time right after a change of source, while this machine
    makes the same ones itself and writes down which of their packets pass it: when one is lost, who has lost it?
    """
    places = ["1.1.1.1", "1.0.0.1", "1.1.1.2", "1.0.0.2", "8.8.8.8", "8.8.4.4", "9.9.9.9", "149.112.112.112"]
    seen = "/tmp/steady.txt"
    dump = subprocess.Popen(["sudo", "tcpdump", "-i", "any", "-nn", "-tt", "-S", "-l", "tcp port 443 and (" + " or ".join(f"host {p}" for p in places)
                             + ") and tcp[tcpflags] & (tcp-syn|tcp-rst) != 0"], stdout=open(seen, "w"), stderr=subprocess.DEVNULL)

    def here(seconds, out):
        """The same from this machine, without any phone."""
        def one(p):
            s, at = socket.socket(), time.time()
            s.settimeout(7)
            try:
                s.bind(("", 0))
                port = s.getsockname()[1]
                s.connect((p, 443))
                out[p][0] += 1
            except OSError as e:
                out[p].append(f"{at:.3f} {port} {e}")
            finally:
                s.close()
        end, all = time.time() + seconds, []
        while time.time() < end:
            for p in places:
                all.append(threading.Thread(target=one, args=(p,)))
                all[-1].start()
            time.sleep(0.5)
        for t in all:
            t.join()

    def silent(since):
        """The first packets of connections which got no answer, on each of this machine's interfaces."""
        asked, answered = {}, set()
        for x in open(seen, errors="replace"):
            m = re.match(r"([\d.]+) (\S+)\s+(?:In|Out|P|B|M)\s+IP (\S+) > (\S+): Flags \[(S\.?)\], (?:seq (\d+))?(?:, ack (\d+))?", x)
            if not m or float(m[1]) < since:
                continue
            if m[5] == "S":
                asked.setdefault((m[2], m[3], m[4], int(m[6])), []).append(f"{float(m[1]) % 1000:.3f}")
            elif m[7]:
                answered.add((m[2], m[4], m[3], int(m[7]) - 1))
        return [" ".join(map(str, k)) + " at " + " ".join(v) for k, v in asked.items() if k not in answered]

    lost = 0
    try:
        for k in range(10):
            for source in "sim", "server":
                address_screen()
                tap(source)
                wait(shown, 40)
                out, since = {p: [0] for p in places}, time.time()
                t = threading.Thread(target=here, args=(20, out))
                t.start()
                r = probe(user(), "many", ",".join(p + ":443" for p in places) + ";20;500", timeout=70)
                t.join()
                time.sleep(1)
                say(f"  {k} {source}: {sum(v[0] for v in out.values())} made by this machine itself, lost:", {p: v[1:] for p, v in out.items() if v[1:]})
                for x in silent(since):
                    say("    no answer:", x)
                for p in places:
                    for at, port in re.findall(r"([\d:.]+) (\d+) \w+", str(r.get(p + ":443", "")).partition("lost")[2]):
                        lost += 1
                        say(f"    LOST {source} {p} {at} {port}")
                        for x in open(seen, errors="replace"):
                            if f".{port} " in x or f".{port}:" in x:
                                say("       ", x.strip()[:200])
                        for x in subprocess.run(f"sudo grep -E 'sport={port} ' /proc/net/nf_conntrack | head -4", shell=True, capture_output=True, text=True).stdout.splitlines():
                            say("       ", x)
    finally:
        subprocess.run(["sudo", "pkill", "tcpdump"])
        dump.wait(10)
    ports = {int(p) for p in re.findall(r"wg-trial In +IP 10\.66\.66\.2\.(\d+) > \S+: Flags \[S\]", open(seen, errors="replace").read())}
    say(f"  lost in all: {lost}; through the server came the apps' connections from {len([p for p in ports if p >= 32768])} ports, this app's own from",
        sorted(p for p in ports if p < 32768))


def carrier():
    address_screen()
    n = None
    for _ in range(4):
        nodes = ui()
        n = next((x for x in nodes if x.name == "name" and "Probe VPN" in x["text"]), None)
        if n and 0 < n.xy[1] < 1500:                          # (lower down it may lie behind Android's own buttons)
            break
        say("  not where it can be tapped yet:", n and n["bounds"])
        sh("input swipe 300 1100 300 500 300")
        time.sleep(0.7)
    if not check("a VPN app in the new phone is offered as a source", n, words()):
        return
    shot("sources")
    sh("input tap %d %d" % n.xy)
    u = user()
    check("choosing it opens it", wait(lambda: f"u{u} {VPN}" in top(), 20), top())
    check("Android now locks the internet to that app", carried_by() == (VPN, "1"), carried_by())
    r = probe(u, "net")
    check("which leads nowhere here, so nothing is online", cannot(r, "https", "tcp", "udp", *around(r)), r)
    sh(f"pm uninstall --user {u} {VPN}")
    check("it cannot be removed while the address depends on it", VPN in sh(f"pm list packages --user {u}"))
    address_screen()
    shot("app-source")
    tap("sim")
    ok = wait(lambda: can(probe(u, "net"), "https"), 60, 2)
    check("back on the SIM everything is online again", ok)
    address_screen()
    ip = wait(shown, 40)
    check("and the screen shows its address", ip, words())
    sh(f"pm uninstall --user {u} {VPN}")
    check("and the VPN app can be removed again", VPN not in sh(f"pm list packages --user {u}"))


def isolation():
    u = user()
    probe(0, "write", "MAIN-FILE")
    probe(u, "write", "NEW-FILE")
    probe(0, "copy", "MAIN-CLIP")
    new = probe(u, "self")
    check("the new phone cannot paste what the main phone copied", new.get("clipboard") == "", new.get("clipboard"))
    probe(u, "copy", "NEW-CLIP")
    main = probe(0, "self")
    check("nor the main phone what the new one copied", main.get("clipboard") != "NEW-CLIP", main.get("clipboard"))
    check("neither can open the other's files", str(new.get("file of 0")).startswith("no") and str(main.get(f"file of {u}")).startswith("no"),
          [new.get("file of 0"), main.get(f"file of {u}")])
    check("their identifiers differ", new.get("android_id") and new["android_id"] != main.get("android_id"), [new.get("android_id"), main.get("android_id")])


def savers():
    """Many phones save data or their battery all day long, and every phone falls into a deep sleep when it lies still."""
    u = user()
    for name, on, off in ("Data Saver", "cmd netpolicy set restrict-background true", "cmd netpolicy set restrict-background false"), \
                         ("Battery Saver", "dumpsys battery unplug; settings put global low_power 1", "settings put global low_power 0; dumpsys battery reset"):
        sh("input keyevent KEYCODE_HOME")
        sh(on)
        time.sleep(6)
        says = sh("cmd netpolicy get restrict-background") if name == "Data Saver" else sh("dumpsys power | grep -m1 mBatterySaverEnabled; settings get global low_power")
        r = {}
        ok = wait(lambda: r.update(probe(u, "net")) or can(r, "https", "names", "tcp"), 30, 2)
        check(f"with {name} on, the new phone is online", ok and cannot(r, *around(r)), f"{says} {r}")
        sh(off)
    sh("dumpsys battery unplug")
    sh("input keyevent KEYCODE_SLEEP")
    says = sh("dumpsys deviceidle force-idle")
    time.sleep(30)
    says += " " + sh("dumpsys deviceidle get deep")
    for c in "dumpsys deviceidle unforce", "dumpsys battery reset", "input keyevent KEYCODE_WAKEUP", "wm dismiss-keyguard":
        sh(c)
    t = time.time()
    check("after a deep sleep it is online", wait(lambda: can(probe(u, "net"), "https", "names"), 60, 1), f"{says}, after {time.time() - t:.0f} s")


def main_vpn():
    """The main phone has a VPN of its own, as many have. It has no part in the new phone, not even when it leads nowhere."""
    u = user()
    adb("install", "-r", "-t", "--user", "0", args.vpn, timeout=180, check=True)
    for _ in range(3):                                        # (on a busy device Android may not know yet that it was allowed)
        sh(f"appops set --user 0 {VPN} ACTIVATE_VPN allow")
        sh(f"am start --user 0 -n {VPN}/{PROBE}.Probe --es id main_vpn --es do carry")
        if wait(lambda: "interface true" in sh("logcat -d -s PROBE:I | grep 'carrier started' | tail -1"), 15):
            break
        sh(f"am force-stop --user 0 {VPN}")
    time.sleep(3)
    r = probe(0, "net")
    check("a VPN in the main phone carries that one's apps", "vpn" in r.get("active", "") and cannot(r, "https", "tcp", "udp"), r)
    r = probe(u, "net")
    check("and the new phone stays on its own address", can(r, "https", "names", "tcp", "udp") and around(r) and cannot(r, "six", *around(r)), r)
    home()
    check("which it shows as before", wait(shown, 40), words())
    sh(f"am force-stop --user 0 {VPN}")
    sh(f"pm uninstall --user 0 {VPN}")
    check("without that VPN the main phone is online again", wait(lambda: can(probe(0, "net"), "https"), 40, 2))


def settings():
    home()
    tap("الإعدادات")
    wait(lambda: find("share"), 15)
    shot("settings")


def sharing():
    settings()
    tap("share")
    probe(0, "copy", "SHARED-CLIP")
    r = probe(user(), "self")
    check("with sharing on, text can be pasted across", r.get("clipboard") == "SHARED-CLIP", r.get("clipboard"))
    settings()
    tap("share")
    probe(0, "copy", "AGAIN-APART")
    r = probe(user(), "self")
    check("and with it off again, no longer", r.get("clipboard") != "AGAIN-APART", r.get("clipboard"))
    settings()
    tap("place")
    check("the location switch works", wait(lambda: "no_share_location" in sh("dumpsys user; dumpsys device_policy"), 10))
    tap("lock")
    time.sleep(3)
    check("the lock opens Android's own screen", "settings" in top(), top())
    shot("android-lock")


def remove():
    """An app of the system the user does not want is gone, stays away, and comes back when it is copied. One the user has added is uninstalled."""
    def hold(name):
        home()
        n = wait(lambda: find(name), 15)
        sh("input swipe %d %d %d %d 900" % (*n.xy, *n.xy))
        tap("إزالة")
    hold("Contacts")
    tap("yes")
    check("an app of the system can be removed", wait(lambda: not find("yes") and not find("Contacts"), 15), words())
    home()
    time.sleep(3)
    check("and stays away", not find("Contacts"), words())
    pick("Contacts")
    check("and is back when it is copied from the main phone", wait(lambda: find("ثُبّت في هاتفك الجديد"), 30), words())
    home()
    check("on the home screen too", wait(lambda: find("Contacts"), 15), words())
    hold("Probe")
    shot("android-uninstalls")
    tap("OK", "Uninstall")
    check("an app the user has added can be uninstalled", wait(lambda: PROBE not in sh(f"pm list packages --user {user()}"), 20), top() + " " + words())
    check("and is still in the main phone", PROBE in sh("pm list packages --user 0"))
    sh(f"appops set --user {user()} {US} REQUEST_INSTALL_PACKAGES default")
    pick("Probe")
    if check("without Android's permission the app asks for it", wait(lambda: find("افتح الإذن"), 15), words()):
        tap("افتح الإذن")
        wait(lambda: "settings" in top(), 10)
        time.sleep(1)
        sh("input keyevent KEYCODE_BACK")                     # (left as it was)
        check("and still does when it was not given", wait(lambda: US in top() and find("افتح الإذن"), 15), top() + " " + words())
    android_installs(answer=False)
    tap("Cancel", "CANCEL")
    check("refused, it says so and offers to try again", wait(lambda: find("أعد المحاولة"), 20), words())
    shot("refused")
    tap("أعد المحاولة")
    android_installs(answer=False)
    tap("Cancel", "CANCEL")
    check("refused again, it names another way", wait(lambda: find("~متجر Play"), 20) and find("أعد المحاولة"), words())
    shot("refused-again")
    tap("أعد المحاولة")
    android_installs(answer=False)
    said = adb("install", "-r", "-t", "--user", str(user()), args.probe, timeout=120)      # as an installer of the phone's maker does it
    tap("Cancel", "CANCEL")
    check("installed in another way meanwhile, it is not called refused", wait(lambda: find("ثُبّت في هاتفك الجديد"), 20), said[-200:] + " " + words())
    tap("close")
    sh(f"pm uninstall --user {user()} {PROBE}")
    pick("Probe")
    android_installs(answer=False)
    tap("Cancel", "CANCEL")
    wait(lambda: find("أعد المحاولة"), 20)
    adb("install", "-r", "-t", "--user", str(user()), args.probe, timeout=120)
    check("nor when it comes a little later than the answer", wait(lambda: find("ثُبّت في هاتفك الجديد"), 20), words())
    tap("close")
    sh(f"pm uninstall --user {user()} {PROBE}")
    pick("Probe")
    android_installs(answer=False)
    sh("input keyevent KEYCODE_HOME")                         # walks away from Android's window
    time.sleep(2)
    icon()
    wait(lambda: any(find(x) for x in ("dock", "Install", "INSTALL", "أعد المحاولة")), 30)
    say("  back after walking away:", top(), words())
    shot("walked-away")
    if find("dock"):
        pick("Probe")
    elif find("أعد المحاولة"):
        tap("أعد المحاولة")
    android_installs()
    check("whoever walks away from Android's window can just do it again", PROBE in sh(f"pm list packages --user {user()}"), words())
    tap("close")


def arabic():
    """The same screens on a device in Arabic, which writes its numbers differently."""
    if int(sh("getprop ro.build.version.sdk")) < 33:
        return say("  this version cannot give one app another language")
    for u in (0, user()):
        sh(f"cmd locale set-app-locales {US} --user {u} --locales ar-EG")
    home()
    check("in Arabic: the address is shown as sites write it", wait(shown, 40), words())
    shot("arabic-home")
    address_screen()
    wait(shown, 20)
    shot("arabic-address")
    settings()
    shot("arabic-settings")
    for u in (0, user()):
        sh(f"cmd locale set-app-locales {US} --user {u} --locales en-US")


def power():
    settings()
    tap("power")
    check("the new phone switches off", wait(lambda: find("on"), 30), words())
    shot("off")
    u = user()
    sh(f"am start --user {u} -n {PROBE}/.Probe --es id asleep --es do net")
    time.sleep(3)
    check("its apps do not open", f"u{u} {PROBE}" not in top(), top())
    shot("off-app")
    home()
    tap("on")
    check("and it switches on again", wait(lambda: not find("on"), 30), words())
    ok = wait(lambda: can(probe(u, "net"), "https"), 60, 2)
    check("online as before", ok)


def restart():
    """Restarts the device, until the new phone is there again. One of its apps is in the middle of something."""
    u = user()
    probe(u, "work")
    time.sleep(4)                                             # (Android writes that down a little later)
    start_again()
    wait(lambda: "RUNNING_UNLOCKED" in state(u), 90, 1)


def state(u):
    return sh(f"am get-started-user-state {u}").strip()


def dawn(leads=True, must=True):
    """What the ordinary app, awake from its first possible moment and trying without a pause, could reach meanwhile."""
    def summed_up():
        return re.search(r"dawn \d+ over, left from \[(.*?)\], answered to \[(.*?)\]", sh("logcat -d -s PROBE:I | grep dawn"))
    r = wait(summed_up, 90, 2)
    lines = sh("logcat -d -v time | grep -E 'PROBE.*(dawn|main|itself)|Vpn *\\(.*(Switched|Established)|Start proc.*u10|User 10 state changed|"
               "START u.*hatif|NewPhone' | grep -v adbd | cut -c1-230").splitlines()
    apps = said = 0
    for line in lines:
        apps += "Start proc" in line
        said += "PROBE" in line and " over" not in line
        if (US in line or PROBE in line or apps < 5) if "Start proc" in line else said < 60 or "PROBE" not in line or " over" in line:
            say("  start:", line)
    out = {x for line in lines if " dawn " in line for x in re.findall(r"(?:ANSWERED|sent) from ([0-9.]+)", line)} | set(r[1].split(", ") if r else ())
    out = sorted(out - {"", "172.19.0.1", "10.66.66.2", "10.9.9.2"})
    # (on a device short of memory Android may end it before it has summed up)
    tried = r or any(re.search(r" dawn \d+ (around|has) ", line) for line in lines)
    if not must:
        return say("  the ordinary app", "got out from " + str(out) if out else "did not get out" if tried else "has not tried")
    check("while the device starts nothing gets out but through the tunnel", tried and not out, r and r[0])
    # (some versions let no app out that has just been woken up; then the main phone's is not either)
    if leads and any(" main " in line and "ANSWERED" in line for line in lines):
        check("and then it is through", r and r[2], r and r[0])


def starts():
    for _ in range(6):
        restart()
        dawn()


def pause():
    """The new phone goes off and on alone: after a failure of Android's, or by Android's own switch for it."""
    u, sdk = user(), int(sh("getprop ro.build.version.sdk"))
    for k in range(3 if args.steps else 1):
        sh(f"am stop-user -w -f {u}", timeout=90)
        wait(lambda: not re.search("RUNNING|STOPPING", state(u)), 100)      # (started while still stopping, it would not start its apps)
        if k == 0:
            icon()
            check("a new phone that does not run is not opened into nothing", wait(lambda: find("يُفتح الهاتف الجديد…"), 15), top() + " " + words())
            check("and the user is told what to do", wait(lambda: find("~لم يبدأ أندرويد الهاتف الجديد"), 40), words())
            shot("stopped")
        time.sleep(5)
        sh("logcat -b main -b system -c")
        rules = subprocess.Popen(["adb", "shell", "p=; for i in $(seq 150); do n=$(ip rule | grep prohibit | tr '\\n' ';'); "
                                  "[ \"$n\" != \"$p\" ] && echo \"$(date +%T.%N) $n\"; p=$n; sleep 0.03; done"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) if sdk < 30 else None
        time.sleep(0.5)
        sh(f"am start-user {'-w ' if sdk > 28 else ''}{u}", timeout=90)     # (Android 9 does not know "-w")
        if k == 0:
            check("and once it runs it opens by itself", wait(lambda: find("dock"), 40), top() + " " + words())
        dawn(must=30 <= sdk < 34)                              # (as after a restart: Android 14 and newer learn of the lock late)
        if rules:
            for line in rules.communicate(timeout=60)[0].splitlines()[:12]:
                say("  rules:", line[:300])
        check("when it goes off and on alone it is online again by itself", wait(lambda: can(probe(u, "net"), "https"), 60, 2), state(u))


def quiet():
    """Android's own switch for it, in the list of all apps: the icon then leads to Android's question whether to go on."""
    u = user()

    def paused():
        m = re.search(rf"UserInfo\{{{u}:.*:([0-9a-f]+)\}}", sh("pm list users"))
        return m and int(m[1], 16) & 0x80
    sh("input keyevent KEYCODE_HOME")
    time.sleep(2)
    w, h = map(int, re.findall(r"(\d+)x(\d+)", sh("wm size"))[-1])
    sh(f"input swipe {w // 2} {h * 4 // 5} {w // 2} {h // 5} 200")
    time.sleep(2)
    tap("Work", "WORK", timeout=8, quiet=True)
    for _ in range(5):
        time.sleep(2)
        say("  the list of all apps:", words()[:300])
        shot("quiet")
        if not tap("Got it", "GOT IT", "Next", "NEXT", "~Pause", "work_mode_toggle", "Work profile", "~Turn off", timeout=5, quiet=True) or wait(paused, 8):
            break
    if not paused():
        return say("  no switch for it here")
    icon()
    check("paused by Android's own switch: the icon leads to Android's question", wait(lambda: find("~Turn on") or find("~TURN ON") or find("~Unpause"), 20), top() + " " + words())
    shot("quiet-question")
    tap("Turn on", "TURN ON", "Unpause", "OK")
    if not wait(lambda: find("dock"), 40):
        icon()
    check("and with a yes it goes on", wait(lambda: find("dock"), 40) and not paused(), top() + " " + words())
    check("online by itself", wait(lambda: can(probe(u, "net"), "https"), 90, 2), state(u))


def own_pin(busy=False):
    """The new phone has a PIN of its own, and Android has just started it: the icon then leads to Android's question for that PIN."""
    u = user()
    say("  a PIN for the new phone alone:", sh(f"locksettings set-pin --user {u} 2580").strip())
    time.sleep(3)
    try:
        if busy:                                              # (only a restart makes Android forget the key to its storage)
            start_again()
            wait(lambda: "RUNNING" in state(u), 60)
        else:
            sh(f"am stop-user -w -f {u}", timeout=90)
            wait(lambda: not re.search("RUNNING|STOPPING", state(u)), 100)
            sh(f"am start-user {u}", timeout=90)
        time.sleep(4)
        say("  before anybody enters it:", state(u))
        icon()
        check("the icon leads to Android's question for it", wait(lambda: re.search("ConfirmDevice|ConfirmLock|ConfirmCredential", top()), 25), top() + " " + words())
        shot("own-pin")
        load = subprocess.Popen(["adb", "shell", "time cmd package compile -m speed -f com.android.chrome"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT) if busy else None
        then = clock()
        if not busy:
            time.sleep(15)                                    # (Android lets an app open something only for a while after the user has left it)
        for c in "input text 2580", "input keyevent KEYCODE_ENTER":
            sh(c)
        if busy:
            for k in range(6):                                # (what the user sees meanwhile)
                time.sleep(5)
                shot("own-pin-waits")
        if not check("and that into the new phone", wait(lambda: find("dock"), 100 if busy else 40), top() + " " + words()):
            story()
            icon()
            check("(but a second touch does)", wait(lambda: find("dock"), 40), top() + " " + words())
        say(f"  opened after {opened(then) or -1:.0f} s,", len(sh("logcat -d | grep 'NewPhone.*too earl[y]'").splitlines()), "times before its storage was open,",
            "busy to the end" if load and load.poll() is None else "")
        check("and it is online by itself", wait(lambda: can(probe(u, "net"), "https"), 60, 2), state(u))
        check("nothing of it has crashed", not crashes(), "")
        if load:
            load.wait(400)
    finally:
        say("  no PIN:", sh(f"locksettings clear --user {u} --old 2580").strip())


def own_pin_busy():
    """The same after a restart, with Android's installer busy as it often is then: Android opens the new phone's screen before its storage."""
    for _ in range(3):
        own_pin(busy=True)


def pin():
    """A phone with a PIN, as most are: after a restart the new phone is on, but it stays closed until somebody enters the PIN."""
    if sh("getprop ro.crypto.type") == "block":
        return say("  this device asks for its PIN before Android starts at all, and adb cannot type it there")
    u = user()
    say("  a PIN:", sh("locksettings set-pin 1234").strip())
    time.sleep(3)
    try:
        start_again()
        wait(lambda: "RUNNING" in state(u), 60)
        say("  before anybody enters it:", state(u))
        if "RUNNING_LOCKED" in state(u):
            dawn(leads=False)
        for k in range(8):
            if k == 4:
                say("  Android's own lock screen stays black, as it does now and then on this one; the device once more")
                start_again()
            for c in ("input keyevent KEYCODE_WAKEUP", "wm dismiss-keyguard"):
                sh(c)
            time.sleep(2)
            shot("pin")
            sh("input text 1234")
            sh("input keyevent KEYCODE_ENTER")
            if wait(lambda: "RUNNING_UNLOCKED" in state(u), 20, 1):
                break
        check("the PIN opens the new phone too", "RUNNING_UNLOCKED" in state(u), state(u))
        r = {}

        def ready():
            nonlocal r
            r = probe(u, "net")
            return can(r, "https")
        ok = wait(ready, 90, 1)
        check("and then it is online by itself, on its own address", ok and "vpn" in r["active"] and cannot(r, "six", *around(r)), r)
    finally:
        say("  no PIN:", sh("locksettings clear --old 1234").strip())


def carrier_starts():
    """The same with a VPN app whose tunnel leads nowhere: it has to get out itself, and nobody else may."""
    if not let_it_carry():
        return
    for _ in range(5):
        restart()
        dawn(leads=False)
        check("only the VPN app itself gets out", wait(lambda: heard() and "hears" in heard()[-1], 60) and carried_by() == (VPN, "1"), heard()[-2:])


def reboot():
    u, sdk = user(), int(sh("getprop ro.build.version.sdk"))
    wifi = over_wifi(u)
    restart()
    began, leaks, r = time.time(), [], {}

    def ready():
        nonlocal r
        r = probe(u, "net")
        if "error" not in r and "vpn" not in r["active"] and (can(r, "https") or any(str(r[k]).startswith("yes") for k in around(r))):
            leaks.append((round(time.time() - began, 1), r))
        if "error" in r:                                      # (Android 17's own lock screen may stay in front after a start, all black)
            for c in "input keyevent KEYCODE_WAKEUP", "wm dismiss-keyguard", "input keyevent KEYCODE_HOME":
                sh(c)
        return can(r, "https") and "vpn" in r["active"]
    ok = wait(ready, 160, 1)
    # (Android 14 and newer learn of the lock only some seconds after the new phone has started. Nobody opens an app that soon.)
    check("nothing leaks while the device starts", not leaks or sdk >= 34 and leaks[-1][0] < 8, leaks)
    check("after a restart it is online by itself, on its own address", ok and cannot(r, "six", *around(r)), r)
    dawn()
    say(f"  over the Wi-Fi itself {over_wifi(u) - wifi} bytes have reached the new phone's apps since before the restart")


def update():
    install()
    t = time.time()
    ok = wait(lambda: can(probe(user(), "net"), "https"), 90, 2)
    check("after an update of the app it is online by itself", ok, f"after {time.time() - t:.0f} s")
    return ok


def taken_away():
    """The app is removed from the main phone alone. The new phone stays as it is, and the same file brings back the door to it."""
    u = user()
    sh(f"pm uninstall --user 0 {US}", timeout=240)           # (Android's installer may be busy with other apps)
    check("the app is gone from the main phone", f"package:{US}" not in sh("pm list packages --user 0").split(), "")
    check("and the new phone goes on without it", wait(lambda: can(probe(u, "net"), "https"), 60, 2), f"user {user()}")
    adb("install", "-r", "-t", "--user", "0", *(["--abi", args.abi] if args.abi else []), args.app, timeout=180, check=True)
    home()
    check("the same file opens the same new phone again", user() == u and wait(lambda: find("Probe"), 20), f"user {user()}, {words()}")
    check("and it is online by itself", wait(lambda: can(probe(u, "net"), "https"), 90, 2), "")


def updates():
    """Android may let nothing reach a VPN app any more once it was updated. A matter of moments: so many times in a row."""
    for _ in range(12):
        ok = update()
        firewall(US)
        if not ok:
            evidence()
            break


def heard():
    """What the VPN app Probe VPN says about its own way out, each time it connects."""
    return [line for line in sh("logcat -d -s PROBE").splitlines() if "carrier hears" in line or "carrier is deaf" in line]


def let_it_carry():
    address_screen()
    reach("Probe VPN")
    tap("Probe VPN")
    return check("the VPN app carries the new phone's internet", wait(lambda: carried_by() == (VPN, "1") and heard(), 60), carried_by())


def carrier_updates():
    """The same with a VPN app from which the new phone has its address. This app gets it out of that."""
    u = user()
    if not let_it_carry():
        return
    for k in range(12):
        n = len(heard())
        adb("install", "-r", "-t", args.vpn, timeout=180, check=True)
        wait(lambda: len(heard()) > n, 60)
        say(f"  update {k + 1}:", (heard() or ["nothing"])[-1][-20:], "after", len(heard()) - n)
        firewall(VPN)
        if len(heard()) > n and "deaf" in heard()[-1]:
            break
    else:
        return say("  Android never cut it off here")
    time.sleep(62)
    say("  this app looks after it")
    n = len(heard())
    sh(f"cmd jobscheduler run -f -u {u} {US} 1")
    wait(lambda: len(heard()) > n and "hears" in heard()[-1], 150, 3)
    check("a VPN app that Android had cut off hears again", len(heard()) > n and "hears" in heard()[-1], heard()[n - 1:])
    check("and still carries the new phone's internet", carried_by() == (VPN, "1"), carried_by())
    firewall(VPN)
    evidence()


def restarts():
    """To look for apps that sleep on: switched off and on, and the device restarts at once."""
    for _ in range(4):
        power()
        reboot()


def delete():
    settings()
    sh("input swipe 300 1300 300 300 200")
    tap("delete")
    wait(lambda: find("احذف نهائيًا"), 10)
    shot("delete")
    tap("احذف نهائيًا")
    check("the new phone was deleted", wait(lambda: user() is None, 60, 1), sh("pm list users"))
    sh(f"am start -n {US}/.MainActivity")
    check("and the app offers to create one again", wait(lambda: find("create"), 30), words())
    check("the main phone's apps are still there", PROBE in sh("pm list packages --user 0"))


PRIVATE = "--user-type android.os.usertype.profile.PRIVATE"


def elsewhere(kind="--managed"):
    """In a space that this app did not create, such as Samsung's Secure Folder: Android asks the user, and the address differs too."""
    what, before = "in Android's private space" if kind == PRIVATE else "elsewhere", user()
    made = sh(f"pm create-user --profileOf 0 {kind} Folder")
    u = user()
    if u == before:
        return say("  this Android makes no such space:", made)
    sh(f"am start-user {u}")                                  # (Android 9 knows no "-w" here)
    if not wait(lambda: "RUNNING_UNLOCKED" in sh(f"am get-started-user-state {u}"), 60):
        say("  the space is not running:", sh(f"am get-started-user-state {u}"))
    for p in (US, PROBE):
        sh(f"pm install-existing --user {u} {p}")
    sh("input keyevent KEYCODE_HOME")
    time.sleep(1.5)
    sh(f"am start --user {u} -n {US}/.MainActivity")
    if not check(f"{what}: the home screen opens", wait(lambda: find("dock"), 40), top() + " " + words()):
        return
    shot("elsewhere")
    tap("choose")
    if not wait(lambda: find("sim_mark"), 20):
        raise RuntimeError("the address screen did not open: " + words())
    shot("elsewhere-address")
    tap("sim")
    tap("OK", "Allow", "Connect", timeout=20)                 # (Android's own question, once)
    check(f"{what}: the SIM is connected and its address is shown", wait(shown, 60), words())
    shot("elsewhere-sim")
    check(f"{what}: it says how to lock it", find("vpn_settings"), words())
    r = probe(u, "net")
    check(f"{what}: apps are online on that address", can(r, "https", "names") and "vpn" in r.get("active", ""), r)
    home_again = sh(f"am start --user {u} -n {US}/.MainActivity")
    wait(lambda: find("dock"), 20)
    tap("أضف تطبيقًا")
    check(f"{what}: apps are added from a file or the store", wait(lambda: find("file"), 10) and not find("copy"), home_again + " " + words())
    shot("elsewhere-add")
    sh("input keyevent KEYCODE_BACK")
    sh(f"pm remove-user {u}")


def private_space():
    """The same in the space of its own that Android has from 15 on. This app sends its user there when it cannot create one."""
    if int(sh("getprop ro.build.version.sdk")) >= 35:
        elsewhere(PRIVATE)


def real_vpn():
    """A VPN app people use: from the main phone into the new one, and connected there without an account."""
    before = sh("pm list packages --user 0").split()
    adb("install", "-r", "-g", "--user", "0", args.real_vpn, timeout=300, check=True)
    app = (set(sh("pm list packages --user 0").split()) - set(before)).pop().removeprefix("package:")
    sh(f"pm install-existing --user {user()} {PROBE}")
    address_screen()
    for _ in range(4):
        if find("vpn_add"):
            break
        sh("input swipe 300 1100 300 500 300")
        time.sleep(0.7)
    tap("vpn_add")
    check("real VPN app: it is on the list", wait(lambda: find("انسخ"), 30), words())
    shot("real-list")
    tap("انسخ")
    android_installs()
    check("real VPN app: copied into the new phone", find("خذ العنوان منه"), words())
    shot("real-installed")
    tap("خذ العنوان منه")
    seen, end = "", time.time() + 300
    while time.time() < end:
        nodes = ui()
        now = top() + " | " + words(nodes)
        if now != seen:
            say("  ", now[:500])
            shot("real")
        seen = now
        if "ni{VPN CONNECTED" in sh("dumpsys connectivity | grep -o 'ni{VPN[^}]*}'"):
            time.sleep(5)
            shot("real-connected")
            break
        if find("Create an account", nodes):
            check("real VPN app: it opens, and Android locks the internet to it", carried_by() == (app, "1"), carried_by())
            return say("  it wants an account, and this trial makes none")
        for b in ("Continue as guest", "Continue without account", "Continue without an account", "Use without account", "Allow", "ALLOW", "Got it", "OK", "Get started",
                  "Next", "Finish", "Skip", "Not now", "No thanks", "Close", "Quick connect", "Connect", "Turn on", "TURN ON", "Start"):
            n = find(b, nodes)
            if n is not None and n["enabled"] == "true":
                sh("input tap %d %d" % n.xy)
                break
        else:
            pictures = [n for n in nodes if n["clickable"] == "true" and not n["text"]]
            if pictures and find("~button below", nodes):     # a round one, without a word on it
                sh("input tap %d %d" % max(pictures, key=wide).xy)
        time.sleep(3)
    say("  ", sh("dumpsys connectivity | grep -o 'ni{VPN[^}]*}' | head -3"))
    check("real VPN app: Android locks the internet to it", carried_by() == (app, "1"), carried_by())
    r = probe(user(), "net")
    check("real VPN app: the new phone is online through it", can(r, "https", "names") and "vpn" in r.get("active", ""), r)
    main = probe(0, "net")
    check("real VPN app: the two phones have different addresses", can(main, "https") and can(r, "https") and main["https"] != r["https"], [main.get("https"), r.get("https")])
    check("real VPN app: and there is no way around it", cannot(r, *around(r)), {k: r[k] for k in around(r)})
    address_screen()
    check("real VPN app: the screen says so", wait(lambda: find("مختلفان"), 60), words())
    shot("real-address")
    home()
    wait(lambda: find("مختلفان"), 20)
    shot("real-home")


everything = [prepare, by_hand, given_up, cut_short, create, store, copy, locked, file, sim, sim_lost, crash, server, server_lost, switching, carrier, isolation, savers, main_vpn, sharing, remove, arabic, looks, power, reboot, pin, own_pin, pause, by_android, quiet, update, taken_away, delete, elsewhere, private_space]
only_if_asked = [by_hand_in_arabic, cut_at_once, cut_off, broken, removed, cut_and_look, pages, steady, real_vpn, births, overload, own_pin_busy, updates, carrier_updates, restarts, starts, carrier_starts]
known = {s.__name__: s for s in everything + only_if_asked}
for step in [known[s] for s in args.steps] or everything:
    if not args.server and step in (server, server_lost, switching):
        continue
    say("==", step.__name__)
    try:
        if tight and step is not prepare:
            roomy()
        step()
    except Exception as e:
        check(f"{step.__name__} ran to its end", False, f"{type(e).__name__}: {e}")
        traceback.print_exc()
    if step is create and not find("dock"):
        break                                                 # nothing else to try
bad = [r for r in results if not r[1]]
say(f"{len(results) - len(bad)} of {len(results)} checks passed")
for n, _, d in bad:
    say("FAIL", n, "|", d[:300])
if crashes():
    say("CRASHES:", *(c[:3000] for c in crashed[:4]))
    bad.append(1)
sys.exit(1 if bad else 0)
