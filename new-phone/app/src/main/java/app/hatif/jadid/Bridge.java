package app.hatif.jadid;

import android.app.Activity;
import android.app.admin.DevicePolicyManager;
import android.content.ComponentName;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.pm.ResolveInfo;

/** The few things this app itself may pass between the two phones, each one started by a tap of the user. */
final class Bridge {
    /** To the new phone: install this app; use this WireGuard server. */
    static final String INSTALL = "app.hatif.jadid.INSTALL", SERVER = "app.hatif.jadid.SERVER";
    /** To the main phone: let the user choose an app, an APK file or a WireGuard file there. */
    static final String PICK_APP = "app.hatif.jadid.PICK_APP", PICK_APK = "app.hatif.jadid.PICK_APK",
            PICK_SERVER = "app.hatif.jadid.PICK_SERVER";

    private Bridge() {}

    static void allow(DevicePolicyManager d, ComponentName admin) {
        d.clearCrossProfileIntentFilters(admin);
        for (String s : new String[]{INSTALL, SERVER}) allow(d, admin, s, DevicePolicyManager.FLAG_MANAGED_CAN_ACCESS_PARENT);
        for (String s : new String[]{PICK_APP, PICK_APK, PICK_SERVER}) {
            allow(d, admin, s, DevicePolicyManager.FLAG_PARENT_CAN_ACCESS_MANAGED);
        }
    }

    private static void allow(DevicePolicyManager d, ComponentName admin, String action, int direction) {
        IntentFilter f = new IntentFilter(action);
        f.addCategory(Intent.CATEGORY_DEFAULT);
        d.addCrossProfileIntentFilter(admin, f, direction);
    }

    /** Starts {@code i} in the other phone. False when it cannot be reached now. */
    static boolean send(Activity from, Intent i) {
        // This app is in both phones and would answer its own request. Android's forwarder is the other answer.
        for (ResolveInfo r : from.getPackageManager().queryIntentActivities(i, 0)) {
            if (r.activityInfo.packageName.equals(from.getPackageName())) continue;
            try {
                from.startActivity(i.setComponent(new ComponentName(r.activityInfo.packageName, r.activityInfo.name)));
                return true;
            } catch (RuntimeException e) {
                App.note("bridge " + i.getAction(), e);
            }
        }
        return false;
    }
}
