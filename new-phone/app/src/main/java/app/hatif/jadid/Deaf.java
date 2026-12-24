package app.hatif.jadid;

import android.content.Context;
import android.content.SharedPreferences;
import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
import android.net.ConnectivityManager;
import android.os.SystemClock;

/**
 * A fault of Android's, and what this app does about it. When a VPN app is updated while its tunnel is up, or comes up a
 * moment too soon, Android's firewall counts the app itself among those that must go through that tunnel. Nothing from
 * outside reaches the VPN app any more, and it stays so until the device restarts. Seen on Android 10 to 16, and known in
 * every VPN app. This app's own tunnel leaves this app out, so it cannot happen to it. A VPN app the user has chosen can
 * be cured: the firewall forgets its mistake once the tunnel of another app has taken the place of that one.
 */
final class Deaf {
    private static final int CONNECTING = 60_000, TRIES = 2;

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

    /** How often the app has been cured since that update. */
    private static int tried(Context c, long updated) {
        return updated == prefs(c).getLong("updated", 0) ? prefs(c).getInt("tried", 0) : 0;
    }

    /** Whether the app may be deaf, when it is connected and nothing comes back. */
    static boolean possible(Context c, String app) {
        long updated = updated(c, app), ago = System.currentTimeMillis() - updated;
        return updated > 0 && ago > CONNECTING && ago < SystemClock.elapsedRealtime() && tried(c, updated) < TRIES
                && Lookup.works(c.getSystemService(ConnectivityManager.class));
    }

    /** Waits until this app's own tunnel has taken the place of that one, and the firewall knows it. */
    static void waitForOurs(Context c, String app) {
        for (int i = 0; i < 50 && !Tunnel.standsIn; i++) SystemClock.sleep(200);
        if (!Tunnel.standsIn) return;
        long updated = updated(c, app);
        int tried = tried(c, updated);
        SystemClock.sleep(tried == 0 ? 2_000 : 8_000);              // (Android says nothing when it does)
        prefs(c).edit().putLong("updated", updated).putInt("tried", tried + 1).commit();
    }
}
