"""Uses the app the way a person would, on a real Android, and keeps pictures and logs of every step."""
import re, sys, time, traceback
import server
from phone import *

PKG = "app.jihaz.thani"
PROBE = "app.jihaz.probe"
apk, probe = sys.argv[1], sys.argv[2]
only = sys.argv[3].split(",") if len(sys.argv) > 3 else None


def start(user="0", extra=""):
    sh("am start --user %s -a android.intent.action.MAIN -c android.intent.category.LAUNCHER -n %s/.MainActivity %s" % (user, PKG, extra))
    time.sleep(2.5)


def fresh(user="0"):
    """Our own screen with its three tabs in sight, wherever the last step left off."""
    start(user)
    allow_notes()
    for _ in range(5):
        ns = nodes()
        if find("^الفحص$", ns) and find("^العنوان$", ns):
            return
        allow_notes()
        key("KEYCODE_BACK")
        time.sleep(1)
        start(user)


def top():
    for _ in range(3):
        swipe_down()


def on_screen(n=400):
    return " | ".join(texts())[:n]


def tab(name):
    tap("^%s$" % name, 8, 0)


def mobile():
    """The test phone's mobile data sometimes needs a nudge before it carries anything."""
    for k in range(3):
        for _ in range(12):
            if "10.0.2.15" in sh("ip -4 -o addr"):
                return True
            time.sleep(1.5)
        say("  waking the test phone's mobile data")
        sh("svc data disable; sleep 2; svc data enable; cmd connectivity airplane-mode enable; sleep 3; cmd connectivity airplane-mode disable")
        time.sleep(8)
    return False


def spaces():
    return [u for u in re.findall(r"UserInfo\{(\d+):", sh("pm list users")) if u != "0"]


def root(on=True):
    adb("root" if on else "unroot")
    time.sleep(3)
    adb("wait-for-device")


def sockets(uid):
    """Local addresses of this app's connections to the test computer, as the kernel sees them."""
    out = set()
    for f in ("tcp", "tcp6"):
        for l in sh("cat /proc/net/%s" % f).split("\n")[1:]:
            p = l.split()
            if len(p) > 7 and p[7] == str(uid) and p[2].endswith(":1FA3"):
                h = p[1].split(":")[0][-8:]
                out.add(".".join(str(int(h[i:i + 2], 16)) for i in (6, 4, 2, 0)))
    return out


def network():
    say("  net:", sh("ip -4 -o addr | grep -v ' lo ' | awk '{print $2,$4}'").replace("\n", " ; "))


def allow_notes():
    if find("(?i)send you notifications"):
        if not allow_notes.seen:
            shot("notes")
        allow_notes.seen = True
        tap("^Allow$", 4, 0)
        time.sleep(1)


allow_notes.seen = False


# ---------------------------------------------------------------- the phone's side

def first():
    say("== first start")
    start()
    allow_notes()
    time.sleep(1)
    shot("home")
    check("first screen reads well", find("^جهازي الثاني$") and find("^أنشئ الجهاز الثاني$") and find("^أجهزة ويب$"), on_screen())
    tab("الفحص")
    time.sleep(1)
    shot("check")
    check("check page lists findings", find("إنشاء مساحة معزولة") and find("اتصالان واي فاي"), on_screen(700))
    tab("العنوان")
    time.sleep(1)
    shot("address")
    check("address page shows the phone's own address", find(r"^10\.0\.2\.\d+$"), on_screen())
    tab("الأجهزة")


def new_web(name):
    tab("الأجهزة")
    if not tap("^أضف جهاز ويب$", 3, 2):
        tap("^أضف جهازًا$", 3, 2)
    tap("اسمه، مثل", 5, 0)
    sh("input text %s" % name)
    time.sleep(.5)
    shot("name")
    tap("^أنشئه$", 5, 2)
    time.sleep(1.5)


def add_site(name):
    tap("^أضف موقعًا$", 8, 3)
    tap("عنوان الموقع، مثل", 5, 0)
    sh("input text 'http://10.0.2.2:8099/%s'" % name)
    tap("الاسم الذي يظهر لك", 5, 0)
    sh("input text %s" % name)
    time.sleep(.5)
    shot("site")
    tap("^أضفه$", 5, 2)
    time.sleep(1)


