package app.jihaz.thani;

import android.app.admin.DevicePolicyManager;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.ApplicationInfo;
import android.content.pm.PackageManager;
import android.content.pm.ResolveInfo;
import android.graphics.Bitmap;
import android.graphics.Canvas;
import android.graphics.drawable.Drawable;
import android.location.LocationManager;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.Uri;
import android.net.wifi.ScanResult;
import android.net.wifi.WifiInfo;
import android.net.wifi.WifiManager;
import android.os.Build;
import android.webkit.JavascriptInterface;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.Base64;
import java.util.HashSet;
import java.util.List;

/** Everything the page may ask of Android. */
public final class Bridge {
    private final MainActivity a;

    Bridge(MainActivity a) {
        this.a = a;
    }

    private ConnectivityManager cm() {
        return (ConnectivityManager) a.getSystemService(Context.CONNECTIVITY_SERVICE);
    }

    private WifiManager wifi() {
        return (WifiManager) a.getApplicationContext().getSystemService(Context.WIFI_SERVICE);
    }

    private void act(int what, String arg) {
        a.runOnUiThread(new MainActivity.Act(a, what, arg));
    }

    // ------------------------------------------------------------ state

    @JavascriptInterface
    public String state() {
        Json j = new Json();
        try {
            boolean in = Space.inside(a);
            SharedPreferences p = Space.prefs(a);
            j.flag("inside", in).flag("dark", MainActivity.dark(a)).num("sdk", Build.VERSION.SDK_INT);
            j.flag("log", Crash.read(a).length() > 0);
            if (!in) {
                boolean has = Space.other(a) != null, lite = Space.lite(a);
                j.flag("has", has).flag("lite", lite);
                j.flag("can", !has && !lite && Space.dpm(a).isProvisioningAllowed(DevicePolicyManager.ACTION_PROVISION_MANAGED_PROFILE));
                j.flag("box", p.getBoolean("box", false)).text("picks", p.getString("picks", "")).text("sites", p.getString("sites", ""));
                if (!has) {
                    j.text("refusal", Space.refusal(a)).text("others", Space.others(a)).flag("dev", Space.developer(a));
                    j.text("phone", Build.MANUFACTURER + " " + Build.MODEL).text("release", Build.VERSION.RELEASE).text("version", version());
                }
            }
            if (in) {
                boolean own = Space.owner(a);
                j.flag("own", own).flag("ready", !own || p.getBoolean("ready", false));
            }
            j.num("st", TunnelService.state).text("why", TunnelService.why);
            j.text("mode", p.getString("mode", "")).text("ssid", p.getString("ssid", ""));
            j.text("sec", p.getString("sec", "")).text("ip", TunnelService.ip).flag("lock", p.getBoolean("lock", false));
            Relay r = TunnelService.relay;
            j.num("up", r == null ? 0 : r.up).num("down", r == null ? 0 : r.down);
            Network n = cm().getActiveNetwork();
            String kind = "none", at = "";
            if (n != null) {
                NetworkCapabilities c = cm().getNetworkCapabilities(n);
                kind = c == null ? "other" : c.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) ? "wifi"
                        : c.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR) ? "cell" : "other";
                String v = TunnelService.v4(cm().getLinkProperties(n));
                if (v != null) at = v;
            }
            j.text("phoneNet", kind).text("phoneIp", at);
            j.flag("wifiOn", wifi().isWifiEnabled());
            j.num("dual", dual());
        } catch (Throwable e) {
            Crash.note(a, "state", e);
            j.flag("broken", true);
        }
        return j.end();
    }

    private String version() {
        try {
            return a.getPackageManager().getPackageInfo(a.getPackageName(), 0).versionName;
        } catch (Throwable e) {
            return "";
        }
    }

    /** 1: the phone can hold two Wi-Fi links at once. 0: it cannot. */
    private int dual() {
        if (Build.VERSION.SDK_INT < 31) return 0;
        return wifi().isStaConcurrencyForLocalOnlyConnectionsSupported() ? 1 : 0;
    }

    // ------------------------------------------------------------ apps

    @JavascriptInterface
    public String apps() {
        StringBuilder b = new StringBuilder("[");
        try {
            PackageManager pm = a.getPackageManager();
            Intent i = new Intent(Intent.ACTION_MAIN);
            i.addCategory(Intent.CATEGORY_LAUNCHER);
            List<ResolveInfo> l = pm.queryIntentActivities(i, 0);
            HashSet<String> seen = new HashSet<String>();
            seen.add(a.getPackageName());
            for (int k = 0; k < l.size(); k++) {
                ResolveInfo r = l.get(k);
                String pkg = r.activityInfo.packageName;
                if (!seen.add(pkg)) continue;
                ApplicationInfo ai = r.activityInfo.applicationInfo;
                boolean sys = ai != null && (ai.flags & ApplicationInfo.FLAG_SYSTEM) != 0;
                if (b.length() > 1) b.append(',');
                b.append(new Json().text("p", pkg).text("n", String.valueOf(r.loadLabel(pm))).flag("s", sys).end());
            }
        } catch (Throwable e) {
            Crash.note(a, "apps", e);
        }
        return b.append(']').toString();
    }

    @JavascriptInterface
    public String icon(String pkg) {
        try {
            Drawable d = a.getPackageManager().getApplicationIcon(pkg);
            Bitmap m = Bitmap.createBitmap(112, 112, Bitmap.Config.ARGB_8888);
            d.setBounds(0, 0, 112, 112);
            d.draw(new Canvas(m));
            ByteArrayOutputStream o = new ByteArrayOutputStream();
            m.compress(Bitmap.CompressFormat.PNG, 100, o);
            m.recycle();
            return "data:image/png;base64," + Base64.getEncoder().encodeToString(o.toByteArray());
        } catch (Throwable e) {
            return "";
        }
    }

    @JavascriptInterface
    public boolean open(String pkg) {
        try {
            Intent i = a.getPackageManager().getLaunchIntentForPackage(pkg);
            if (i == null) return false;
            i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            a.startActivity(i);
            return true;
        } catch (Throwable e) {
            Crash.note(a, "open " + pkg, e);
            return false;
        }
    }

    @JavascriptInterface
    public boolean web(String url) {
        try {
            Intent i = new Intent(Intent.ACTION_VIEW, Uri.parse(url));
            i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            a.startActivity(i);
            return true;
        } catch (Throwable e) {
            Crash.note(a, "web", e);
            return false;
        }
    }

    @JavascriptInterface
    public void details(String pkg) {
        try {
            a.startActivity(new Intent("android.settings.APPLICATION_DETAILS_SETTINGS", Uri.parse("package:" + pkg)));
        } catch (Throwable e) {
            Crash.note(a, "details " + pkg, e);
        }
    }

    /** From the phone: hand one app over to the second device. */
    @JavascriptInterface
    public boolean copy(String pkg, String label) {
        try {
            PackageManager pm = a.getPackageManager();
            ApplicationInfo ai = pm.getApplicationInfo(pkg, 0);
            String[] more = ai.splitSourceDirs;
            String[] parts = new String[more == null ? 1 : more.length + 1];
            parts[0] = ai.sourceDir;
            if (more != null) System.arraycopy(more, 0, parts, 1, more.length);
            Intent i = new Intent(Space.CLONE);
            i.addCategory(Intent.CATEGORY_DEFAULT);
            i.putExtra("pkg", pkg);
            i.putExtra("label", label);
            i.putExtra("system", (ai.flags & ApplicationInfo.FLAG_SYSTEM) != 0);
            i.putExtra("parts", parts);
            List<ResolveInfo> l = pm.queryIntentActivities(i, 0);
            for (int k = 0; k < l.size(); k++) {
                ResolveInfo r = l.get(k);
                if (a.getPackageName().equals(r.activityInfo.packageName)) continue;
                i.setComponent(new ComponentName(r.activityInfo.packageName, r.activityInfo.name));
                a.startActivity(i);
                return true;
            }
            Crash.note(a, "copy: no way across, " + l.size() + " handlers", null);
        } catch (Throwable e) {
            Crash.note(a, "copy " + pkg, e);
        }
        return false;
    }

    // ------------------------------------------------------------ wi-fi

    @JavascriptInterface
    public String scan() {
        try {
            if (a.checkSelfPermission("android.permission.ACCESS_FINE_LOCATION") != PackageManager.PERMISSION_GRANTED) return "{\"need\":\"place\"}";
            LocationManager lm = (LocationManager) a.getSystemService(Context.LOCATION_SERVICE);
            if (!lm.isLocationEnabled()) return "{\"need\":\"gps\"}";
            if (!wifi().isWifiEnabled()) return "{\"need\":\"wifi\"}";
            wifi().startScan();
            WifiInfo me = wifi().getConnectionInfo();
            String at = me == null || me.getBSSID() == null ? "" : me.getBSSID();
            List<ScanResult> l = wifi().getScanResults();
            StringBuilder b = new StringBuilder("{\"list\":[");
            for (int i = 0; i < l.size(); i++) {
                ScanResult s = l.get(i);
                if (s.SSID == null || s.SSID.length() == 0) continue;
                if (b.charAt(b.length() - 1) != '[') b.append(',');
                b.append(new Json().text("ssid", s.SSID).text("bssid", s.BSSID).num("level", s.level)
                        .num("freq", s.frequency).text("sec", sec(s.capabilities)).flag("mine", at.equalsIgnoreCase(s.BSSID)).end());
            }
            return b.append("]}").toString();
        } catch (Throwable e) {
            Crash.note(a, "scan", e);
            return "{\"list\":[]}";
        }
    }

    private static String sec(String c) {
        if (c == null) return "open";
        if (c.contains("EAP") || c.contains("WEP")) return "no";
        if (c.contains("PSK")) return "wpa2";
        if (c.contains("SAE")) return "wpa3";
        return "open";
    }

    // ------------------------------------------------------------ the separate connection

    @JavascriptInterface
    public void joinWifi(String ssid, String bssid, String pass, String sec) {
        Space.prefs(a).edit().putString("mode", "wifi").putString("ssid", ssid).putString("bssid", bssid)
                .putString("pass", pass).putString("sec", sec).commit();
        act(MainActivity.LINK, "");
    }

    @JavascriptInterface
    public void joinCell() {
        Space.prefs(a).edit().putString("mode", "cell").commit();
        act(MainActivity.LINK, "");
    }

    @JavascriptInterface
    public void rejoin() {
        act(MainActivity.LINK, "");
    }

    @JavascriptInterface
    public void leave() {
        act(MainActivity.UNLINK, "");
    }

    /** With the lock on, Android itself refuses the internet to the second device unless our link is up. */
    @JavascriptInterface
    public boolean lock(boolean on) {
        try {
            Space.dpm(a).setAlwaysOnVpnPackage(Space.admin(a), on ? a.getPackageName() : null, on);
            Space.prefs(a).edit().putBoolean("lock", on).commit();
            return true;
        } catch (Throwable e) {
            Crash.note(a, "lock " + on, e);
            return false;
        }
    }

    /** Asks a public service how each side looks from the internet. */
    @JavascriptInterface
    public void check() {
        new Thread(new Check(cm().getActiveNetwork(), TunnelService.net), "check").start();
    }

    private static final class Check implements Runnable {
        private final Network phone, mine;

        Check(Network phone, Network mine) {
            this.phone = phone;
            this.mine = mine;
        }

        public void run() {
            String p = look(phone);
            String m = mine == null ? p : look(mine);
            MainActivity.call("seen(" + Json.quote(p) + "," + Json.quote(m) + ")");
        }

        private static String look(Network n) {
            if (n == null) return "";
            String[] at = {"https://api.ipify.org", "https://checkip.amazonaws.com", "https://ipv4.icanhazip.com"};
            for (int i = 0; i < at.length; i++) {
                try {
                    HttpURLConnection c = (HttpURLConnection) n.openConnection(new URL(at[i]));
                    c.setConnectTimeout(7000);
                    c.setReadTimeout(7000);
                    InputStream in = c.getInputStream();
                    byte[] b = new byte[64];
                    int k = 0;
                    while (k < b.length) {
                        int r = in.read(b, k, b.length - k);
                        if (r <= 0) break;
                        k += r;
                    }
                    in.close();
                    c.disconnect();
                    String s = new String(b, 0, k, "UTF-8").trim();
                    if (s.length() > 6 && s.length() < 46) return s;
                } catch (IOException e) {
                    continue;
                }
            }
            return "";
        }
    }

    // ------------------------------------------------------------ simple mode: no new space, everything in this app

    @JavascriptInterface
    public void box(boolean on) {
        Space.prefs(a).edit().putBoolean("box", on).commit();
    }

    @JavascriptInterface
    public void sites(String list) {
        Space.prefs(a).edit().putString("sites", list).commit();
    }

    /** Package names, separated by commas, that should use the second address. */
    @JavascriptInterface
    public void picks(String list) {
        Space.prefs(a).edit().putString("picks", list).commit();
        if (TunnelService.state == TunnelService.ON) act(MainActivity.APPS, "");
    }

    @JavascriptInterface
    public boolean page(String url) {
        if (TunnelService.state != TunnelService.ON) return false;
        act(MainActivity.PAGE, url);
        return true;
    }

    @JavascriptInterface
    public void clear() {
        act(MainActivity.CLEAR, "");
    }

    // ------------------------------------------------------------ the rest

    @JavascriptInterface
    public void create() {
        act(MainActivity.CREATE, "");
    }

    @JavascriptInterface
    public void enter() {
        act(MainActivity.ENTER, "");
    }

    @JavascriptInterface
    public void askPlace() {
        act(MainActivity.PLACE, "");
    }

    @JavascriptInterface
    public void show(String screen) {
        act(MainActivity.SHOW, screen);
    }

    @JavascriptInterface
    public void wipe() {
        act(MainActivity.WIPE, "");
    }

    @JavascriptInterface
    public String log() {
        return Crash.read(a);
    }

    @JavascriptInterface
    public void copyLog() {
        ClipboardManager c = (ClipboardManager) a.getSystemService(Context.CLIPBOARD_SERVICE);
        c.setPrimaryClip(ClipData.newPlainText("log", Crash.read(a)));
        Crash.write(a, "");
    }
}
