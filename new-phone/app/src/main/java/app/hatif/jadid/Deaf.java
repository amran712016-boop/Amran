package app.hatif.jadid;

import android.content.Context;
import android.content.SharedPreferences;
import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
import android.net.ConnectivityManager;
import android.net.Network;
import android.os.SystemClock;

/**
 * A fault of Android's, and what this app does about it. After an update of a VPN app Android starts it again at once, to
 * connect, and some moments later tells its firewall about the updated app. If the app has a tunnel by then, the firewall
 * counts it among those that must go through that tunnel: nothing from outside reaches the VPN app any more, and it stays
 * so until the device restarts. Seen on Android 15 and 16, and known in every VPN app.
 */
final class Deaf {
    private static final int OVER = 8_000, NEVER_CAME = 30_000, RECENT = 120_000, CONNECTING = 60_000;
    private static final long started = SystemClock.elapsedRealtime();
    private static volatile long told;

    private Deaf() {}

    private static SharedPreferences prefs(Context c) {
        return c.getSharedPreferences("deaf", Context.MODE_PRIVATE);
    }

    /** When the app was last updated, or 0 when it is as it was installed. */
    private static long updated(Context c, String app) {
        try {
            PackageInfo p = c.getPackageManager().getPackageInfo(app, 0);
            return p.lastUpdateTime > p.firstInstallTime ? p.lastUpdateTime : 0;
        } catch (PackageManager.NameNotFoundException e) {
            return 0;
        }
    }

    // ---------------------------------------------------------------- this app's own tunnel: it waits until that is over

    /** Android is telling everybody of this app's update just now. */
    static void told() {
        told = SystemClock.elapsedRealtime();
    }

    /** For how many milliseconds this app is not to connect yet. The new phone stays locked meanwhile. */
    static long wait(Context c) {
        long updated = updated(c, c.getPackageName()), known = prefs(c).getLong("known", -1);
        if (updated == known) return 0;
        long now = SystemClock.elapsedRealtime(), ago = System.currentTimeMillis() - updated;
        long left = told > 0 ? told + OVER - now : known >= 0 && ago >= 0 && ago < RECENT ? started + NEVER_CAME - now : 0;
        if (left > 0) return left;
        prefs(c).edit().putLong("known", updated).apply();
        return 0;
    }

    // ---------------------------------------------------------------- a VPN app the user has chosen: it can be cured

    /** Whether the app may be deaf, when it is connected and nothing comes back. */
    static boolean possible(Context c, String app) {
        long updated = updated(c, app), ago = System.currentTimeMillis() - updated;
        return updated > 0 && ago > CONNECTING && ago < SystemClock.elapsedRealtime() && updated != prefs(c).getLong("cured", 0)
                && Lookup.works(c.getSystemService(ConnectivityManager.class));
    }

    /** The firewall forgets its mistake once the tunnel of another app has taken the place of that one. */
    static void waitForOurs(Context c, Network its, String app) {
        ConnectivityManager m = c.getSystemService(ConnectivityManager.class);
        for (int i = 0; i < 20; i++) {
            SystemClock.sleep(500);
            Network now = Lookup.ofApps(m);
            if (now == null || now.equals(its)) continue;
            prefs(c).edit().putLong("cured", updated(c, app)).commit();
            return;
        }
    }
}
