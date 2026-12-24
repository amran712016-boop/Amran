package app.hatif.jadid;

import android.app.admin.DevicePolicyManager;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.content.pm.ResolveInfo;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.VpnService;
import android.os.Build;
import android.os.SystemClock;
import android.util.Log;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.atomic.AtomicBoolean;

/** Where the new phone's internet address comes from. Until the user has chosen, it has no internet at all. */
final class Address {
    enum Source {
        NONE,
        /** The SIM's own data connection, while the main phone stays on the modem's Wi-Fi. */
        SIM,
        /** A WireGuard server the user has a file for. */
        SERVER,
        /** Any VPN app installed in the new phone. */
        APP
    }

    private Address() {}

    private static SharedPreferences prefs(Context c) {
        return c.getSharedPreferences("address", Context.MODE_PRIVATE);
    }

    static Source source(Context c) {
        try {
            return Source.valueOf(prefs(c).getString("source", "NONE"));
        } catch (IllegalArgumentException e) {
            return Source.NONE;
        }
    }

    /** The chosen server's name, or the chosen app's package. */
    static String detail(Context c) {
        return prefs(c).getString("detail", "");
    }

    private static void keep(Context c, Source s, String detail) {
        prefs(c).edit().putString("source", s.name()).putString("detail", detail).remove("worked").commit();
    }

    /** Not for the main thread. */
    static synchronized void choose(Context c, Source s, String detail) throws Exception {
        Source before = source(c);
        String old = detail(c);
        choosing = true;
        keep(c, s, detail);
        Tunnel.tell();
        try {
            enforce(c);
        } catch (Exception e) {
            keep(c, before, old);
            enforce(c);
            throw e;
        } finally {
            choosing = false;
            Tunnel.tell();
        }
        if (s != Source.APP) Tunnel.start(c);
    }

    /**
     * Tells Android who carries the new phone's traffic, and to block all of it whenever that one is not running.
     * Android itself keeps this from the moment the device starts, so the modem's address is never used, not even
     * while the carrier is still connecting or after it has crashed. Not for the main thread.
     */
    static synchronized void enforce(Context c) throws PackageManager.NameNotFoundException {
        if (!Phone.owner(c)) return;                          // Android lets only the owner of a profile decide this
        String us = c.getPackageName(), carrier = source(c) == Source.APP && !Phone.off(c) ? detail(c) : us;
        for (long since = SystemClock.elapsedRealtime(); ; SystemClock.sleep(200)) {
            String before = Phone.policy(c).getAlwaysOnVpnPackage(Phone.admin(c));
            if (carrier.equals(before) && Build.VERSION.SDK_INT >= 29 && lockedNow(c)) return;
            try {
                // Android lifts the block when the carrier is removed, so it cannot be removed while it is the carrier.
                if (!carrier.equals(us)) removable(c, carrier, false);
                lock(c, carrier);
                if (before != null && !before.equals(carrier) && !before.equals(us)) removable(c, before, true);
                long waited = SystemClock.elapsedRealtime() - since;
                if (waited > 1000) Log.i("NewPhone", "locked after " + waited + " ms");
                lockedNow(c);
                return;
            } catch (PackageManager.NameNotFoundException | RuntimeException e) {
                // On a busy device Android's service for VPNs learns some seconds late of a new phone, and of one that has just
                // started. Until then it says that there is no carrier, and refuses any.
                if (before == null && e instanceof UnsupportedOperationException && SystemClock.elapsedRealtime() - since < 60_000) continue;
                // It also lifts the block when it refuses an app. Then this one holds it.
                if (!carrier.equals(us)) {
                    lock(c, us);
                    removable(c, carrier, true);
                }
                lockedNow(c);
                throw e;
            }
        }
    }

    private static void lock(Context c, String carrier) throws PackageManager.NameNotFoundException {
        Phone.policy(c).setAlwaysOnVpnPackage(Phone.admin(c), carrier, true);
    }

    private static void removable(Context c, String app, boolean yes) {
        Phone.policy(c).setUninstallBlocked(Phone.admin(c), app, !yes);
    }

    private static volatile Boolean locked;                      // what Android said last

