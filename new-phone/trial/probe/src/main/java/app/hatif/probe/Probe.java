package app.hatif.probe;

import android.app.Activity;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Intent;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.VpnService;
import android.os.Bundle;
import android.os.Process;
import android.os.SystemClock;
import android.provider.Settings;
import android.util.Log;
import android.widget.TextView;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.UncheckedIOException;
import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.HttpURLConnection;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.net.URL;
import java.net.URLConnection;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.Callable;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CompletionException;
import java.util.concurrent.ExecutionException;
import org.json.JSONObject;

/** Does what it is told ("do") and answers with one line of JSON in the log, marked with the caller's number ("id"). */
public final class Probe extends Activity {
    private TextView shown;
    private Intent asked;

    @Override
    protected void onCreate(Bundle b) {
        super.onCreate(b);
        shown = new TextView(this);
        shown.setPadding(40, 200, 40, 40);
        shown.setTextSize(16);
        shown.setText("Probe");
        setContentView(shown);
        asked = getIntent();
    }

    @Override
    protected void onNewIntent(Intent i) {
        super.onNewIntent(i);
        asked = i;
        if (hasWindowFocus()) onWindowFocusChanged(true);
    }

    /** Only an app in front may read the clipboard, so everything waits for that. */
    @Override
    public void onWindowFocusChanged(boolean focus) {
        if (!focus || asked == null || asked.getStringExtra("do") == null) return;
        String id = asked.getStringExtra("id"), task = asked.getStringExtra("do"), with = asked.getStringExtra("with");
        asked = null;
        new Thread(() -> {
            Map<String, Object> r = new LinkedHashMap<>();
            r.put("user", Process.myUid() / 100_000);
            switch (task) {
                case "net" -> net(r, with);
                case "load" -> load(r, with);
                case "self" -> self(r);
                case "copy" -> getSystemService(ClipboardManager.class).setPrimaryClip(ClipData.newPlainText("", with));
                case "write" -> write(r, with);
                case "work" -> Dawn.Work.begin(this);
                case "open" -> open(r, with);
                case "carry" -> carry(r);
                case "room" -> r.put("mb", Runtime.getRuntime().maxMemory() >> 20);
                case "many" -> many(r, with);
                default -> r.put("error", "what?");
            }
            String json = new JSONObject(r).toString();
            Log.i("PROBE", id + " " + json);
            runOnUiThread(() -> shown.setText(json.replace(",\"", ",\n\"")));
        }).start();
    }

    // ---------------------------------------------------------------- the internet, by every way an app has

    private static String attempt(Callable<String> c) {
        CompletableFuture<String> f = new CompletableFuture<>();
        Thread t = new Thread(() -> {
            try {
                f.complete(c.call());
            } catch (Throwable e) {
                f.complete("no: " + e.getClass().getSimpleName() + " " + String.valueOf(e.getMessage()).split("\n")[0]);
            }
        });
        t.setDaemon(true);
        t.start();
        try {
            return f.get(9, java.util.concurrent.TimeUnit.SECONDS);
        } catch (Exception e) {
            return "no: nothing came back";
        }
    }

    private void net(Map<String, Object> r, String who) {
        ConnectivityManager m = getSystemService(ConnectivityManager.class);
        Network active = m.getActiveNetwork();
        r.put("active", String.valueOf(active) + " " + transports(m, active));
        CompletableFuture<Void> all = CompletableFuture.allOf(
                put(r, "https", () -> address(either("1.1.1.1", "1.0.0.1"))),
                // (any name under github.io exists, and Android has not kept the answer for one it was never asked)
                put(r, "names", () -> InetAddress.getByName("n" + System.nanoTime() + ".github.io").getHostAddress()),
                put(r, "tcp", () -> {
                    try (Socket s = new Socket()) {
                        s.connect(new InetSocketAddress(InetAddress.getByAddress(new byte[]{8, 8, 8, 8}), 53), 7000);
                        return "yes, from " + s.getLocalAddress().getHostAddress();
                    }
                }),
                put(r, "udp", () -> udp(null)),
                put(r, "six", () -> {
                    try (Socket s = new Socket()) {
                        s.connect(new InetSocketAddress(InetAddress.getByName("2606:4700:4700::1111"), 443), 7000);
                        return "yes, from " + s.getLocalAddress().getHostAddress();
                    }
                }),
                who == null ? CompletableFuture.completedFuture(null) : put(r, "who", () -> read(new URL(who).openConnection()).trim()));
        all.join();
        // And past whatever carries the traffic: straight to the networks underneath.
        for (Network n : m.getAllNetworks()) {
            NetworkCapabilities c = m.getNetworkCapabilities(n);
            if (c == null || c.hasTransport(NetworkCapabilities.TRANSPORT_VPN)) continue;
            String t = transports(m, n);
            r.put("around " + t, attempt(() -> address(read(n.openConnection(new URL("https://1.1.1.1/cdn-cgi/trace"))))));
            r.put("around " + t + " udp", attempt(() -> udp(n)));
        }
    }

