package app.hatif.jadid;

import android.app.admin.DeviceAdminReceiver;
import android.content.Context;
import android.content.Intent;
import java.util.concurrent.atomic.AtomicBoolean;

/** Android calls this in the new phone as soon as it exists. */
public final class AdminReceiver extends DeviceAdminReceiver {
    @Override
    public void onProfileProvisioningComplete(Context c, Intent i) {
        PendingResult busy = goAsync();
        AtomicBoolean finished = new AtomicBoolean();
        Runnable finish = () -> {
            if (finished.compareAndSet(false, true)) busy.finish();
        };
        App.io.execute(() -> {
            Phone.prepareOnce(c);
            finish.run();
        });
        // (Android gives a receiver ten seconds, and the first lock may take longer: see Address.enforce)
        App.ui.postDelayed(finish, 8_000);
    }
}
