package app.hatif.jadid;

import android.content.Context;
import android.content.SharedPreferences;
import android.net.Network;
import android.provider.Settings;

/**
 * The modem's address, which the new phone is not to have. Once a VPN app carries the new phone's internet, Android lets
 * this app ask through that one only, and no longer through the modem. What it saw before then counts for a day, for as
 * long as the main phone stays on the same connection.
 */
final class Modem {
    private static final long DAY = 24 * 3600_000L;

    private Modem() {}

    /** Null when it is not known. Not for the main thread. */
    static Lookup.Answer ask(Context c, Network n, boolean may) {
        if (n == null) return null;
        SharedPreferences seen = c.getSharedPreferences("modem", Context.MODE_PRIVATE);
        String on = n + " since start " + Settings.Global.getInt(c.getContentResolver(), Settings.Global.BOOT_COUNT, 0);
        long now = System.currentTimeMillis();
        Lookup.Answer a = may ? Lookup.ask(n) : null;
        if (a != null) {
            seen.edit().putString("on", on).putString("ip", a.ip()).putLong("at", now).apply();
            return a;
        }
        return !may && on.equals(seen.getString("on", "")) && Math.abs(now - seen.getLong("at", 0)) < DAY
                ? new Lookup.Answer(seen.getString("ip", ""), "") : null;
    }
}