    /**
     * What the first of two places says, each asked at the same time: one of them alone does not answer once in some thousand times,
     * when this machine has only just used the same port for it.
     */
    private static String either(String... places) throws Exception {
        CompletableFuture<String> first = new CompletableFuture<>();
        List<CompletableFuture<Void>> all = new ArrayList<>();
        for (String p : places) {
            all.add(CompletableFuture.runAsync(() -> {
                try {
                    first.complete(read(new URL("https://" + p + "/cdn-cgi/trace").openConnection()));
                } catch (IOException e) {
                    Log.i("PROBE", p + ": " + e);
                    throw new UncheckedIOException(e);
                }
            }, x -> new Thread(x).start()));
        }
        CompletableFuture.allOf(all.toArray(new CompletableFuture[0])).whenComplete((x, e) -> {
            if (e != null) first.completeExceptionally(e instanceof CompletionException && e.getCause() instanceof UncheckedIOException u ? u.getCause() : e);
        });
        try {
            return first.get();
        } catch (ExecutionException e) {
            throw e.getCause() instanceof Exception x ? x : e;
        }
    }

    private static CompletableFuture<Void> put(Map<String, Object> r, String key, Callable<String> c) {
        synchronized (r) {
            r.put(key, "");
        }
        return CompletableFuture.runAsync(() -> {
            String s = attempt(c);
            synchronized (r) {
                r.put(key, s);
            }
        }, x -> new Thread(x).start());
    }

