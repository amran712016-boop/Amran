package app.jihaz.probe;

import android.app.Activity;
import android.net.ConnectivityManager;
import android.net.LinkProperties;
import android.net.Network;
import android.os.Bundle;
import android.os.Process;
import android.widget.TextView;
import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.InetAddress;
import java.net.URL;

/** Opens a page of the test computer, resolves a name, and writes down what happened. */
public final class Probe extends Activity {
    @Override
    protected void onCreate(Bundle b) {
        super.onCreate(b);
        TextView t = new TextView(this);
        t.setPadding(40, 200, 40, 40);
        t.setTextSize(18);
        t.setText("asking");
        setContentView(t);
        new Thread(() -> {
            String net = "none";
            ConnectivityManager cm = getSystemService(ConnectivityManager.class);
            Network n = cm.getActiveNetwork();
            LinkProperties p = n == null ? null : cm.getLinkProperties(n);
            if (p != null) net = p.getInterfaceName() + " " + p.getLinkAddresses();
            String page = get("http://10.0.2.2:8099/probe?uid=" + Process.myUid());
            String big = get("http://10.0.2.2:8099/big");
            String name;
            try {
                name = "NAME " + InetAddress.getByName("example.com").getHostAddress();
            } catch (Throwable e) {
                name = "NONAME " + e.getMessage();
            }
            String all = "uid " + Process.myUid() + "\nnet " + net + "\n" + page + "\nbig " + big.length() + "\n" + name;
            runOnUiThread(() -> t.setText(all));
            if (!getIntent().getBooleanExtra("loop", false)) return;
            // many short visits, each on a connection of its own, to catch the odd one that gets stuck
            int good = 0;
            long worst = 0;
            StringBuilder bad = new StringBuilder();
            for (int i = 0; i < 60; i++) {
                long at = System.nanoTime();
                String s = get("http://10.0.2.2:8099/loop?n=" + i);
                long ms = (System.nanoTime() - at) / 1000000;
                worst = Math.max(worst, ms);
                if (s.contains("Hello")) good++; else bad.append(i).append(' ').append(s).append("; ");
            }
            String sum = all + "\nloop " + good + "/60 worst " + worst + " ms " + bad;
            runOnUiThread(() -> t.setText(sum));
        }).start();
    }

    private static String get(String at) {
        try {
            HttpURLConnection c = (HttpURLConnection) new URL(at).openConnection();
            c.setConnectTimeout(9000);
            c.setReadTimeout(9000);
            c.setRequestProperty("Connection", "close");
            InputStream in = c.getInputStream();
            ByteArrayOutputStream o = new ByteArrayOutputStream();
            byte[] b = new byte[32768];
            for (int k; (k = in.read(b)) > 0; ) o.write(b, 0, k);
            return o.toString("UTF-8");
        } catch (Throwable e) {
            return "NO " + e;
        }
    }
}
