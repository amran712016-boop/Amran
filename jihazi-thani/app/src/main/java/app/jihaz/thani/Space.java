package app.jihaz.thani;

import android.app.admin.DevicePolicyManager;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.SharedPreferences;
import android.content.pm.CrossProfileApps;
import android.content.pm.PackageManager;
import android.os.Build;
import android.os.Process;
import android.os.UserHandle;
import android.os.UserManager;
import android.provider.Settings;
import java.util.List;

/** The isolated space itself: an Android managed profile that this app owns. */
final class Space {
    static final String CLONE = "app.jihaz.thani.CLONE";
    static final String PREFS = "s";

    private Space() {
    }

    static DevicePolicyManager dpm(Context c) {
        return (DevicePolicyManager) c.getSystemService(Context.DEVICE_POLICY_SERVICE);
    }

    static ComponentName admin(Context c) {
        return new ComponentName(c, AdminReceiver.class);
    }

    static SharedPreferences prefs(Context c) {
        return c.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
    }

    /** True in a space the phone keeps apart: the one we made, or one the phone already had. */
    static boolean inside(Context c) {
        return owner(c) || Process.myUid() / 100000 != 0;
    }

    /** True for the small edition, which does not create a space by itself. */
    static boolean lite(Context c) {
        try {
            c.getPackageManager().getReceiverInfo(admin(c), 0);
            return false;
        } catch (Throwable e) {
            return true;
        }
    }

    /** True when this app created the space it runs in, and so may manage it. */
    static boolean owner(Context c) {
        try {
            return dpm(c).isProfileOwnerApp(c.getPackageName());
        } catch (Throwable e) {
            return false;
        }
    }

    /** The other side: the second device seen from the phone. Null when there is none. */
    static UserHandle other(Context c) {
        try {
            CrossProfileApps x = (CrossProfileApps) c.getSystemService(Context.CROSS_PROFILE_APPS_SERVICE);
            List<UserHandle> l = x.getTargetUserProfiles();
            return l.isEmpty() ? null : l.get(0);
        } catch (Throwable e) {
            return null;
        }
    }

    /** Other spaces that already share this phone with us, by the number Android gives each one. */
    static String others(Context c) {
        StringBuilder b = new StringBuilder();
        try {
            List<UserHandle> l = ((UserManager) c.getSystemService(Context.USER_SERVICE)).getUserProfiles();
            UserHandle me = Process.myUserHandle();
            for (int i = 0; i < l.size(); i++) {
                if (l.get(i).equals(me)) continue;
                if (b.length() > 0) b.append(',');
                b.append(l.get(i).hashCode());
            }
        } catch (Throwable e) {
            Crash.note(c, "profiles", e);
        }
        return b.toString();
    }

    /** The likeliest reason Android refuses a new space, as far as an ordinary app can tell. */
    static String refusal(Context c) {
        try {
            PackageManager pm = c.getPackageManager();
            if (!pm.hasSystemFeature("android.software.managed_users") || !pm.hasSystemFeature("android.software.device_admin")) return "never";
            String[] ids = others(c).split(",");
            for (int i = 0; i < ids.length; i++) {
                if (ids[i].length() == 0) continue;
                int id = Integer.parseInt(ids[i]);
                if (id == 999 || id == 998 || id == 95 || id == 128) return "dual";
                if (id >= 150 && id < 160) return "folder";
                return "space";
            }
            if (((UserManager) c.getSystemService(Context.USER_SERVICE)).hasUserRestriction("no_add_managed_profile")) return "rule";
            if (Build.VERSION.SDK_INT >= 33 && !developer(c)) return "dev";
        } catch (Throwable e) {
            Crash.note(c, "refusal", e);
        }
        return "other";
    }

    static boolean developer(Context c) {
        return Settings.Global.getInt(c.getContentResolver(), "development_settings_enabled", 0) != 0;
    }

    /** Apps of the phone itself that should go out through the second address (simple mode only). */
    static String[] picks(Context c) {
        String s = prefs(c).getString("picks", "");
        return s.length() == 0 ? new String[0] : s.split(",");
    }

    /** First-time set-up, run inside the new profile. Safe to repeat. */
    static void finish(Context c) {
        DevicePolicyManager d = dpm(c);
        ComponentName a = admin(c);
        try {
            d.setProfileName(a, "\u062c\u0647\u0627\u0632\u064a \u0627\u0644\u062b\u0627\u0646\u064a");
        } catch (Throwable e) {
            Crash.note(c, "name profile", e);
        }
        try {
            d.setProfileEnabled(a);
        } catch (Throwable e) {
            Crash.note(c, "enable profile", e);
        }
        String[] open = {"no_install_apps", "no_install_unknown_sources", "no_uninstall_apps",
                "no_control_apps", "no_modify_accounts", "no_config_vpn", "no_config_location"};
        for (int i = 0; i < open.length; i++) {
            try {
                d.clearUserRestriction(a, open[i]);
            } catch (Throwable e) {
                Crash.note(c, "restriction " + open[i], e);
            }
        }
        try {
            IntentFilter f = new IntentFilter(CLONE);
            f.addCategory(Intent.CATEGORY_DEFAULT);
            d.addCrossProfileIntentFilter(a, f,
                    DevicePolicyManager.FLAG_PARENT_CAN_ACCESS_MANAGED | DevicePolicyManager.FLAG_MANAGED_CAN_ACCESS_PARENT);
        } catch (Throwable e) {
            Crash.note(c, "clone filter", e);
        }
        apps(c, d, a);
        prefs(c).edit().putBoolean("ready", true).apply();
    }

    /** Switches on the store, a browser, the file picker and the camera in the new profile. */
    private static void apps(Context c, DevicePolicyManager d, ComponentName a) {
        String[] names = {"com.android.vending", "com.google.android.gms", "com.google.android.gsf",
                "com.android.chrome", "com.google.android.documentsui", "com.android.documentsui",
                "com.android.providers.downloads", "com.android.providers.downloads.ui",
                "com.sec.android.app.sbrowser", "com.sec.android.app.samsungapps",
                "com.sec.android.app.myfiles", "com.huawei.appmarket", "com.xiaomi.mipicks"};
        for (int i = 0; i < names.length; i++) {
            try {
                d.enableSystemApp(a, names[i]);
            } catch (Throwable e) {
                continue;                                    // this phone does not have it
            }
        }
        Intent web = new Intent(Intent.ACTION_VIEW, android.net.Uri.parse("https://example.com"));
        web.addCategory(Intent.CATEGORY_BROWSABLE);
        Intent pick = new Intent("android.intent.action.OPEN_DOCUMENT");
        pick.setType("*/*");
        pick.addCategory("android.intent.category.OPENABLE");
        Intent photo = new Intent("android.media.action.IMAGE_CAPTURE");
        Intent[] kinds = {web, pick, photo};
        for (int i = 0; i < kinds.length; i++) {
            try {
                d.enableSystemApp(a, kinds[i]);
            } catch (Throwable e) {
                continue;
            }
        }
    }
}
