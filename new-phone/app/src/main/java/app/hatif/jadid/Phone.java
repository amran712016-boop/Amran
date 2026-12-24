package app.hatif.jadid;

import android.app.admin.DevicePolicyManager;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.ApplicationInfo;
import android.content.pm.LauncherActivityInfo;
import android.content.pm.LauncherApps;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.Build;
import android.os.Process;
import android.os.UserHandle;
import android.os.UserManager;
import android.os.SystemClock;
import android.provider.MediaStore;
import android.util.Log;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * The new phone: a "managed profile" of Android that this app creates and owns. Android itself keeps its apps,
 * accounts, files and identifiers apart from the main phone's, and lets the app that owns it decide what may cross
 * between the two and how its apps reach the internet.
 */
final class Phone {
    private Phone() {}

    static DevicePolicyManager policy(Context c) {
        return c.getSystemService(DevicePolicyManager.class);
    }

    static ComponentName admin(Context c) {
        return new ComponentName(c, AdminReceiver.class);
    }

    private static volatile boolean owner;                       // (it stays so for as long as this process lives)

    /** True in the new phone that this app created. */
    static boolean owner(Context c) {
        try {
            return owner || (owner = policy(c).isProfileOwnerApp(c.getPackageName()));
        } catch (RuntimeException e) {
            return false;
        }
    }

    /**
     * True in any phone-within-the-phone: the one we created, or one that came with the device (Samsung's Secure
     * Folder, Xiaomi's Second Space, Android 15's Private Space) where the user has installed this app.
     */
    static boolean inside(Context c) {
        if (Process.myUid() / 100_000 != 0 || owner(c)) return true;
        return Build.VERSION.SDK_INT >= 33 && c.getSystemService(UserManager.class).isProfile();
    }

    // ---------------------------------------------------------------- from the main phone

    /** The way into the new phone, or null while there is none. */
    static LauncherActivityInfo door(Context c) {
        LauncherApps apps = c.getSystemService(LauncherApps.class);
        for (UserHandle u : c.getSystemService(UserManager.class).getUserProfiles()) {
            if (u.equals(Process.myUserHandle())) continue;
            try {
                if (Build.VERSION.SDK_INT >= 35 && apps.getLauncherUserInfo(u) != null
                        && !UserManager.USER_TYPE_PROFILE_MANAGED.equals(apps.getLauncherUserInfo(u).getUserType())) continue;
                List<LauncherActivityInfo> ours = apps.getActivityList(c.getPackageName(), u);
                if (!ours.isEmpty()) return ours.get(0);
            } catch (RuntimeException e) {
                App.note("look into another profile", e);
            }
        }
        return null;
    }

    enum Behind {
        /** Something can open there. (When it is paused by Android's own switch, Android itself then offers to go on.) */
        READY,
        /** Android is still starting it, or it has a PIN of its own, which Android asks for when something is to open there. */
        LOCKED,
        /** Android starts it a little later than the device, and after a failure of its own perhaps not at all. */
        STOPPED
    }

    static Behind behind(Context c, LauncherActivityInfo door) {
        UserManager m = c.getSystemService(UserManager.class);
        if (m.isUserUnlocked(door.getUser()) || m.isQuietModeEnabled(door.getUser())) return Behind.READY;
        return m.isUserRunning(door.getUser()) ? Behind.LOCKED : Behind.STOPPED;
    }

    static void open(Context c, LauncherActivityInfo door) {
        c.getSystemService(LauncherApps.class).startMainActivity(door.getComponentName(), door.getUser(), null, null);
    }

    static boolean canCreate(Context c) {
        return c.getPackageManager().hasSystemFeature(PackageManager.FEATURE_MANAGED_USERS)
                && policy(c).isProvisioningAllowed(DevicePolicyManager.ACTION_PROVISION_MANAGED_PROFILE);
    }

    /**
     * Android's own screens take over from here. From Android 13 on they first fetch a Google app for companies, which is
     * to do the work, and give up ("contact your IT admin") when that fails. Unless {@code alone}: Android does it itself.
     */
    static Intent create(Context c, boolean alone) {
        return new Intent(DevicePolicyManager.ACTION_PROVISION_MANAGED_PROFILE)
                .putExtra(DevicePolicyManager.EXTRA_PROVISIONING_DEVICE_ADMIN_COMPONENT_NAME, admin(c))
                .putExtra(DevicePolicyManager.EXTRA_PROVISIONING_ALLOW_OFFLINE, alone)
                .putExtra(DevicePolicyManager.EXTRA_PROVISIONING_SKIP_ENCRYPTION, true);
    }

    // ---------------------------------------------------------------- in the new phone

    private static SharedPreferences prefs(Context c) {
        return c.getSharedPreferences("phone", Context.MODE_PRIVATE);
    }

    /** Prepares the new phone the first time, and again after each update of this app. */
    static synchronized void prepareOnce(Context c) {
        int before = prefs(c).getInt("prepared", 0);
        if (before == BuildConfig.VERSION_CODE) return;
        prepare(c);
        prefs(c).edit().putInt("prepared", BuildConfig.VERSION_CODE).apply();
    }