def web():
    say("== web devices")
    start()
    new_web("Work")
    shot("one_web")
    check("a web device gets its plate", find("^Work$") and find("^٣$"), on_screen())
    tap("^Work$")
    time.sleep(1.5)
    shot("needs_address")
    check("it asks for an address first", find("بيانات الشريحة"), on_screen())
    tap("^بيانات الشريحة$", 8, 3, last=True)
    ok = wait("^مواقعه$", 30)
    time.sleep(1)
    shot("web_open")
    check("it opens by itself once it has an address", ok, on_screen())
    network()
    add_site("alpha")
    tap("^alpha$", 8, 3)
    time.sleep(6)
    shot("web_page")
    check("a page opens in it", wait("Hello guest", 25), on_screen())
    h = server.hits("/alpha")
    say("  seen by the site:", h[-1:] if h else "nothing")
    check("it calls itself a browser, not a view inside an app", h and "; wv" not in h[-1][4] and "Version/" not in h[-1][4])
    root()
    ids = re.findall(r"uid:(\d+)", sh("pm list packages -U " + PKG))
    say("  connection leaves from", sockets(ids[0]) if ids else "?", "cell is", sh("ip -4 -o addr show | grep -v wlan | grep 10.0.2"))
    root(False)
    key("KEYCODE_BACK")
    time.sleep(1)
    shot("web_back")
    check("back returns to its sites", find("^مواقعه$"), on_screen())
    fresh()
    new_web("Shop")
    ok = wait("^مواقعه$", 20)
    check("a second web device opens at once", ok, on_screen())
    add_site("alpha")
    tap("^alpha$", 8, 3)
    time.sleep(6)
    shot("web_second")
    h = server.hits("/alpha")
    names = [x[2] for x in h]
    say("  visitors:", [(x[2], x[3]) for x in h])
    check("each web device has accounts of its own", len(set(names)) == 2, names)
    fresh()
    tab("الأجهزة")
    time.sleep(1)
    shot("two_web")
    tap("^Work$", 8, 3)
    time.sleep(2)
    if not find("Hello guest"):
        tap("^alpha$", 8, 3)
    time.sleep(2)
    tap("^خيارات الصفحة$", 5, 0)
    time.sleep(1)
    shot("page_menu")
    tap("^أعد التحميل$", 5, 0)
    time.sleep(4)
    h = server.hits("/alpha")
    check("the first one still knows its visitor", names and h[-1][2:4] == (names[0], 2), [(x[2], x[3]) for x in h])
    # closed and opened again, as after a day
    root()
    sh("am force-stop " + PKG)
    root(False)
    fresh()
    tab("العنوان")
    tap("^بيانات الشريحة$", 8, 3, last=True)
    wait("^أوقف الاتصال المستقل$", 20)
    tab("الأجهزة")
    tap("^Work$", 8, 3)
    time.sleep(2)
    tap("^alpha$", 8, 3)
    time.sleep(5)
    h = server.hits("/alpha")
    check("and still does after the app was closed", names and h[-1][2:4] == (names[0], 3), [(x[2], x[3]) for x in h])
    fresh()
    tab("الأجهزة")
    tap("^خيارات Work$", 8, 2)
    time.sleep(1)
    shot("web_menu")
    tap("^ضع أيقونته على شاشة هاتفك$", 5, 2)
    time.sleep(2)
    shot("pin")
    tap("(?i)add to home screen|add automatically", 5, 0, last=True)
    time.sleep(2)
    check("its icon goes on the home screen", "web1" in sh("dumpsys shortcut | grep -A3 -i pinned | head -40") or "web1" in sh("cmd shortcut get-shortcuts --flags 2 " + PKG), "")
    # the address goes away: nothing may load
    fresh()
    tab("العنوان")
    time.sleep(1)
    shot("address_on")
    tap("^أوقف الاتصال المستقل$", 8, 2)
    time.sleep(2)
    tab("الأجهزة")
    shot("web_off")
    t = time.time()
    tap("^Work$", 8, 3)
    time.sleep(4)
    shot("web_blocked")
    check("nothing loads without the address", not server.hits("/alpha", t), on_screen())


