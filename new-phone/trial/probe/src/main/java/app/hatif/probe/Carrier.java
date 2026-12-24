package app.hatif.probe;

import android.content.Intent;
import android.net.VpnService;
import android.util.Log;

/** The least a VPN app can be: an interface with nothing behind it. */
public final class Carrier extends VpnService {
    @Override
    public int onStartCommand(Intent i, int flags, int id) {
        Log.i("PROBE", "carrier started, interface " + (new Builder().addAddress("10.9.9.2", 32).addRoute("0.0.0.0", 0).establish() != null));
        return START_STICKY;
    }
}
