package app.hatif.jadid;

import android.app.admin.DeviceAdminReceiver;
import android.content.Context;
import android.content.Intent;

/** Android calls this in the new phone as soon as it exists. */
public final class AdminReceiver extends DeviceAdminReceiver {
    @Override
    public void onProfileProvisioningComplete(Context c, Intent i) {
        PendingResult done = goAsync();
        App.io.execute(() -> {
            Phone.prepareOnce(c);
            done.finish();
        });
    }
}
