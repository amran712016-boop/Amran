"""The finished, signed file as the person receives it: installed over the version they have, then used."""
import re, sys, time
from phone import *

PKG = "app.jihaz.thani"
old, new = sys.argv[1], sys.argv[2]


def start():
    sh("am start -a android.intent.action.MAIN -c android.intent.category.LAUNCHER -n %s/.MainActivity" % PKG)
    time.sleep(4)
    if find("(?i)send you notifications"):
        tap("^Allow$", 4, 0)
        time.sleep(1)


adb("wait-for-device")
sh("settings put global hide_error_dialogs 1; settings put global window_animation_scale 0; settings put global animator_duration_scale 0; svc power stayon true; input keyevent 82")
time.sleep(20)
say("android", sh("getprop ro.build.version.release"), sh("getprop ro.product.cpu.abilist"))
adb("logcat", "-c")
say("old:", adb("install", old, timeout=180))
start()
shot("old")
say("  ", sh("dumpsys package %s | grep -E 'versionName|versionCode'" % PKG))
# leave something behind, as a person would have
tap("^افتح الوضع البسيط$", 8, 3)
time.sleep(2)
shot("old_simple")
r = adb("install", "-r", new, timeout=300)
check("the new version installs over the old one", "Success" in r, r)
v = sh("dumpsys package %s | grep versionName" % PKG)
check("it is version 2.0 now", "2.0" in v, v)
start()
shot("new")
check("it opens after the update", find("^جهازي الثاني$") and find("^أنشئ الجهاز الثاني$"), " | ".join(texts())[:400])
tap("^العنوان$", 5, 0)
time.sleep(1)
tap("^بيانات الشريحة$", 8, 3, last=True)
ok = wait("^أوقف الاتصال المستقل$", 30)
shot("address")
check("it connects", ok, " | ".join(texts())[:300])
tap("^الأجهزة$", 5, 0)
time.sleep(1.5)
tap("^أضف جهاز ويب$", 5, 3)
time.sleep(1)
if not find("اسمه، مثل"):
    tap("^أضف جهاز ويب$", 5, 3)
tap("اسمه، مثل", 5, 0)
sh("input text Work")
tap("^أنشئه$", 5, 2)
ok = wait("^مواقعه$", 30)
shot("web")
check("a web device opens", ok, " | ".join(texts())[:300])
tap("^بحث Google$", 5, 0)
time.sleep(12)
shot("google")
check("a real site opens in it", find("(?i)google"), " | ".join(texts())[:400])
lc = adb("logcat", "-d", timeout=120)
bad = [l for l in lc.split("\n") if re.search(r"AndroidRuntime: Process: app\.jihaz\.thani|ANR in app\.jihaz\.thani|Fatal signal.*jihaz", l)]
check("no crash", not bad, bad[:3])
open(OUT + "/logcat_own.txt", "w", encoding="utf-8").write("\n".join(l for l in lc.split("\n") if re.search("jihaz|AndroidRuntime", l))[-400000:])
bad = [n for n, ok in RESULTS if not ok]
say("RESULT %d/%d" % (len(RESULTS) - len(bad), len(RESULTS)), "failed:", bad)
