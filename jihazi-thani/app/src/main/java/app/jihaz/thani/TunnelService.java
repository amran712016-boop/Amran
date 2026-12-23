package app.jihaz.thani;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.net.ConnectivityManager;
import android.net.LinkAddress;
import android.net.LinkProperties;
import android.net.MacAddress;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.NetworkRequest;
import android.net.VpnService;
import android.net.wifi.WifiNetworkSpecifier;
import android.os.Build;
import android.os.Handler;
import android.os.Looper;
import android.os.ParcelFileDescriptor;
import android.system.ErrnoException;
import android.system.Os;
import android.system.OsConstants;
import android.system.StructPollfd;
import java.io.FileDescriptor;
import java.io.IOException;
import java.net.InetAddress;
import java.nio.channels.DatagramChannel;
import java.nio.channels.SocketChannel;
import java.util.List;

/**
 * Gives the second device its own connection.
 *
 * It asks Android for a separate network (a second Wi-Fi link, or the SIM), captures the
 * traffic of every app in the second device, and lets the relay carry it over that network only.
 */
public final class TunnelService extends VpnService {
    static final int OFF = 0, WAIT = 1, ON = 2, LOST = 3, FAIL = 4;
    static final String STOP = "stop", APPS = "apps";
    private static final int NOTE = 7;

    static volatile int state = OFF;
    static volatile String why = "";
    static volatile String ip = "";
    static volatile String mode = "";
    static volatile Relay relay;
    static volatile Network net;

    private ConnectivityManager cm;
    private Handler ui;
    private Link link;
    private int round;
    private int again;
    private int server = 0x08080808;
    private boolean closing;

    @Override
    public void onCreate() {
        super.onCreate();
        Crash.install(getApplicationContext());
        cm = (ConnectivityManager) getSystemService(Context.CONNECTIVITY_SERVICE);
        ui = new Handler(Looper.getMainLooper());
        NotificationManager n = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
        n.createNotificationChannel(new NotificationChannel("link", "اتصال الجهاز الثاني", NotificationManager.IMPORTANCE_LOW));
    }

    @Override
    public int onStartCommand(Intent i, int flags, int id) {
        try {
            startForeground(NOTE, note("جارٍ فتح اتصال مستقل"));
        } catch (Throwable e) {                     // Android may refuse this while the app is in the background
            Crash.note(this, "foreground", e);
            quit(OFF, "");
            return START_NOT_STICKY;
        }
        if (i != null && STOP.equals(i.getAction())) {
            quit(OFF, "");
            return START_NOT_STICKY;
        }
        if (i != null && APPS.equals(i.getAction())) {
            if (state == ON && net != null) retune();
            else if (relay == null && state != WAIT) quit(state, why);
            return START_STICKY;
        }
        again = 0;
        ask();
        return START_STICKY;
    }

    @Override
    public void onRevoke() {
        quit(FAIL, "revoked");
    }

    @Override
    public void onDestroy() {
        release();
        end();
        if (state != FAIL) set(OFF, "");
        super.onDestroy();
    }

    // ------------------------------------------------------------ asking for a network

