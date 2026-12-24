package app.hatif.jadid;

import android.app.admin.DevicePolicyManager;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.content.pm.ResolveInfo;
import android.net.ConnectivityManager;
import android.net.VpnService;
import android.os.Build;
import java.util.ArrayList;
import java.util.List;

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

    static void choose(Context c, Source s, String detail) throws Exception {
        Source before = source(c);
        String old = detail(c);
        prefs(c).edit().putString("source", s.name()).putString("detail", detail).commit();
        try {
            enforce(c);
        } catch (Exception e) {
            prefs(c).edit().putString("source", before.name()).putString("detail", old).commit();
            throw e;
        }
        if (s != Source.APP) Tunnel.start(c);
    }

    /**
     * Tells Android who carries the new phone's traffic, and to block all of it whenever that one is not running.
     * Android itself keeps this from the moment the device starts, so the modem's address is never used, not even
     * while the carrier is still connecting or after it has crashed.
     */
    static synchronized void enforce(Context c) throws PackageManager.NameNotFoundException {
        if (!Phone.owner(c)) return;                          // Android lets only the owner of a profile decide this
        DevicePolicyManager d = Phone.policy(c);
        ComponentName a = Phone.admin(c);
        String carrier = source(c) == Source.APP && !Phone.off(c) ? detail(c) : c.getPackageName();
        String before = d.getAlwaysOnVpnPackage(a);
        boolean locked = Build.VERSION.SDK_INT >= 29 && d.isAlwaysOnVpnLockdownEnabled(a);
        if (carrier.equals(before) && locked) return;
        // Android lifts the block when the carrier is removed, so it cannot be removed while it is the carrier.
        if (!carrier.equals(c.getPackageName())) d.setUninstallBlocked(a, carrier, true);
        d.setAlwaysOnVpnPackage(a, carrier, true);
        if (before != null && !before.equals(carrier) && !before.equals(c.getPackageName())) {
            d.setUninstallBlocked(a, before, false);
        }
    }

    /** Has Android start the carrier again when it has died. Only Android can do that while no screen of it is open. */
    static void revive(Context c) {
        Source s = source(c);
        if (!Phone.owner(c) || Phone.off(c) || s == Source.NONE) return;
        if (s != Source.APP && Tunnel.state != Tunnel.State.OFF) return;            // (it waits for the SIM or the server)
        if (Lookup.ofApps(c.getSystemService(ConnectivityManager.class)) != null) return;
        try {
            Phone.policy(c).setAlwaysOnVpnPackage(Phone.admin(c), s == Source.APP ? detail(c) : c.getPackageName(), true);
        } catch (PackageManager.NameNotFoundException | RuntimeException e) {
            App.note("start the carrier again", e);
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
