package app.hatif.probe;

import android.app.job.JobInfo;
import android.app.job.JobParameters;
import android.app.job.JobScheduler;
import android.app.job.JobService;
import android.content.BroadcastReceiver;
import android.content.ComponentName;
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
import java.util.Set;
import java.util.concurrent.ConcurrentSkipListSet;

/**
 * An app that is awake from the first moment in which Android lets any app run after a restart, and tries at once and
 * without a pause to get out: over whatever Android gives it, and over each network by name. It logs every change, and at
 * the end from which of the phone's addresses its questions have left, and to which an answer came: as "dawn" in the new
 * phone, as "main" in the main phone, to compare, and as "itself" when it is the VPN app, which has to get out.
 */
public final class Dawn extends BroadcastReceiver {
    private static final Set<String> left = new ConcurrentSkipListSet<>(), answered = new ConcurrentSkipListSet<>();
    private static String where;
    private static boolean running;

    @Override
    public void onReceive(Context c, Intent i) {
        begin(c, i.getAction());
    }

    static synchronized void begin(Context c, String who) {
        where = Process.myUid() / 100_000 == 0 ? "main " : c.getPackageName().endsWith(".vpn") ? "itself " : "dawn ";
        Log.i("PROBE", where + SystemClock.elapsedRealtime() + " told by " + who);
        if (running) return;
        running = true;
        Context app = c.getApplicationContext();
        long end = SystemClock.elapsedRealtime() + 40_000;
        Thread around = new Thread(() -> watch(app, true, end));
        around.start();
        new Thread(() -> {
            watch(app, false, end);
            try {
                around.join();
            } catch (InterruptedException e) {
                return;
            }
            Log.i("PROBE", where + SystemClock.elapsedRealtime() + " over, left from " + left + ", answered to " + answered);
        }).start();
    }

    /**
     * Work that was going on when the device went down. Android lets it go on as soon as it is up again, long before it
     * tells the apps that it is.
     */
    public static final class Work extends JobService {
        static void begin(Context c) {
            c.getSystemService(JobScheduler.class).schedule(new JobInfo.Builder(1, new ComponentName(c, Work.class))
                    .setPersisted(true).setOverrideDeadline(0).build());
        }

        @Override
        public boolean onStartJob(JobParameters p) {
            Dawn.begin(this, "its work");
            return true;                                         // (and it never says that it is done)
        }

        @Override
        public boolean onStopJob(JobParameters p) {
            return true;
        }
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
            if (!s.toString().equals(last)) Log.i("PROBE", where + at + " " + s);
            last = s.toString();
            SystemClock.sleep(end - at > 30_000 ? 40 : 300);         // (the first seconds count, and nobody likes being asked that often)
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
            left.add(from);
            try {
                s.receive(new DatagramPacket(new byte[512], 512));
                answered.add(from);
                return "ANSWERED from " + from;
            } catch (SocketTimeoutException e) {
                return "sent from " + from + ", no answer";
            }
        } catch (IOException | RuntimeException e) {
            return "no, " + String.valueOf(e.getMessage()).replaceAll(".*failed: ", "").replaceAll("network \\d+", "network");
        }
    }
}
