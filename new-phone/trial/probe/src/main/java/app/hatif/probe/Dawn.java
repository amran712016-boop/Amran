package app.hatif.probe;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.net.ConnectivityManager;
import android.net.Network;
import android.os.Process;
import android.os.SystemClock;
import android.util.Log;
import java.io.IOException;
import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.SocketTimeoutException;

/**
 * An app that is awake from the first moment in which Android lets any app run after a restart, and tries at once and
 * without a pause to get out: over whatever Android gives it, and over each network by name. It logs every change.
 */
public final class Dawn extends BroadcastReceiver {
    private static boolean running;

    @Override
    public void onReceive(Context c, Intent i) {
        if (Process.myUid() / 100_000 == 0) return;              // only what is in the new phone
        Log.i("PROBE", "dawn " + SystemClock.elapsedRealtime() + " told " + i.getAction());
        if (running) return;
        running = true;
        PendingResult busy = goAsync();
        Context app = c.getApplicationContext();
        long end = SystemClock.elapsedRealtime() + 40_000;
        new Thread(() -> {
            watch(app, false, end);
            Log.i("PROBE", "dawn " + SystemClock.elapsedRealtime() + " over");
        }).start();
        new Thread(() -> watch(app, true, end)).start();
        new Thread(() -> {
            SystemClock.sleep(8_000);
            busy.finish();
        }).start();
    }

    private static void watch(Context c, boolean around, long end) {
        ConnectivityManager m = c.getSystemService(ConnectivityManager.class);
        String last = "";
        while (SystemClock.elapsedRealtime() < end) {
            long at = SystemClock.elapsedRealtime();
            StringBuilder s = new StringBuilder();
            if (!around) {
                s.append("has ").append(Probe.transports(m, m.getActiveNetwork())).append(": ").append(question(null));
            } else {
                for (Network n : m.getAllNetworks()) {
                    String t = Probe.transports(m, n);
                    if (!t.contains("vpn")) s.append("around by ").append(t).append(": ").append(question(n)).append("; ");
                }
            }
            if (!s.toString().equals(last)) Log.i("PROBE", "dawn " + at + " " + s);
            last = s.toString();
            SystemClock.sleep(40);
        }
    }

    /** One question to a DNS server, and from which of the phone's addresses it was answered. */
    private static String question(Network n) {
        byte[] q = {7, 7, 1, 0, 0, 1, 0, 0, 0, 0, 0, 0, 7, 'e', 'x', 'a', 'm', 'p', 'l', 'e', 3, 'c', 'o', 'm', 0, 0, 1, 0, 1};
        try (DatagramSocket s = new DatagramSocket()) {
            if (n != null) n.bindSocket(s);
            s.setSoTimeout(400);
            s.connect(new InetSocketAddress(InetAddress.getByAddress(new byte[]{8, 8, 8, 8}), 53));
            String from = s.getLocalAddress().getHostAddress();
            s.send(new DatagramPacket(q, q.length));
            try {
                s.receive(new DatagramPacket(new byte[512], 512));
                return "ANSWERED from " + from;
            } catch (SocketTimeoutException e) {
                return "sent from " + from + ", no answer";
            }
        } catch (IOException | RuntimeException e) {
            return "no, " + String.valueOf(e.getMessage()).replaceAll(".*failed: ", "").replaceAll("network \\d+", "network");
        }
    }
}