def wifi():
    say("== a Wi-Fi link of its own")
    sh("am force-stop " + PKG)
    fresh()
    tab("العنوان")
    tap("^واي فاي بعنوان مستقل$", 8, 3)
    time.sleep(2)
    shot("wifi_place")
    if find("^اسمح$"):
        tap("^اسمح$")
        time.sleep(1.5)
        tap("While using the app", 8, 0)
        time.sleep(4)
    ok = wait("AndroidWifi", 15)
    shot("wifi_list")
    check("networks are listed", ok, on_screen())
    tap("AndroidWifi")
    time.sleep(1)
    shot("wifi_pass")
    tap("^اتصل$", 5, 2)
    time.sleep(5)
    shot("wifi_system")
    say("  system:", on_screen())
    if find("AndroidWifi"):
        tap("AndroidWifi", 5, 0)
        time.sleep(1)
    tap("^Connect$", 5, 0)
    time.sleep(8)
    ok = wait("^أوقف الاتصال المستقل$", 30)
    shot("wifi_on")
    check("it joins over Wi-Fi by itself", ok, on_screen(700))
    network()
    say("  link-local:", sh("ip -6 -o addr show scope link | awk '{print $2,$4}'").replace("\n", " ; "))
    if tap("^اجعله جهازًا مختلفًا$", 4, 1):
        time.sleep(1)
        shot("twin")
        key("KEYCODE_BACK")
    tap("^أوقف الاتصال المستقل$", 8, 2)
    time.sleep(3)


def picks():
    say("== an app of the phone on the second address")
    say(adb("install", "--user", "0", "-r", probe, timeout=120))
    fresh()
    tab("العنوان")
    tap("^اختر$", 8, 4)
    time.sleep(1.5)
    tap("ابحث عن تطبيق", 5, 0)
    sh("input text Probe")
    time.sleep(1)
    tap("^Probe$", 5, 0, last=True)
    time.sleep(.5)
    shot("picks")
    tap("^احفظ", 5, 0)
    time.sleep(1)
    top()
    tap("^بيانات الشريحة$", 8, 3, last=True)
    time.sleep(2)
    shot("vpn_question")
    tap("^OK$", 6, 0)
    time.sleep(3)
    t = time.time()
    sh("am start -n %s/.Probe" % PROBE)
    wait(r"^uid ", 25)
    shot("probe_phone")
    seen = on_screen(600)
    check("the chosen app goes through the tunnel", "tun" in seen and "Hello" in seen and server.hits("/probe", t), seen)
    check("a large page and names work through it", "big 3000000" in seen and "NAME " in seen, seen)
    fresh()
    tab("العنوان")
    top()
    shot("traffic")
    check("the traffic is counted", find("MB$"), on_screen(500))
    tap("^افحص العنوانين الآن$", 6, 5)
    time.sleep(9)
    shot("outside")
    say("  outside:", on_screen(900))
    top()
    tap("^أوقف الاتصال المستقل$", 8, 2)
    time.sleep(2)


def nodata():
    say("== mobile data is off")
    sh("svc data disable")
    fresh()
    tab("العنوان")
    top()
    tap("^بيانات الشريحة$", 8, 3, last=True)
    time.sleep(3)
    shot("cell_waiting")
    ok = wait("لم نجد بيانات الشريحة", 40)
    shot("cell_none")
    check("it says plainly that mobile data is missing", ok, on_screen(500))
    sh("svc data enable")
    time.sleep(3)


# ---------------------------------------------------------------- the isolated space

def setup_steps():
    for _ in range(45):
        ns = nodes()
        if find("أنت داخل", ns):
            return True
        b = find(r"(?i)^(accept & continue|accept and continue|agree|continue|next|i agree|got it|ok)$", ns)
        if b:
            say("  setup:", b[0], "|", " | ".join(x[0] for x in ns if x[0])[:160])
            sh("input tap %d %d" % (b[1], b[2]))
        time.sleep(2.5)
    return False


def create():
    say("== the isolated space, the usual way")
    fresh()
    tab("الأجهزة")
    top()
    tap("^أنشئ الجهاز الثاني$")
    time.sleep(1)
    shot("create")
    tap("^أنشئه الآن$")
    time.sleep(3)
    shot("system_setup")
    ok = setup_steps()
    shot("created")
    check("Android makes the space and our screen opens in it", ok and spaces(), on_screen())
    inside()


