package app.hatif.jadid;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.util.Log;

/** After an update of this app. Starting the process is all it takes: see {@link App#onCreate}. */
public final class UpdatedReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context c, Intent i) {
        if (!Intent.ACTION_MY_PACKAGE_REPLACED.equals(i.getAction())) return;
        Log.i("NewPhone", "updated to " + BuildConfig.VERSION_NAME);
    }
}