    interface Step {
        void run() throws Exception;
    }

    /** Phones differ in what they allow, and one refusal should not cost the user the rest. */
    static void attempt(String what, Step step) {
        try {
            step.run();
        } catch (Exception | LinkageError e) {
            App.note(what, e);
        }
    }

    private static void prepare(Context c) {
        DevicePolicyManager d = policy(c);
        ComponentName a = admin(c);
        // First of all, so that no app of the new phone is ever seen with the modem's address.
        attempt("lock the internet", () -> Address.enforce(c));
        attempt("name", () -> {
            d.setProfileName(a, c.getString(R.string.app_name));
            d.setOrganizationName(a, c.getString(R.string.app_name));        // Android's "managed by"
            d.setShortSupportMessage(a, c.getString(R.string.blocked));      // instead of "ask your IT admin"
        });
        attempt("bridge", () -> Bridge.allow(d, a));
        for (String r : new String[]{UserManager.DISALLOW_INSTALL_APPS, UserManager.DISALLOW_INSTALL_UNKNOWN_SOURCES,
                UserManager.DISALLOW_UNINSTALL_APPS, UserManager.DISALLOW_APPS_CONTROL, UserManager.DISALLOW_MODIFY_ACCOUNTS}) {
            attempt("allow " + r, () -> d.clearUserRestriction(a, r));
        }
        if (BuildConfig.TRIAL) attempt("let adb in", () -> d.clearUserRestriction(a, UserManager.DISALLOW_DEBUGGING_FEATURES));
        attempt("contacts apart", () -> {
            d.setCrossProfileCallerIdDisabled(a, true);
            d.setCrossProfileContactsSearchDisabled(a, true);
            d.setBluetoothContactSharingDisabled(a, true);
        });
        attempt("isolate", () -> setSharing(c, prefs(c).getBoolean("sharing", false)));
        attempt("enable", () -> d.setProfileEnabled(a));                 // only now can it be seen and opened
    }

    /**
     * What a phone has when it comes out of its box: Android leaves most of it out of a new profile. Asked for again each
     * time the home screen opens, because Android forgets who has an app if it is just then updating it, and a new phone
     * without its store would be of little use. Changes nothing for an app that is there. One the user has removed is only
     * hidden, and stays so. This may take minutes, while Android is updating other apps: nothing on the screen may wait for it.
     */
    static void systemApps(Context c) {
        if (!fetching.compareAndSet(false, true)) return;
        try {
            fetch(c);
        } finally {
            fetching.set(false);
        }
    }

    private static final AtomicBoolean fetching = new AtomicBoolean();
    private static boolean fetched;                              // once, by this process

    private static void fetch(Context c) {
        DevicePolicyManager d = policy(c);
        ComponentName a = admin(c);
        if (fetched && !installerFree(c)) return;
        for (String p : new String[]{"com.android.vending", "com.google.android.gms", "com.google.android.gsf",
                "com.android.providers.downloads.ui", "com.huawei.appmarket", "com.sec.android.app.samsungapps"}) {
            if (!fetched && !installerFree(c)) return;
            try {
                d.enableSystemApp(a, p);
            } catch (RuntimeException e) {
                continue;                                              // not on this device
            }
        }
        for (Intent i : new Intent[]{
                new Intent(Intent.ACTION_VIEW, Uri.parse("https://example.com")).addCategory(Intent.CATEGORY_BROWSABLE),
                new Intent(Intent.ACTION_OPEN_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE).setType("*/*"),
                new Intent(MediaStore.ACTION_IMAGE_CAPTURE),
                Intent.makeMainSelectorActivity(Intent.ACTION_MAIN, Intent.CATEGORY_APP_GALLERY),
                Intent.makeMainSelectorActivity(Intent.ACTION_MAIN, Intent.CATEGORY_APP_CONTACTS),
        }) {
            if (!fetched && !installerFree(c)) return;
            try {
                d.enableSystemApp(a, i.getSelector() == null ? i : i.getSelector().setAction(Intent.ACTION_MAIN));
            } catch (RuntimeException e) {
                continue;                                              // this device has none
            }
        }
        fetched = true;
    }

    /**
     * Waits until Android's installer has nothing else to do, and is false when that takes more than ten minutes. Before
     * Android 12, whoever enables an app holds everybody up who asks about the owner of a phone, for as long as the installer
     * is busy with others. The whole device stands still then, and after a minute it starts again. So it has to be free first:
     * it is asked to empty an app that has neither code nor data, which is on every device for Android's own tests. That
     * answer comes in its turn, and holds up nobody.
     */
    static boolean installerFree(Context c) {
        if (Build.VERSION.SDK_INT >= 31) return true;
        try {
            for (int i = 0; i < 5; i++) {
                long since = SystemClock.elapsedRealtime();
                CountDownLatch answer = new CountDownLatch(1);
                policy(c).clearApplicationUserData(admin(c), "com.android.cts.ctsshim", Runnable::run, (app, done) -> answer.countDown());
                if (!answer.await(10, TimeUnit.MINUTES)) return false;
                long took = SystemClock.elapsedRealtime() - since;
                if (took < 3_000) break;
                Log.i("NewPhone", "the installer was busy for " + took + " ms");
                SystemClock.sleep(2_000);
            }
        } catch (InterruptedException | RuntimeException e) {
            App.note("ask the installer", e);
        }
        return true;
    }