def inside(way="usual"):
    u = (spaces() or [""])[0]
    if not u:
        return
    start(u)
    allow_notes()
    wait("^أضف تطبيقات$", 40)
    time.sleep(3)
    shot("inside_" + way)
    say("  inside:", on_screen(900))
    check("it starts locked: no address, no internet (%s)" % way, find("الإنترنت مقفل"), on_screen())
    tab("العنوان")
    time.sleep(1)
    tap("^بيانات الشريحة$", 8, 3, last=True)
    time.sleep(3)
    asked = find("^OK$")
    shot("inside_vpn_" + way)
    check("no VPN question is needed (%s)" % way, not asked, on_screen())
    if asked:
        tap("^OK$", 3, 0)
    ok = wait("^أوقف الاتصال المستقل$", 25)
    shot("inside_on_" + way)
    check("the space gets an address of its own (%s)" % way, ok, on_screen(500))
    network()


def copy():
    say("== copying an app of the phone into the space")
    u = (spaces() or [""])[0]
    if PROBE not in sh("pm list packages --user 0"):
        adb("install", "--user", "0", "-r", probe, timeout=120)
    fresh()
    tab("الأجهزة")
    time.sleep(1)
    shot("home_ready")
    tap("^انسخ إليه تطبيقات من هاتفك$", 8, 2)
    time.sleep(1.5)
    tap("ابحث عن تطبيق", 5, 0)
    sh("input text Probe")
    time.sleep(1)
    tap("^Probe$", 5, 0, last=True)
    time.sleep(.5)
    shot("copy_choose")
    tap(r"^انسخ \(", 5, 0)
    time.sleep(3)
    shot("copy_permission")
    if tap("^افتح صفحة الإذن$", 8, 0):
        time.sleep(2)
        shot("copy_settings")
        tap("(?i)allow from this source", 8, 0)
        time.sleep(1)
        key("KEYCODE_BACK")
        time.sleep(2)
    for _ in range(8):
        if find("^Install$"):
            shot("copy_install")
            tap("^Install$", 3, 0)
        if find("صار في الجهاز الثاني"):
            break
        time.sleep(2)
    shot("copy_done")
    check("the app is copied into the space", PROBE in sh("pm list packages --user %s" % u), on_screen())
    tap("^تم$", 5, 0)
    t = time.time()
    sh("am start --user %s -n %s/.Probe" % (u, PROBE))
    wait(r"^uid ", 25)
    shot("probe_inside")
    seen = on_screen(700)
    check("an app inside reaches the internet through the second address", "tun" in seen and "Hello" in seen and server.hits("/probe", t), seen)
    check("a large page and names work inside", "big 3000000" in seen and "NAME " in seen, seen)
    uid = sh("pm list packages -U --user %s %s" % (u, PKG))
    say("  ", uid)


def lock():
    say("== the lock")
    u = (spaces() or [""])[0]
    if not check("there is a space to try", u):
        return
    fresh(u)
    tab("العنوان")
    tap("^أوقف الاتصال المستقل$", 8, 2)
    time.sleep(3)
    shot("inside_off")
    t = time.time()
    sh("am force-stop --user %s %s" % (u, PROBE))
    sh("am start --user %s -n %s/.Probe" % (u, PROBE))
    wait(r"^uid ", 40)
    shot("probe_locked")
    seen = on_screen(500)
    check("with no address, apps inside have no internet at all", "NO " in seen and not server.hits("/probe", t), seen)
    # the phone's own copy of the app is not affected
    sh("am force-stop --user %s %s; am force-stop --user 0 %s" % (u, PROBE, PROBE))
    key("KEYCODE_HOME")
    time.sleep(2)
    sh("am start --user 0 -n %s/.Probe" % PROBE)
    wait(r"^uid ", 30)
    seen = on_screen(500)
    check("the phone itself keeps its internet", "Hello" in seen and "tun" not in seen, seen)


