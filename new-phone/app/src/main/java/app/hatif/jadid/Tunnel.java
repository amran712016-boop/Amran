package app.hatif.jadid;

import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.net.ConnectivityManager;
import android.net.LinkProperties;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.NetworkRequest;
import android.net.VpnService;
import android.os.Build;
import android.os.Handler;
import android.os.HandlerThread;
import android.os.ParcelFileDescriptor;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.Set;
import java.util.concurrent.CopyOnWriteArraySet;
import javax.net.ssl.HttpsURLConnection;
import javax.net.ssl.SSLParameters;
import javax.net.ssl.SSLSocket;

/**
 * Carries all traffic of the new phone's apps to the source of its own address: the SIM, or a WireGuard server.
 * Android starts it by itself whenever the device starts, and blocks the new phone's internet while it is not
 * connected (see {@link Address#enforce}).
 */
public final class Tunnel extends VpnService {
    enum State { OFF, WAITING, ON }

    private static final int NO_ANSWER = 12_000, LOOK_SOON = 700, LOOK_WATCHED = 3_000, LOOK_LATER = 60_000;
    /** More than WireGuard sends by itself in the time of {@link #NO_ANSWER}: an app is asking. */
    private static final int A_QUESTION = 400;
    /** WireGuard shakes hands again every two minutes while a connection is alive. */
    private static final int DEAD_AFTER = 200;

    private static final String AGAIN = "again";
    private static final Object LATER = new Object();   // marks what waits its time, to be able to drop it

    static volatile State state = State.OFF;
    /** What the user can do about it, or empty. */
    static volatile String note = "";
    /** How many times it has connected. Each time may give another address. */
    static volatile int times;
    /** Whether it stands in the place of the VPN app the user has chosen, and leads nowhere: see {@link Deaf}. */
    static volatile boolean standsIn;
    /** Whether Android itself has started it. Before that it has locked the internet. */
    static volatile boolean called;
    private static volatile int core;
    private static final Set<Runnable> watchers = new CopyOnWriteArraySet<>();

    private static volatile Tunnel running;
    private final Runnable looking = this::look;
    private volatile int started;                       // Android's number for the last time it was started
    private HandlerThread thread;
    private Handler work;                               // everything below happens on this one thread
    private ConnectivityManager networks;
    private ConnectivityManager.NetworkCallback watching;
    private Network through;
    private int held = -1;                              // the interface, while there is nothing behind it yet
    private long since, heardAt;
    private long heard, sentThen;
    private int silent;

    // ---------------------------------------------------------------- for the rest of the app

    /** Connects, or connects again after a change of source. Call it from a screen: Android ignores others. */
    static void start(Context c) {
        start(c, AGAIN);
    }

    private static void start(Context c, String how) {
        try {
            c.startService(new Intent(c, Tunnel.class).setAction(how));
        } catch (IllegalStateException e) {
            App.note("start the tunnel", e);            // Android starts it itself in the new phone
        }
    }

    /** The same, unless it is connected already or on its way. For whoever opens a screen to see why nothing works. */
    static void ensure(Context c) {
        Address.Source s = Address.source(c);
        if (state == State.OFF && !Phone.off(c) && (s == Address.Source.SIM || s == Address.Source.SERVER)) start(c, null);
    }

    static void watch(Runnable r) {
        watchers.add(r);
        Tunnel t = running;
        if (t != null) t.work.post(() -> {                // someone is looking now, and should not wait for the next time
            if (core != 0 && t.held < 0 && t.since > 0) t.look();
        });
    }

    static void unwatch(Runnable r) {
        watchers.remove(r);
    }

    /**
     * What a web address answers through the tunnel, as the apps would get it. Android keeps this app itself out of it (see
     * {@link #builder}), so it goes in by a door of the core's own. Not for the main thread.
     */
    static String fetch(URL url) throws IOException {
        byte[] here = {127, 0, 0, 1};
        try (Socket s = new Socket()) {
            s.bind(new InetSocketAddress(InetAddress.getByAddress(here), 0));
            int port = Core.door(core, s.getLocalPort(), url.getHost() + ":443");
            if (port == 0) throw new IOException("no way to " + url.getHost());
            s.setSoTimeout(7_000);
            s.connect(new InetSocketAddress(InetAddress.getByAddress(here), port), 3_000);
            try (SSLSocket t = (SSLSocket) HttpsURLConnection.getDefaultSSLSocketFactory().createSocket(s, url.getHost(), 443, true)) {
                SSLParameters p = t.getSSLParameters();
                p.setEndpointIdentificationAlgorithm("HTTPS");          // it has to be that very site
                t.setSSLParameters(p);
                t.getOutputStream().write(("GET " + url.getFile() + " HTTP/1.1\r\nHost: " + url.getHost()
                        + "\r\nUser-Agent: Mozilla/5.0\r\nConnection: close\r\n\r\n").getBytes(StandardCharsets.US_ASCII));
                ByteArrayOutputStream out = new ByteArrayOutputStream();
                InputStream in = t.getInputStream();
                byte[] b = new byte[1024];
                for (int n; (n = in.read(b)) > 0 && out.size() < 16_384; ) out.write(b, 0, n);
                String[] parts = out.toString(StandardCharsets.UTF_8.name()).split("\r\n\r\n", 2);
                if (parts.length < 2 || !parts[0].matches("(?s)HTTP/1\\.[01] 200\\b.*")) throw new IOException(parts[0].split("\r\n", 2)[0]);
                return parts[1];
            }
        }
    }

