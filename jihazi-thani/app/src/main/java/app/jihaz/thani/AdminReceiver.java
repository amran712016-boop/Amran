package app.jihaz.thani;

import android.app.admin.DeviceAdminReceiver;
import android.content.Context;
import android.content.Intent;

/** Android calls this inside the new profile as soon as it has been created. */
public final class AdminReceiver extends DeviceAdminReceiver {
    @Override
    public void onProfileProvisioningComplete(Context c, Intent i) {
        Crash.install(c.getApplicationContext());
        Space.finish(c);
    }
}