def freeze():
    say("== freezing")
    u = (spaces() or [""])[0]
    if not check("there is a space to try", u):
        return
    fresh(u)
    tab("تطبيقاته")
    time.sleep(1)
    n = wait("^Probe$", 5)
    for _ in range(4):
        if n:
            break
        swipe_up()
        n = find("^Probe$")
    if n:
        sh("input swipe %d %d %d %d 900" % (n[1], n[2] - 60, n[1], n[2] - 60))
        time.sleep(1)
    shot("app_menu")
    tap("^جمّده$", 5, 0)
    time.sleep(2)
    shot("frozen")
    check("a frozen app is put away", "hidden=true" in sh("dumpsys package %s | grep 'User %s:'" % (PROBE, u)), on_screen())
    tap("^أظهرها$", 5, 5)
    time.sleep(1)
    tap("^Probe$", 5, 5)
    time.sleep(2)
    check("and comes back", "hidden=false" in sh("dumpsys package %s | grep 'User %s:'" % (PROBE, u)))


def loop(user, name):
    """Sixty short visits in a row from an app of one side."""
    t = time.time()
    sh("am force-stop --user %s %s" % (user, PROBE))
    key("KEYCODE_HOME")
    sh("am start --user %s -n %s/.Probe --ez loop true" % (user, PROBE))
    wait(r"loop \d+/60", 150)
    seen = next((x for x in texts() if "loop" in x), on_screen(600))
    line = next((l for l in seen.split("\n") if l.startswith("loop")), seen[:200])
    first = "ok" if "Hello" in seen and "big 3000000" in seen else seen[:300]
    say("  %s: %s | first visit: %s | the site saw %d of 60" % (name, line, first, len(server.hits("/loop", t))))
    return "loop 60/60" in seen and first == "ok"


def steady():
    say("== steadiness")
    u = (spaces() or [""])[0]
    if not check("there is a space to try", u):
        return
    direct = loop("0", "the phone's own Wi-Fi, without us")
    fresh(u)
    tab("العنوان")
    top()
    if not find("^أوقف الاتصال المستقل$"):
        tap("^بيانات الشريحة$", 8, 3, last=True)
        wait("^أوقف الاتصال المستقل$", 25)
    cell = [loop(u, "through the link over the SIM") for _ in range(2)]
    check("every visit over the SIM arrives", all(cell), cell)
    fresh(u)
    tab("العنوان")
    top()
    tap("^واي فاي بعنوان مستقل$", 8, 3)
    time.sleep(2)
    if find("^اسمح$"):
        tap("^اسمح$")
        time.sleep(1.5)
        tap("(?i)While using the app", 8, 0)
        time.sleep(4)
    tap("AndroidWifi")
    time.sleep(1)
    tap("^اتصل$", 5, 2)
    time.sleep(5)
    if find("^Connect$"):
        tap("^Connect$", 8, 0)
    wait("^أوقف الاتصال المستقل$", 40)
    time.sleep(3)
    air = [loop(u, "through the link over Wi-Fi") for _ in range(3)]
    check("every visit over Wi-Fi arrives", all(air) or not direct, air)
    fresh(u)
    tab("العنوان")
    top()
    tap("^أوقف الاتصال المستقل$", 8, 2)
    time.sleep(3)


def reboot():
    say("== the phone is restarted")
    u = (spaces() or [""])[0]
    if not check("there is a space to try", u):
        return
    fresh(u)
    tab("العنوان")
    top()
    if not find("^أوقف الاتصال المستقل$"):
        tap("^بيانات الشريحة$", 8, 3, last=True)
        wait("^أوقف الاتصال المستقل$", 25)
    adb("reboot")
    time.sleep(25)
    adb("wait-for-device", timeout=240)
    for _ in range(80):
        if sh("getprop sys.boot_completed") == "1":
            break
        time.sleep(3)
    time.sleep(30)
    sh("input keyevent 82; settings put global hide_error_dialogs 1")
    mobile()
    up = False
    for _ in range(30):
        if "tun0" in sh("ip -4 -o addr"):
            up = True
            break
        time.sleep(3)
    network()
    check("the second device gets its address back by itself", up, sh("pm list users"))
    t = time.time()
    sh("am start --user %s -n %s/.Probe" % (u, PROBE))
    wait(r"^uid ", 40)
    shot("after_restart")
    seen = on_screen(600)
    check("its apps are online again, on that address", "tun" in seen and "Hello" in seen and server.hits("/probe", t), seen)


