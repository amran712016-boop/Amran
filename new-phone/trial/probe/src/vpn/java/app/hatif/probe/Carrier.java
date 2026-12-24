package app.hatif.probe;

import android.content.Intent;
import android.net.VpnService;
import android.os.ParcelFileDescriptor;
import android.util.Log;
import java.io.IOException;
import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.InetAddress;

/** The least a VPN app can be: an interface with nothing behind it. It says whether anything from outside reaches itself. */
public final class Carrier extends VpnService {
    // A question for the address of example.com
    private static final byte[] ASK = {7, 7, 1, 0, 0, 1, 0, 0, 0, 0, 0, 0, 7, 'e', 'x', 'a', 'm', 'p', 'l', 'e', 3, 'c', 'o', 'm', 0, 0, 1, 0, 1};
    private volatile ParcelFileDescriptor tunnel;

    @Override
    public int onStartCommand(Intent i, int flags, int id) {
        ParcelFileDescriptor before = tunnel;
        tunnel = new Builder().addAddress("10.9.9.2", 32).addRoute("0.0.0.0", 0).establish();
        Log.i("PROBE", "carrier started, interface " + (tunnel != null));
        try {
            if (before != null) before.close();
        } catch (IOException e) {
            Log.w("PROBE", e);
        }
        ParcelFileDescriptor now = tunnel;
        if (now != null) new Thread(() -> {
            for (int k = 0; k < 9 && tunnel == now && !listen(); k++) continue;       // (it tries again, as every VPN app does)
        }).start();
        return START_STICKY;
    }

    @Override
    public void onRevoke() {
        Log.i("PROBE", "carrier revoked");
        try {
            if (tunnel != null) tunnel.close();
        } catch (IOException e) {
            Log.w("PROBE", e);
        }
        tunnel = null;
        stopSelf();
    }

    private boolean listen() {
        int answers = 0;
        for (int k = 0; k < 6; k++) {
            try (DatagramSocket s = new DatagramSocket()) {
                protect(s);
                s.setSoTimeout(1500);
                s.send(new DatagramPacket(ASK, ASK.length, InetAddress.getByAddress(new byte[]{8, 8, 8, 8}), 53));
                s.receive(new DatagramPacket(new byte[512], 512));
                answers++;
                Thread.sleep(1000);
            } catch (IOException | InterruptedException e) {
                answers = 0;
            }
        }
        // (the first ones may still come through before Android tells its firewall)
        Log.i("PROBE", answers > 1 ? "carrier hears" : "carrier is deaf");
        return answers > 1;
    }
}