    /** Copying, pasting and sharing between the two phones. Off unless the user turns it on. */
    static boolean sharing(Context c) {
        return prefs(c).getBoolean("sharing", false);
    }

    static void setSharing(Context c, boolean on) {
        DevicePolicyManager d = policy(c);
        for (String r : new String[]{UserManager.DISALLOW_CROSS_PROFILE_COPY_PASTE, UserManager.DISALLOW_SHARE_INTO_MANAGED_PROFILE}) {
            if (on) d.clearUserRestriction(admin(c), r);
            else d.addUserRestriction(admin(c), r);
        }
        prefs(c).edit().putBoolean("sharing", on).apply();
    }

    static boolean locationOff(Context c) {
        return c.getSystemService(UserManager.class).hasUserRestriction(UserManager.DISALLOW_SHARE_LOCATION);
    }

    static void setLocationOff(Context c, boolean off) {
        if (off) policy(c).addUserRestriction(admin(c), UserManager.DISALLOW_SHARE_LOCATION);
        else policy(c).clearUserRestriction(admin(c), UserManager.DISALLOW_SHARE_LOCATION);
    }

    static boolean off(Context c) {
        return prefs(c).getBoolean("off", false);
    }

    /**
     * Off, like a phone that has been switched off: its apps cannot run on the screen or notify, and nothing connects,
     * until it is on again. What it holds stays as it is. Not for the main thread.
     */
    static void power(Context c, boolean on) throws Exception {
        prefs(c).edit().putBoolean("off", !on).commit();
        settle(c);
        if (Build.VERSION.SDK_INT >= 33) attempt("write down who sleeps", () -> {
            // Android would do so some seconds later, and a device that restarts before that wakes up with it undone. Any
            // change to a component of an app can ask for it now. This one changes nothing: it is always enabled.
            c.getPackageManager().setComponentEnabledSetting(new ComponentName(c, UpdatedReceiver.class),
                    on ? PackageManager.COMPONENT_ENABLED_STATE_DEFAULT : PackageManager.COMPONENT_ENABLED_STATE_ENABLED,
                    PackageManager.DONT_KILL_APP | PackageManager.SYNCHRONOUS);
        });
        Address.enforce(c);
        if (Address.source(c) != Address.Source.APP) Tunnel.start(c);
    }

    /**
     * Makes the apps agree with the switch. They may not: Android writes down a few seconds late which apps sleep, so a
     * battery that dies in that moment brings them back as they were before; and an app may be installed while off.
     */
    static synchronized void settle(Context c) {
        boolean off = off(c);
        Set<String> wrong = new HashSet<>();
        for (LauncherActivityInfo i : c.getSystemService(LauncherApps.class).getActivityList(null, Process.myUserHandle())) {
            ApplicationInfo a = i.getApplicationInfo();
            if ((a.flags & ApplicationInfo.FLAG_SUSPENDED) != 0 != off) wrong.add(a.packageName);
        }
        wrong.remove(c.getPackageName());
        if (!wrong.isEmpty()) attempt("settle", () -> policy(c).setPackagesSuspended(admin(c), wrong.toArray(new String[0]), off));
    }

    /** Deletes the new phone with everything in it. The main phone is not touched. */
    static void delete(Context c) {
        policy(c).wipeData(0);
    }

    // ---------------------------------------------------------------- for the one who asks why it does not work

    static String details(Context c) {
        List<String> profiles = new ArrayList<>();
        for (UserHandle u : c.getSystemService(UserManager.class).getUserProfiles()) profiles.add(String.valueOf(u.hashCode()));
        PackageManager pm = c.getPackageManager();
        return "هاتف جديد " + BuildConfig.VERSION_NAME + "\n"
                + Build.MANUFACTURER + " " + Build.MODEL + ", Android " + Build.VERSION.RELEASE + " (" + Build.VERSION.SDK_INT + ")\n"
                + "owner " + owner(c) + ", inside " + inside(c) + ", off " + off(c) + ", profiles " + profiles + "\n"
                + "managed_users " + pm.hasSystemFeature(PackageManager.FEATURE_MANAGED_USERS)
                + ", device_admin " + pm.hasSystemFeature(PackageManager.FEATURE_DEVICE_ADMIN)
                + ", can create " + canCreate(c) + "\n"
                + "address " + Address.source(c) + ", " + Tunnel.describe() + "\n"
                + App.notes(c);
    }
}