def insidewifi():
    say("== the space on a Wi-Fi link of its own")
    u = (spaces() or [""])[0]
    if not check("there is a space to try", u):
        return
    fresh(u)
    tab("العنوان")
    top()
    tap("^واي فاي بعنوان مستقل$", 8, 3)
    time.sleep(2)
    if find("^اسمح$"):
        tap("^اسمح$")
        time.sleep(1.5)
        tap("(?i)While using the app", 8, 0)
        time.sleep(4)
    ok = wait("AndroidWifi", 15)
    shot("inside_networks")
    tap("AndroidWifi")
    time.sleep(1)
    tap("^اتصل$", 5, 2)
    time.sleep(5)
    shot("inside_wifi_system")
    say("  system:", on_screen())
    tap("^Connect$", 8, 0)
    ok = wait("^أوقف الاتصال المستقل$", 40)
    shot("inside_wifi")
    check("the space joins over Wi-Fi by itself", ok, on_screen(700))
    network()
    t = time.time()
    if PROBE in sh("pm list packages --user %s" % u):
        sh("am force-stop --user %s %s" % (u, PROBE))
        sh("am start --user %s -n %s/.Probe" % (u, PROBE))
        wait(r"^uid ", 40)
        shot("probe_wifi")
        seen = on_screen(600)
        check("its apps use that link", "tun" in seen and "Hello" in seen and server.hits("/probe", t), seen)
    fresh(u)
    tab("العنوان")
    top()
    tap("^أوقف الاتصال المستقل$", 8, 2)
    time.sleep(3)


def wipe():
    say("== deleting the space")
    u = (spaces() or [""])[0]
    if not check("there is a space to try", u):
        return
    fresh(u)
    tab("الفحص")
    time.sleep(1)
    shot("check_inside")
    tap("^أرسل التقرير$", 5, 3)
    time.sleep(3)
    shot("send_report")
    check("the report can be sent", find("تقرير «جهازي الثاني»"), on_screen(500))
    key("KEYCODE_BACK")
    time.sleep(1)
    fresh(u)
    tab("الفحص")
    tap("^رمز للجهاز الثاني غير رمز هاتفك$", 5, 5)
    time.sleep(3)
    shot("own_lock")
    say("  own lock:", on_screen(500))
    check("Android offers a lock for the space alone", find("(?i)work|screen lock|pattern|pin"), on_screen(300))
    fresh(u)
    tab("الفحص")
    tap("^احذف الجهاز الثاني$", 5, 5)
    time.sleep(1)
    shot("wipe")
    tap("^احذفه نهائيًا$", 5, 0)
    time.sleep(6)
    check("the space is gone", not spaces(), sh("pm list users"))


