"""Uses the app the way a person would, on a real Android, and keeps pictures and logs of every step."""
import sys, time, traceback
from phone import *

PKG = "app.jihaz.thani"
apk = sys.argv[1]


def start(user="0"):
    sh("am start --user %s -n %s/.MainActivity" % (user, PKG))
    time.sleep(3)


def network():
    say("--- network")
    say(sh("ip -4 -o addr | grep -v ' lo '"))
    say(sh("dumpsys connectivity | grep -E 'NetworkAgentInfo|Active default' | cut -c1-260 | head -12"))


def simple():
    say("== simple mode")
    start()
    shot("first")
    say("  screen:", " | ".join(texts())[:900])
    check("first screen readable", find("جهازي الثاني"))
    tap("افتح الوضع البسيط")
    time.sleep(2)
    shot("simple")
    # over the SIM
    tap("أعطه عنوان")
    shot("choose")
    tap("^بيانات الشريحة")
    time.sleep(6)
    ok = wait("^عنوان الجهاز الثاني", 25)
    shot("sim")
    check("simple mode connects over the SIM", ok, " | ".join(texts())[:300])
    network()
    tap("أضف موقع")
    time.sleep(1)
    shot("site")
    n = find("example.com") or find("عنوان الموقع")
    if n:
        sh("input tap %d %d" % (n[1], n[2] + (0 if n[0] == "example.com" else 90)))
        time.sleep(1)
        sh("input text example.com")
        key("KEYCODE_BACK")
        tap("^أضفه")
    time.sleep(1)
    tap("^example$|^example")
    time.sleep(10)
    shot("page")
    check("a page opens over the SIM", wait("Example Domain|documentation examples", 20), " | ".join(texts())[:300])
    key("KEYCODE_BACK")
    time.sleep(1)
    start()
    for _ in range(3):
        swipe_down()
    tap("أوقف العنوان")
    time.sleep(3)
    check("stops", wait("لا عنوان خاص", 10))
    # over a separate Wi-Fi link
    tap("أعطه عنوان")
    tap("واي فاي بعنوان")
    time.sleep(2)
    shot("wifi_permission")
    if find("^اسمح$"):
        tap("^اسمح$")
        time.sleep(2)
        shot("system_permission")
        tap("While using the app|أثناء استخدام", 8, 0)
        time.sleep(3)
    shot("networks")
    say("  networks:", " | ".join(texts())[:500])
    if tap("AndroidWifi", 10):
        time.sleep(1)
        shot("password")
        tap("^اتصل$")
        time.sleep(4)
        shot("system_wifi")
        say("  system:", " | ".join(texts())[:500])
        if find("AndroidWifi"):
            tap("AndroidWifi", 15, 0)
            time.sleep(2)
        if find("^Connect$"):
            tap("^Connect$", 5, 0)
        time.sleep(10)
        shot("wifi")
        ok = wait("^عنوان الجهاز الثاني", 30)
        shot("wifi_after")
        check("simple mode connects over separate Wi-Fi", ok, " | ".join(texts())[:300])
        network()
        tap("^X$|^example")
        time.sleep(9)
        shot("wifi_page")
        key("KEYCODE_BACK")
        start()
        for _ in range(3):
            swipe_down()
        tap("أوقف العنوان", 8)


def full():
    say("== full second device")
    start()
    n = [x for x in nodes() if x[0] == "خيارات"]
    if n:
        sh("input tap %d %d" % (n[0][1], n[0][2]))
        time.sleep(1)
        tap("أنشئ مساحة معزولة")
    time.sleep(1)
    shot("create")
    tap("أنشئ الجهاز الثاني|جرّب إنشاءها")
    for i in range(40):
        ns = nodes()
        b = find(r"(?i)^(accept & continue|accept and continue|agree|continue|next|i agree|got it|ok)$", ns)
        if find("أنت داخل", ns):
            break
        if b:
            shot("setup")
            say("  setup:", " | ".join(x[0] for x in ns if x[0])[:300])
            sh("input tap %d %d" % (b[1], b[2]))
        time.sleep(3)
    shot("created")
    say(sh("pm list users"))
    say("  screen:", " | ".join(texts())[:600])
    ids = [u for u in re.findall(r"UserInfo\{(\d+):", sh("pm list users")) if u != "0"]
    if not check("Android creates the isolated space", ids):
        return
    u = ids[0]
    start(u)
    time.sleep(2)
    shot("inside")
    check("our screen opens inside it", wait("أنت داخل", 20), " | ".join(texts())[:300])
    tap("أعطه عنوان")
    tap("^بيانات الشريحة")
    time.sleep(3)
    shot("vpn_question")
    tap("^OK$|^موافق$", 8, 0)
    time.sleep(6)
    ok = wait("^عنوان الجهاز الثاني", 25)
    shot("inside_on")
    check("the isolated space gets its own address", ok, " | ".join(texts())[:300])
    network()
    adb("root")
    time.sleep(4)
    uid = int(u) * 100000 + 10999
    say("  as an app of the space:", sh("su %d curl -s -m 20 -o /dev/null -w '%%{http_code} from %%{local_ip}' http://example.com" % uid, 40))
    say("  as an app of the phone:", sh("su 10999 curl -s -m 20 -o /dev/null -w '%{http_code} from %{local_ip}' http://example.com", 40))
    r = sh("su %d curl -s -m 25 -o /dev/null -w '%%{http_code}' https://www.google.com" % uid, 40)
    check("apps inside reach the internet through it", r.endswith("200"), r)
    say(sh("su %d ping -c1 -W2 8.8.8.8" % uid))


from phone import RESULTS
import re
adb("wait-for-device")
sh("settings put global window_animation_scale 0; settings put global transition_animation_scale 0; settings put global animator_duration_scale 0; svc power stayon true; input keyevent 82")
say("android", sh("getprop ro.build.version.release"), sh("getprop ro.product.model"))
say(adb("install", "-r", apk, timeout=180))
adb("logcat", "-c")
for step in (simple, full):
    try:
        step()
    except Exception:
        say("CRASHED STEP", traceback.format_exc())
        shot("crash")
lc = adb("logcat", "-d", timeout=120)
open(OUT + "/logcat.txt", "w", encoding="utf-8").write(lc)
own = [l for l in lc.split("\n") if re.search(r"AndroidRuntime|jihaz|ManagedProvisioning|WifiNetworkFactory|chromium", l)]
open(OUT + "/logcat_own.txt", "w", encoding="utf-8").write("\n".join(own[-3000:]))
say("app log:", sh("run-as %s cat files/log.txt" % PKG)[:3000])
bad = [n for n, ok in RESULTS if not ok]
say("RESULT %d/%d" % (len(RESULTS) - len(bad), len(RESULTS)), "failed:", bad)