    static String describe() {
        return state + " " + note + (core == 0 ? "" : " [" + Core.stats(core) + "]");
    }

    private static void set(State s, String why) {
        if (state == s && note.equals(why)) return;
        if (s == State.ON && state != s) times++;
        state = s;
        note = why;
        for (Runnable r : watchers) App.ui.post(r);
    }

    // ---------------------------------------------------------------- the service

    @Override
    public void onCreate() {
        super.onCreate();
        networks = getSystemService(ConnectivityManager.class);
        thread = new HandlerThread("tunnel");
        thread.start();
        work = new Handler(thread.getLooper());
        running = this;
    }

    @Override
    public int onStartCommand(Intent i, int flags, int id) {
        boolean again = i != null && AGAIN.equals(i.getAction());
        if (i != null && SERVICE_INTERFACE.equals(i.getAction())) called = true;
        started = id;
        work.post(() -> {
            // (Android starts it too, and a screen may open at that very moment: once is enough)
            if (again || core == 0 && held < 0) connect();
        });
        return START_STICKY;
    }

    @Override
    public void onRevoke() {
        int id = started;
        work.post(() -> {
            end();
            set(State.OFF, "");
            stopSelf(id);                               // (unless it has been started again since)
        });
    }

    @Override
    public void onDestroy() {
        running = null;
        work.post(() -> {
            end();
            set(State.OFF, "");
        });
        thread.quitSafely();
        super.onDestroy();
    }

    private void connect() {
        forget();
        int id = started, oldCore = core, oldHeld = held;
        core = 0;
        held = -1;
        standsIn = false;
        switch (Phone.off(this) ? Address.Source.NONE : Address.source(this)) {
            case SIM -> sim();
            case SERVER -> server();
            case APP -> {                               // for a moment, in that app's place
                held = establish(plain());
                set(State.OFF, "");
                standsIn = held >= 0;
                if (!standsIn) stopSelf(id);
            }
            case NONE -> {
                set(State.OFF, "");
                stopSelf(id);
            }
        }
        // Not before the new interface is there. The other way round Android may take the new one for the old one, which has
        // the same name, and leave the apps with a connection that leads nowhere.
        close(oldCore, oldHeld);
    }

    private void end() {
        forget();
        int oldCore = core, oldHeld = held;
        core = 0;
        held = -1;
        standsIn = false;
        close(oldCore, oldHeld);
    }

    private void forget() {
        work.removeCallbacksAndMessages(LATER);
        if (watching != null) networks.unregisterNetworkCallback(watching);
        watching = null;
        through = null;
        since = 0;                                      // (only a WireGuard server is asked whether it still answers)
    }

    private static void close(int core, int held) {
        if (core != 0) Core.stop(core);
        if (held >= 0) try {
            ParcelFileDescriptor.adoptFd(held).close();
        } catch (IOException e) {
            App.note("close the tunnel", e);
        }
    }

    private Builder builder(int mtu) {
        Builder b = new Builder().setSession(getString(R.string.app_name)).setMtu(mtu)
                .setConfigureIntent(PendingIntent.getActivity(this, 0,
                        new Intent(this, AddressActivity.class).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
                        PendingIntent.FLAG_IMMUTABLE));
        if (Build.VERSION.SDK_INT >= 29) b.setMetered(false);    // (it still counts as metered over the SIM)
        try {
            // Its own traffic is what carries the tunnel. And inside it, this app might be deaf after an update: see Deaf.
            b.addDisallowedApplication(getPackageName());
        } catch (PackageManager.NameNotFoundException e) {
            throw new IllegalStateException(e);
        }
        return b;
    }

    /** One that takes everything, and has no way out yet. */
    private Builder plain() {
        return builder(1500).addAddress("172.19.0.1", 30).addRoute("0.0.0.0", 0).addDnsServer("172.19.0.2")
                .setUnderlyingNetworks(new Network[0]);
    }

    /** The interface, or -1 when Android refuses: another VPN app is in charge here. */
    private int establish(Builder b) {
        try {
            ParcelFileDescriptor p = b.establish();
            if (p != null) return p.detachFd();
        } catch (RuntimeException e) {
            App.note("open the tunnel", e);
        }
        set(State.OFF, getString(R.string.tunnel_refused));
        return -1;
    }

    // ---------------------------------------------------------------- the SIM

