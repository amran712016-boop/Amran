package app.hatif.jadid;

import android.annotation.TargetApi;
import android.app.admin.DeviceAdminService;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;

/**
 * In the new phone, on Android 14 and newer: Android itself keeps this running for as long as the new phone is on, and so
 * it can be told when the new phone goes off, with the device or alone. See {@link Address#lockStart}.
 */
@TargetApi(34)
public final class Guard extends DeviceAdminService {
    private final BroadcastReceiver off = new BroadcastReceiver() {
        @Override
        public void onReceive(Context c, Intent i) {
            Address.lockStart(c);
            App.ui.postDelayed(() -> App.io.execute(() -> Address.unlockStart(c)), 61_000);        // (should it stay on after all)
        }
    };

    @Override
    public void onCreate() {
        super.onCreate();
        registerReceiver(off, new IntentFilter(Intent.ACTION_SHUTDOWN), RECEIVER_NOT_EXPORTED);
        App.io.execute(() -> Address.unlockStart(this));
    }

    @Override
    public void onDestroy() {
        unregisterReceiver(off);
        super.onDestroy();
    }
}