    private void ask() {
        release();
        SharedPreferences p = Space.prefs(this);
        mode = p.getString("mode", "");
        try {
            NetworkRequest.Builder r = new NetworkRequest.Builder();
            if ("cell".equals(mode)) {
                r.addTransportType(NetworkCapabilities.TRANSPORT_CELLULAR);
                r.addCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET);
            } else if ("wifi".equals(mode) && Build.VERSION.SDK_INT >= 29) {
                r.addTransportType(NetworkCapabilities.TRANSPORT_WIFI);
                r.removeCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET);
                r.setNetworkSpecifier(wifi(p));
            } else {
                quit(FAIL, "choose");
                return;
            }
            if (relay == null) set(WAIT, "");
            link = new Link(this, ++round);
            cm.requestNetwork(r.build(), link, ui);
        } catch (Throwable e) {
            Crash.note(this, "request " + mode, e);
            quit(FAIL, "request");
        }
    }

    private static WifiNetworkSpecifier wifi(SharedPreferences p) {
        WifiNetworkSpecifier.Builder w = new WifiNetworkSpecifier.Builder();
        w.setSsid(p.getString("ssid", ""));
        String at = p.getString("bssid", "");
        if (at.length() > 0) w.setBssid(MacAddress.fromString(at));
        String pass = p.getString("pass", "");
        if (pass.length() > 0) {
            if ("wpa3".equals(p.getString("sec", ""))) w.setWpa3Passphrase(pass);
            else w.setWpa2Passphrase(pass);
        }
        return w.build();
    }

    private void release() {
        round++;
        if (ui != null) ui.removeCallbacksAndMessages(null);
        if (link == null) return;
        try {
            cm.unregisterNetworkCallback(link);
        } catch (Throwable e) {
            Crash.note(this, "release", e);
        }
        link = null;
    }

    private static final class Link extends ConnectivityManager.NetworkCallback {
        private final TunnelService s;
        private final int mine;

        Link(TunnelService s, int mine) {
            this.s = s;
            this.mine = mine;
        }

        @Override
        public void onLinkPropertiesChanged(Network n, LinkProperties p) {
            if (mine == s.round) s.up(n, p);
        }

        @Override
        public void onLost(Network n) {
            if (mine == s.round) s.lost(n);
        }

        @Override
        public void onUnavailable() {
            if (mine == s.round) s.none();
        }
    }

    // ------------------------------------------------------------ the network came, went, or never came

    private void up(Network n, LinkProperties p) {
        String a = v4(p);
        if (a == null && "cell".equals(mode)) a = v6(p);   // some carriers give only the newer kind of address
        if (a == null) return;
        boolean same = n.equals(net) && a.equals(ip) && state == ON;
        net = n;
        ip = a;
        again = 0;
        try {
            cm.bindProcessToNetwork(n);
            Relay r = relay;
            if (r == null && needed(this)) {
                r = tunnel(n);
                if (r == null) {
                    quit(FAIL, "vpn");
                    return;
                }
                relay = r;
            } else if (r != null && !same) {
                r.reset();
                setUnderlyingNetworks(new Network[]{n});
            }
            server = dns(p);
            if (r != null) {
                r.dns = server;
                r.online = true;
            }
            set(ON, "");
        } catch (Throwable e) {
            Crash.note(this, "tunnel", e);
            quit(FAIL, "vpn");
        }
    }

    /** The tunnel is for other apps. Pages opened in this app follow the network by themselves. */
    static boolean needed(Context c) {
        return Space.inside(c) || Space.picks(c).length > 0;
    }

    /** The list of chosen apps changed: rebuild the tunnel on the same network. */
    private void retune() {
        Relay old = relay;
        relay = null;
        if (old != null) {
            old.online = false;
            old.stop();
        }
        try {
            if (needed(this)) {
                Relay r = tunnel(net);
                if (r == null) {
                    quit(FAIL, "vpn");
                    return;
                }
                r.dns = server;
                relay = r;
                r.online = true;
            }
            set(ON, "");
        } catch (Throwable e) {
            Crash.note(this, "retune", e);
            quit(FAIL, "vpn");
        }
    }

    private Relay tunnel(Network n) throws Exception {
        Builder b = new Builder();
        b.setSession("جهازي الثاني");
        b.setMtu(Relay.MTU);
        b.addAddress("10.77.0.2", 30);
        b.addRoute("0.0.0.0", 0);
        b.addDnsServer("10.77.0.1");
        if (Space.inside(this)) b.addDisallowedApplication(getPackageName());
        else only(b);
        b.setUnderlyingNetworks(new Network[]{n});
        b.setConfigureIntent(open());
        if (Build.VERSION.SDK_INT >= 29) b.setMetered(false);
        ParcelFileDescriptor d = b.establish();
        if (d == null) return null;
        Port port = new Port(d, this);
        Relay r = new Relay(port, new Tie(cm));
        port.relay = r;
        r.start();
        return r;
    }

    private void only(Builder b) {
        String[] l = Space.picks(this);
        for (int i = 0; i < l.length; i++) {
            try {
                b.addAllowedApplication(l[i]);
            } catch (Throwable e) {
                Crash.note(this, "app gone: " + l[i], null);
            }
        }
    }

    private void lost(Network n) {
        if (!n.equals(net)) return;
        Relay r = relay;
        if (r != null) {
            r.online = false;                 // nothing may slip out through the phone's own link
            r.reset();
        }
        ip = "";
        set(LOST, "");
        if (again < 2) {
            again++;
            ui.postDelayed(new Again(this), 3000L * again);
        }
    }

    private void none() {
        if (relay == null) quit(FAIL, "none");
        else {
            release();
            set(LOST, "none");
        }
    }

    private static final class Again implements Runnable {
        private final TunnelService s;

        Again(TunnelService s) {
            this.s = s;
        }

        public void run() {
            if (state == LOST) s.ask();
        }
    }

    // ------------------------------------------------------------ ending

    private void end() {
        Relay r = relay;
        relay = null;
        if (r != null) {
            r.online = false;
            r.stop();
        }
        BoxActivity.cut();                       // no page may stay open once the separate link is gone
        net = null;
        ip = "";
        cm.bindProcessToNetwork(null);
    }

    private void quit(int s, String reason) {
        release();
        end();
        set(s, reason);
        stopForeground(true);
        stopSelf();
    }

    private void set(int s, String reason) {
        state = s;
        why = reason;
        if (s == ON) tell("متصل بعنوانه الخاص " + ip);
        else if (s == LOST) tell("انقطع اتصاله، والإنترنت متوقف داخله حتى يعود");
        MainActivity.poke();
        BoxActivity.news();
    }

    private void tell(String s) {
        ((NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE)).notify(NOTE, note(s));
    }

    private PendingIntent open() {
        Intent i = new Intent(this, MainActivity.class);
        i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        return PendingIntent.getActivity(this, 1, i, PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
    }

    private Notification note(String s) {
        Notification.Builder b = new Notification.Builder(this, "link");
        b.setContentTitle("الجهاز الثاني");
        b.setContentText(s);
        int icon = getResources().getIdentifier("stat", "drawable", getPackageName());
        b.setSmallIcon(icon != 0 ? icon : 0x01080093);          // Android's own default icon as a fallback
        b.setOngoing(true);
        b.setContentIntent(open());
        return b.build();
    }

    // ------------------------------------------------------------ addresses

    static String v4(LinkProperties p) {
        if (p == null) return null;
        List<LinkAddress> l = p.getLinkAddresses();
        for (int i = 0; i < l.size(); i++) {
            InetAddress a = l.get(i).getAddress();
            if (a.getAddress().length == 4) return a.getHostAddress();
        }
        return null;
    }

    private static String v6(LinkProperties p) {
        List<LinkAddress> l = p.getLinkAddresses();
        for (int i = 0; i < l.size(); i++) {
            InetAddress a = l.get(i).getAddress();
            if (!a.isLinkLocalAddress() && !a.isLoopbackAddress()) return a.getHostAddress();
        }
        return null;
    }

    private static int dns(LinkProperties p) {
        List<InetAddress> l = p.getDnsServers();
        for (int i = 0; i < l.size(); i++) {
            byte[] a = l.get(i).getAddress();
            if (a.length == 4) return Relay.i32(a, 0);
        }
        return 0x08080808;
    }

    // ------------------------------------------------------------ what the relay needs from Android

    private static final class Port implements Relay.Tun, Runnable {
        private final ParcelFileDescriptor d;
        private final TunnelService s;
        private volatile Relay relay;
        private final FileDescriptor fd;
        private final StructPollfd[] wait = {new StructPollfd()};

        Port(ParcelFileDescriptor d, TunnelService s) {
            this.d = d;
            this.s = s;
            this.fd = d.getFileDescriptor();
            wait[0].fd = fd;
            wait[0].events = (short) OsConstants.POLLIN;
        }

        public int read(byte[] b) throws IOException {
            try {
                if (Os.poll(wait, 800) <= 0) return 0;
                if ((wait[0].revents & OsConstants.POLLIN) == 0) return -1;
                return Os.read(fd, b, 0, b.length);
            } catch (ErrnoException e) {
                if (e.errno == OsConstants.EAGAIN || e.errno == OsConstants.EINTR) return 0;
                throw new IOException("read " + e.errno);
            }
        }

        public void write(byte[] b, int n) throws IOException {
            try {
                Os.write(fd, b, 0, n);
            } catch (ErrnoException e) {
                if (e.errno == OsConstants.EAGAIN || e.errno == OsConstants.ENOBUFS) return;
                throw new IOException("write " + e.errno);
            }
        }

        public void close() {
            s.ui.post(this);
            try {
                d.close();
            } catch (IOException e) {
                return;
            }
        }

        /** The tunnel ended by itself: say so instead of letting apps fall back to the phone's address unnoticed. */
        public void run() {
            if (relay != null && relay == TunnelService.relay) {
                Crash.note(s, "tunnel ended: " + relay.fault, null);
                s.quit(FAIL, "vpn");
            }
        }
    }

    private static final class Tie implements Relay.Binder {
        private final ConnectivityManager cm;

        Tie(ConnectivityManager cm) {
            this.cm = cm;
        }

        public void tcp(SocketChannel c) throws IOException {
            Network n = net;
            if (n == null) throw new IOException("offline");
            try {
                n.bindSocket(c.socket());
            } catch (Throwable e) {
                check(n);
            }
        }

        public void udp(DatagramChannel c) throws IOException {
            Network n = net;
            if (n == null) throw new IOException("offline");
            try {
                n.bindSocket(c.socket());
            } catch (Throwable e) {
                check(n);
            }
        }

        /** Never let a socket leave through the phone's own link by mistake. */
        private void check(Network n) throws IOException {
            if (!n.equals(cm.getBoundNetworkForProcess())) throw new IOException("not bound");
        }
    }
}
