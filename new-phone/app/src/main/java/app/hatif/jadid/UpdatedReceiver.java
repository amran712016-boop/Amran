package app.hatif.jadid;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.util.Log;

/** After an update of this app, which has ended its process. */
public final class UpdatedReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context c, Intent i) {
        if (!Intent.ACTION_MY_PACKAGE_REPLACED.equals(i.getAction())) return;
        Log.i("NewPhone", "updated to " + BuildConfig.VERSION_NAME);
        Deaf.told();
        if (!Phone.owner(c) || Address.source(c) == Address.Source.APP) return;
        // Android starts the tunnel again, unless it has not even noticed yet that it was gone.
        PendingResult busy = goAsync();
        App.ui.postDelayed(() -> App.io.execute(() -> {
            Address.heal(c);
            busy.finish();
        }), 8_000);
    }
}