    private void sim() {
        int fd = establish(plain());
        if (fd < 0) return;
        core = Core.startSim(fd, 1500);
        if (core == 0) {
            set(State.OFF, getString(R.string.tunnel_failed));
            return;
        }
        set(State.WAITING, getString(R.string.sim_waiting));
        watching = new ConnectivityManager.NetworkCallback() {
            @Override
            public void onLinkPropertiesChanged(Network n, LinkProperties p) {
                StringBuilder dns = new StringBuilder();
                for (InetAddress a : p.getDnsServers()) dns.append(a.getHostAddress()).append(' ');
                through = n;
                Core.setSim(core, n.getNetworkHandle(), dns.toString());
                setUnderlyingNetworks(new Network[]{n});
                set(State.ON, "");
            }

            @Override
            public void onLost(Network n) {
                if (!n.equals(through)) return;
                through = null;
                Core.setSim(core, 0, "");
                setUnderlyingNetworks(new Network[0]);
                set(State.WAITING, getString(R.string.sim_waiting));
            }
        };
        // Android keeps the SIM's data connection open beside the Wi-Fi for as long as this request lasts.
        networks.requestNetwork(new NetworkRequest.Builder()
                .addTransportType(NetworkCapabilities.TRANSPORT_CELLULAR)
                .addCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET).build(), watching, work);
    }

    // ---------------------------------------------------------------- a WireGuard server

    private void server() {
        WgConfig config;
        try {
            config = WgConfig.parse(Servers.text(this, Address.detail(this)));
        } catch (WgConfig.Bad | IOException e) {
            App.note("read the server's file", e);
            set(State.OFF, getString(R.string.server_unreadable));
            return;
        }
        // Before the server is even looked for: Android keeps this service running only while it has an interface.
        held = establish(config);
        if (held < 0) return;
        setUnderlyingNetworks(null);                    // whatever the main phone uses, and no longer the SIM
        set(State.WAITING, getString(R.string.server_waiting));
        watching = new ConnectivityManager.NetworkCallback() {
            @Override
            public void onAvailable(Network n) {
                through = n;
                open(config);
            }

            @Override
            public void onLost(Network n) {
                if (n.equals(through)) through = null;
            }
        };
        networks.registerNetworkCallback(new NetworkRequest.Builder()
                .addCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
                .addCapability(NetworkCapabilities.NET_CAPABILITY_NOT_VPN).build(), watching, work);
    }

    private int establish(WgConfig config) {
        Builder b = builder(config.mtu());
        try {
            for (String a : config.addresses) {
                String[] p = a.split("/");
                b.addAddress(p[0], Integer.parseInt(p[1]));
            }
            for (String a : config.servers()) b.addDnsServer(a);
            b.addRoute("0.0.0.0", 0);
            if (config.six()) b.addRoute("::", 0);      // also when the server does not carry it: better lost than leaked
        } catch (IllegalArgumentException e) {          // an address Android does not take
            App.note("use the server's file", e);
            set(State.OFF, getString(R.string.server_unreadable));
            return -1;
        }
        return establish(b);
    }

    private void open(WgConfig config) {
        if (through == null || held < 0) return;
        String ip = resolve(config.peers.get(0).host);
        if (ip == null) {
            set(State.WAITING, getString(R.string.server_unknown, config.peers.get(0).host));
            work.postDelayed(() -> open(config), LATER, 5_000);
            return;
        }
        int fd = held;
        held = -1;
        core = Core.startWireGuard(this, fd, config.mtu(), String.join(" ", config.addresses), String.join(" ", config.servers()),
                config.settings(ip));
        if (core == 0) {
            set(State.OFF, getString(R.string.tunnel_failed));
            return;
        }
        since = heardAt = System.currentTimeMillis();
        heard = sentThen = silent = 0;
        work.postDelayed(looking, LATER, LOOK_SOON);
    }

    private String resolve(String host) {
        if (WgConfig.isAddress(host)) return host;
        try {
            InetAddress six = null;
            for (InetAddress a : through.getAllByName(host)) {
                if (a instanceof Inet4Address) return a.getHostAddress();
                six = a;
            }
            return six == null ? null : six.getHostAddress();
        } catch (IOException e) {
            return null;
        }
    }

    /** Whether the server answers. WireGuard itself never says that it does not. */
    private void look() {
        String[] s = Core.stats(core).split(" ");
        long now = System.currentTimeMillis(), shake = Long.parseLong(s[0]), sent = Long.parseLong(s[1]);
        if (Long.parseLong(s[2]) != heard) {
            heard = Long.parseLong(s[2]);
            heardAt = now;
            sentThen = sent;
        }
        if (shake > 0 && now / 1000 - shake < DEAD_AFTER) {
            silent = 0;
            // The apps ask and nothing comes back: said at once, long before WireGuard gives the connection up.
            if (now - heardAt > NO_ANSWER && sent - sentThen > A_QUESTION) set(State.WAITING, getString(R.string.server_silent));
            else set(State.ON, "");
        } else if (shake == 0) {
            if (now - since > NO_ANSWER) set(State.WAITING, getString(R.string.server_silent));
        } else if (++silent > 1) {                      // (once is normal just after the device wakes up)
            set(State.WAITING, getString(R.string.server_waiting));
            connect();                                  // its address may have changed: ask for it again
            return;
        }
        work.removeCallbacks(looking);
        work.postDelayed(looking, LATER, state == State.WAITING && shake == 0 ? LOOK_SOON : watchers.isEmpty() ? LOOK_LATER : LOOK_WATCHED);
    }
}