    static String transports(ConnectivityManager m, Network n) {
        NetworkCapabilities c = n == null ? null : m.getNetworkCapabilities(n);
        if (c == null) return "none";
        return (c.hasTransport(NetworkCapabilities.TRANSPORT_VPN) ? "vpn " : "") + (c.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) ? "wifi " : "")
                + (c.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR) ? "sim " : "") + (c.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET) ? "cable " : "");
    }

    private static String address(String trace) {
        for (String l : trace.split("\n")) if (l.startsWith("ip=")) return "yes, as " + l.substring(3);
        return "no: " + trace;
    }

    private static String read(URLConnection c) throws IOException {
        c.setConnectTimeout(7000);
        c.setReadTimeout(7000);
        c.setRequestProperty("Connection", "close");
        try (InputStream in = c.getInputStream()) {
            byte[] b = new byte[4096];
            int n, at = 0;
            while (at < b.length && (n = in.read(b, at, b.length - at)) > 0) at += n;
            return new String(b, 0, at, StandardCharsets.UTF_8);
        } finally {
            ((HttpURLConnection) c).disconnect();
        }
    }

    /** One question to a DNS server, written by hand: an app's own UDP. */
    private static String udp(Network n) throws IOException {
        byte[] q = {7, 7, 1, 0, 0, 1, 0, 0, 0, 0, 0, 0, 7, 'e', 'x', 'a', 'm', 'p', 'l', 'e', 3, 'c', 'o', 'm', 0, 0, 1, 0, 1};
        try (DatagramSocket s = new DatagramSocket()) {
            if (n != null) n.bindSocket(s);
            s.setSoTimeout(3000);
            for (int i = 0; i < 2; i++) {
                s.send(new DatagramPacket(q, q.length, InetAddress.getByAddress(new byte[]{8, 8, 8, 8}), 53));
                try {
                    DatagramPacket a = new DatagramPacket(new byte[512], 512);
                    s.receive(a);
                    return "yes, " + a.getLength() + " bytes";
                } catch (java.net.SocketTimeoutException e) {
                    continue;
                }
            }
            return "no: no answer";
        }
    }

    /** Connects to each of "address:port,address:port;seconds;pause" again and again, and says which of these connections were lost. */
    private static void many(Map<String, Object> r, String with) {
        String[] p = with.split(";");
        List<Thread> all = new ArrayList<>();
        Map<String, List<String>> lost = new LinkedHashMap<>();
        Map<String, int[]> made = new LinkedHashMap<>();
        for (String to : p[0].split(",")) {
            lost.put(to, new ArrayList<>());
            made.put(to, new int[1]);
        }
        for (long end = SystemClock.elapsedRealtime() + Long.parseLong(p[1]) * 1000; SystemClock.elapsedRealtime() < end; SystemClock.sleep(Long.parseLong(p[2]))) {
            for (String to : lost.keySet()) {
                Thread t = new Thread(() -> {
                    String[] a = to.split(":");
                    String at = java.time.LocalTime.now().toString();
                    try (Socket s = new Socket()) {
                        s.bind(new InetSocketAddress(0));
                        int port = s.getLocalPort();
                        try {
                            s.connect(new InetSocketAddress(InetAddress.getByName(a[0]), Integer.parseInt(a[1])), 7000);
                            synchronized (made) {
                                made.get(to)[0]++;
                            }
                        } catch (IOException e) {
                            synchronized (made) {
                                lost.get(to).add(at + " " + port + " " + e.getClass().getSimpleName());
                            }
                        }
                    } catch (IOException e) {
                        Log.i("PROBE", "many: " + e);
                    }
                });
                t.start();
                all.add(t);
            }
        }
        for (Thread t : all) try {
            t.join();
        } catch (InterruptedException e) {
            break;
        }
        synchronized (made) {
            for (String to : lost.keySet()) r.put(to, made.get(to)[0] + " made, " + lost.get(to).size() + " lost " + lost.get(to).subList(0, Math.min(8, lost.get(to).size())));
        }
    }

    private void load(Map<String, Object> r, String url) {
        long at = System.nanoTime(), n = 0;
        try (InputStream in = new URL(url).openStream()) {
            byte[] b = new byte[1 << 16];
            for (int k; (k = in.read(b)) > 0; ) n += k;
        } catch (IOException e) {
            r.put("error", e.toString());
        }
        r.put("bytes", n);
        r.put("ms", (System.nanoTime() - at) / 1_000_000);
    }

    /** Fetches a file somebody has sent, and has Android open it, as every messenger and browser does. */
    private void open(Map<String, Object> r, String url) {
        String name = url.substring(url.lastIndexOf('/') + 1);
        try (InputStream in = new URL(url).openStream(); FileOutputStream out = new FileOutputStream(new File(getCacheDir(), name))) {
            byte[] b = new byte[1 << 16];
            for (int k; (k = in.read(b)) > 0; ) out.write(b, 0, k);
        } catch (IOException e) {
            r.put("error", e.toString());
            return;
        }
        r.put("bytes", new File(getCacheDir(), name).length());
        startActivity(new Intent(Intent.ACTION_VIEW).addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                .setDataAndType(android.net.Uri.parse("content://" + getPackageName() + ".files/" + name), "application/vnd.android.package-archive"));
    }

    /** As the VPN app: begins to carry this phone's internet, once Android knows that its user agrees. */
    private void carry(Map<String, Object> r) {
        r.put("may", VpnService.prepare(this) == null);
        r.put("does", String.valueOf(startService(new Intent().setClassName(this, "app.hatif.probe.Carrier"))));
    }

    // ---------------------------------------------------------------- what is of the other phone

    private void self(Map<String, Object> r) {
        r.put("android_id", Settings.Secure.getString(getContentResolver(), Settings.Secure.ANDROID_ID));
        ClipData c = getSystemService(ClipboardManager.class).getPrimaryClip();
        r.put("clipboard", c == null ? "" : String.valueOf(c.getItemAt(0).getText()));
        r.put("mine", Arrays.toString(getExternalFilesDir(null).list()));
        r.put("home", String.valueOf(getExternalFilesDir(null)));
        for (String user : new String[]{"0", "10"}) {
            File f = new File("/storage/emulated/" + user + "/Android/data/app.hatif.probe/files/secret.txt");
            r.put("file of " + user, attempt(() -> new String(java.nio.file.Files.readAllBytes(f.toPath()), StandardCharsets.UTF_8)));
        }
        StringBuilder apps = new StringBuilder();
        for (android.content.pm.ApplicationInfo a : getPackageManager().getInstalledApplications(0)) {
            if ((a.flags & android.content.pm.ApplicationInfo.FLAG_SYSTEM) == 0) apps.append(a.packageName).append(' ');
        }
        r.put("apps", apps.toString().trim());
    }

    private void write(Map<String, Object> r, String text) {
        try (FileOutputStream f = new FileOutputStream(new File(getExternalFilesDir(null), "secret.txt"))) {
            f.write(text.getBytes(StandardCharsets.UTF_8));
            r.put("written", text);
        } catch (IOException e) {
            r.put("error", e.toString());
        }
    }
}