def wireless():
    say("== the isolated space, the wireless way")
    root(False)
    fresh()
    tab("الأجهزة")
    time.sleep(2)
    shot("home_again")
    tap("^أنشئ الجهاز الثاني$", 8, 2)
    time.sleep(1)
    tap("^برمز الإقران$", 8, 3)
    time.sleep(1)
    shot("pair_steps")
    if tap("^افتح معلومات الهاتف$", 3, 1):             # the person turns the developer options on by hand
        time.sleep(3)
        shot("about_phone")
        for _ in range(3):
            if not tap("^Build number$", 5, 8):
                break
            time.sleep(1)
            n = find("^Build number$")
            for _ in range(8):
                sh("input tap %d %d" % (n[1], n[2]))
                time.sleep(.25)
            time.sleep(1)
            if sh("settings get global development_settings_enabled") == "1":
                break
        time.sleep(1)
        start()
        allow_notes()
        shot("pair_ready")
        check("our page notices that the developer options are on", wait("^ابدأ وافتح الإعدادات$", 10), on_screen(600))
    tap("^ابدأ وافتح الإعدادات$", 8, 3)
    time.sleep(3)
    shot("pair_settings")
    say("  settings:", on_screen())
    if not tap("^Wireless debugging$", 8, 12):
        return check("wireless debugging is reachable", False)
    time.sleep(2)
    n = find("(?i)use wireless debugging")
    shot("wireless_page")
    if n:
        sh("input tap %d %d" % (n[1], n[2]))
        time.sleep(2)
        if find("(?i)allow wireless debugging on this network"):
            shot("wireless_ask")
            tap("(?i)^always allow", 3, 0)
            tap("^Allow$", 3, 0)
            time.sleep(2)
    shot("wireless_on")
    tap("(?i)^pair device with pairing code$", 8, 2)
    time.sleep(3)
    shot("wireless_code")
    ts = texts()
    code = next((t for t in ts if re.fullmatch(r"\d{6}", t)), None)
    say("  dialog:", " | ".join(ts)[:300])
    if not check("Android shows the digits", code):
        return
    sh("cmd statusbar expand-notifications")
    time.sleep(2)
    shot("notification")
    say("  shade:", on_screen(600))
    if tap("^اكتب الرمز$", 8, 0):
        time.sleep(1.5)
        sh("input text %s" % code)
        time.sleep(1)
        shot("typed")
        if not tap("(?i)^send$|^إرسال$", 3, 0):
            key("KEYCODE_ENTER")
    time.sleep(4)
    shot("pairing")
    done = False
    for _ in range(30):
        if spaces() and PKG in sh("dumpsys device_policy | grep -A3 'Profile Owner'"):
            done = True
            break
        time.sleep(3)
    sh("cmd statusbar collapse")
    time.sleep(3)
    shot("paired")
    say("  users:", sh("pm list users"))
    say("  screen:", on_screen(600))
    say("  owner:", sh("dumpsys device_policy | grep -A4 'Profile Owner'")[:300])
    check("the space is made without the usual way", done)
    start()
    time.sleep(2)
    shot("home_after_pairing")
    check("the phone's screen sees it", wait("^ادخل إليه$", 15), on_screen())
    tap("^ادخل إليه$", 5, 2)
    time.sleep(3)
    allow_notes()
    ok = wait("أنت داخل", 25)
    time.sleep(4)
    shot("entered")
    check("one tap goes in", ok, on_screen(600))
    inside("wireless")


def taken():
    say("== another space holds the place")
    u = (spaces() or [""])[0]
    if u:
        sh("pm remove-user " + u)
        time.sleep(4)
    say(sh("pm create-user --profileOf 0 --managed Other"), sh("pm list users"))
    say("  the door was closed behind us:", sh("settings get global adb_wifi_enabled"))
    check("wireless debugging was switched off afterwards", sh("settings get global adb_wifi_enabled") == "0")
    sh("settings put global adb_wifi_enabled 1")
    sh("am force-stop --user 0 " + PKG)
    fresh()
    tab("الأجهزة")
    time.sleep(2)
    tap("^أنشئ الجهاز الثاني$", 8, 2)
    time.sleep(1)
    shot("refused")
    check("the refusal is explained", find("ملف عمل آخر"), on_screen(700))
    tap("^برمز الإقران$", 8, 3)
    time.sleep(1)
    if find("^ابدأ وافتح الإعدادات$"):
        tap("^ابدأ وافتح الإعدادات$", 5, 3)
        time.sleep(1)
    start()
    ok = wait("استخدم المساحة الموجودة", 60)
    shot("taken")
    check("it connects again without new digits and offers the space that is there", ok, on_screen(700))
    tap("^ملف عمل$", 5, 1)
    ok = wait("أنت داخل|جاهز", 40)
    time.sleep(4)
    shot("joined")
    u = (spaces() or ["0"])[0]
    check("it moves into that space", PKG in sh("pm list packages --user %s %s" % (u, PKG)), on_screen(600))
    # only a guest there, as in Samsung's own spaces: Android asks about the VPN, and everything after that is the same
    say(adb("install", "--user", u, "-r", probe, timeout=120))
    fresh(u)
    tab("العنوان")
    top()
    tap("^بيانات الشريحة$", 8, 3, last=True)
    time.sleep(3)
    shot("guest_vpn")
    tap("^OK$", 6, 0)
    ok = wait("^أوقف الاتصال المستقل$", 25)
    shot("guest_on")
    check("a guest gets the space an address too", ok, on_screen(500))
    t = time.time()
    sh("am start --user %s -n %s/.Probe" % (u, PROBE))
    wait(r"^uid ", 25)
    seen = on_screen(600)
    check("and the apps there use it", "tun" in seen and "Hello" in seen and server.hits("/probe", t), seen)