    /** Whether Android really blocks everything that does not go through the carrier. For the screens: they never wait for it. */
    static boolean locked(Context c) {
        Boolean known = locked;
        return known == null ? lockedNow(c) : known;
    }

    /** The same, asked at this moment. Not for the main thread: see {@link Phone#systemApps}. */
    static boolean lockedNow(Context c) {
        if (!Phone.owner(c)) return false;
        DevicePolicyManager d = Phone.policy(c);
        ComponentName a = Phone.admin(c);
        boolean now = d.getAlwaysOnVpnPackage(a) != null && (Build.VERSION.SDK_INT < 29 || d.isAlwaysOnVpnLockdownEnabled(a));
        boolean news = locked == null || locked != now;
        locked = now;
        if (news) Tunnel.tell();
        return now;
    }

    /**
     * Makes sure that the lock is on, and has Android start the carrier again when it has died: only Android can do that
     * while no screen of it is open.
     */
    static void heal(Context c) {
        if (!Phone.owner(c)) return;
        if (source(c) == Source.APP && !installed(c, detail(c))) keep(c, Source.NONE, "");
        Source s = source(c);
        try {
            enforce(c);
            if (Phone.off(c) || s == Source.NONE) return;
            if (s != Source.APP) {
                if (Tunnel.state == Tunnel.State.OFF) lock(c, c.getPackageName());
                return;
            }
            Network n = Lookup.ofApps(c.getSystemService(ConnectivityManager.class));
            if (n != null) {
                prefs(c).edit().putBoolean("worked", true).apply();
                if (Deaf.possible(c, detail(c)) && Lookup.ask(n) == null) cure(c);
            } else if (prefs(c).getBoolean("worked", false)) {
                // (an app nobody has signed in to yet would only ask for that, four times an hour)
                lock(c, detail(c));
            }
        } catch (PackageManager.NameNotFoundException | RuntimeException e) {
            App.note("start the carrier again", e);
            Phone.attempt("lock the internet", () -> enforce(c));
        }
    }

    private static final AtomicBoolean curing = new AtomicBoolean();
    private static volatile boolean choosing;

    /** Whether the carrier is just being changed. What is connected is then not what the user has chosen. */
    static boolean changing() {
        return choosing || curing.get();
    }

    /**
     * For a VPN app that is connected and hears nothing, see {@link Deaf}: this app takes its place for a moment, with a
     * tunnel that leads nowhere, so nothing gets out meanwhile. Not for the main thread.
     */
    static void cure(Context c) {
        String app = detail(c);
        if (source(c) != Source.APP || Phone.off(c) || !Deaf.possible(c, app) || !curing.compareAndSet(false, true)) return;
        try {
            lock(c, c.getPackageName());
            Deaf.waitForOurs(c, app);
        } catch (PackageManager.NameNotFoundException | RuntimeException e) {
            App.note("cure " + app, e);
        }
        curing.set(false);
        Phone.attempt("lock the internet", () -> enforce(c));        // to it again, or to what the user has chosen since
        if (source(c) != Source.APP || !app.equals(detail(c))) removable(c, app, true);
    }

    private static boolean installed(Context c, String app) {
        try {
            return c.getPackageManager().getApplicationInfo(app, 0).enabled;
        } catch (PackageManager.NameNotFoundException e) {
            return false;
        }
    }

    /** Whether a VPN app lets Android keep it on. Without that, nothing would hold the new phone to its address. */
    static boolean lasting(ResolveInfo app) {
        return app.serviceInfo.metaData == null
                || app.serviceInfo.metaData.getBoolean(VpnService.SERVICE_META_DATA_SUPPORTS_ALWAYS_ON, true);
    }

    /** VPN apps installed in this phone, other than this one. */
    static List<ResolveInfo> apps(Context c) {
        List<ResolveInfo> l = new ArrayList<>();
        List<String> seen = new ArrayList<>(List.of(c.getPackageName()));
        for (ResolveInfo r : c.getPackageManager().queryIntentServices(
                new Intent(VpnService.SERVICE_INTERFACE), PackageManager.GET_META_DATA)) {
            if (seen.contains(r.serviceInfo.packageName)) continue;
            seen.add(r.serviceInfo.packageName);
            l.add(r);
        }
        return l;
    }
}