def night():
    say("== dark")
    sh("cmd uimode night yes")
    fresh()
    tab("الأجهزة")
    time.sleep(1)
    shot("dark_home")
    tab("العنوان")
    shot("dark_address")
    tab("الفحص")
    shot("dark_check")
    sh("cmd uimode night no")


def arabic():
    """Not a check: reads the exact Arabic names Android gives the pages our steps point to."""
    say("== the names in Arabic")
    root()
    sh("setprop persist.sys.locale ar-EG; settings put system system_locales ar-EG; stop; sleep 2; start")
    time.sleep(25)
    adb("wait-for-device")
    for _ in range(60):
        if sh("getprop sys.boot_completed") == "1":
            break
        time.sleep(3)
    time.sleep(15)
    key("KEYCODE_WAKEUP")
    sh("input keyevent 82")
    for name, go in (
        ("about", "android.settings.DEVICE_INFO_SETTINGS"),
        ("developer", "android.settings.APPLICATION_DEVELOPMENT_SETTINGS"),
    ):
        sh("am start -W -a " + go)
        time.sleep(4)
        for k in range(4 if name == "developer" else 2):
            shot("ar_%s_%d" % (name, k))
            say("  %s %d:" % (name, k), on_screen(1500))
            swipe_up()
    top()
    top()
    if tap("اللاسلكي", 5, 10):
        time.sleep(3)
        shot("ar_wireless")
        say("  wireless:", on_screen(1500))


ALL = [first, web, wifi, picks, nodata, create, copy, lock, freeze, steady, reboot, insidewifi, wipe, wireless, taken, night, arabic]
adb("wait-for-device")
sh("settings put global window_animation_scale 0; settings put global transition_animation_scale 0; settings put global animator_duration_scale 0; svc power stayon true; input keyevent 82")
sh("settings put secure show_ime_with_hard_keyboard 0; settings put system screen_off_timeout 1800000")
# the test phone's own apps may stumble while it is still starting; their dialogs must not cover ours
sh("settings put global hide_error_dialogs 1; settings put secure anr_show_background 0")
time.sleep(20)
for _ in range(10):
    n = find("^Wait$") or find("^Close app$")
    if not n:
        break
    say("  a system dialog was in the way:", " | ".join(texts())[:120])
    sh("input tap %d %d" % (n[1], n[2]))
    time.sleep(5)
say("android", sh("getprop ro.build.version.release"), sh("getprop ro.product.model"))
server.start()
say("mobile data ready:", mobile())
say(adb("install", "--user", "0", "-r", apk, timeout=180))
adb("logcat", "-G", "16M")
adb("logcat", "-c")
names = {f.__name__: f for f in ALL}
for step in [names[n] for n in only] if only else [f for f in ALL if f is not arabic]:
    t = time.time()
    try:
        step()
    except Exception:
        say("CRASHED STEP", traceback.format_exc())
        shot("crash")
        RESULTS.append((step.__name__ + " finished", False))
    say("   (%d s)" % (time.time() - t))
lc = adb("logcat", "-d", timeout=120)
own = [l for l in lc.split("\n") if re.search(r"AndroidRuntime|jihaz|ManagedProvisioning|WifiNetworkFactory|adbd|DevicePolicy|Vpn", l)]
open(OUT + "/logcat_own.txt", "w", encoding="utf-8").write("\n".join(own[-6000:]))
crash = [l for l in lc.split("\n") if re.search(r"AndroidRuntime: Process: app\.jihaz\.thani|ANR in app\.jihaz\.thani|Fatal signal.*jihaz", l)]
check("no crash and no freeze anywhere", not crash, crash[:5])
root()
say("app log, phone:", sh("cat /data/data/%s/files/log.txt" % PKG)[:4000])
for u in spaces():
    say("app log, space %s:" % u, sh("cat /data/user/%s/%s/files/log.txt" % (u, PKG))[:4000])
bad = [n for n, ok in RESULTS if not ok]
say("RESULT %d/%d" % (len(RESULTS) - len(bad), len(RESULTS)), "failed:", bad)
