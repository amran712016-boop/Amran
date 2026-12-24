package app.hatif.jadid;

import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.Locale;

/** Which address the internet sees behind a network: asked of the internet itself, not guessed. */
final class Lookup {
    /** An address and, when known, its country as two letters. */
    record Answer(String ip, String country) {
        String countryName() {
            return country.isEmpty() ? "" : new Locale("", country).getDisplayCountry(new Locale("ar"));
        }
    }

    // The first two answer with lines such as "ip=192.0.2.1" and "loc=SA", the others with the address alone.
    private static final String[] ASK = {"https://1.1.1.1/cdn-cgi/trace", "https://www.cloudflare.com/cdn-cgi/trace",
            "https://api.ipify.org", "https://checkip.amazonaws.com"};

    private Lookup() {}

    /** Null when nobody answered. Not for the main thread. */
    static Answer ask(Network n) {
        for (String url : ASK) {
            try {
                Answer a = read(get(n, new URL(url)));
                if (a != null) return a;
            } catch (IOException | SecurityException e) {
                continue;
            }
        }
        return null;
    }

    static Answer read(String text) {
        String ip = "", country = "";
        for (String line : text.trim().split("\\s+")) {
            if (line.startsWith("ip=")) ip = line.substring(3);
            else if (line.startsWith("loc=")) country = line.substring(4);
            else if (ip.isEmpty() && WgConfig.isAddress(line)) ip = line;
        }
        return WgConfig.isAddress(ip) ? new Answer(ip, country.matches("[A-Z]{2}") ? country : "") : null;
    }

    private static String get(Network n, URL url) throws IOException {
        HttpURLConnection c = (HttpURLConnection) n.openConnection(url);
        try {
            c.setConnectTimeout(7000);
            c.setReadTimeout(7000);
            c.setUseCaches(false);
            c.setRequestProperty("User-Agent", "Mozilla/5.0");      // Android's own would name the device's model
            c.setRequestProperty("Connection", "close");
            if (c.getResponseCode() != 200) throw new IOException("HTTP " + c.getResponseCode());
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            try (InputStream in = c.getInputStream()) {
                byte[] b = new byte[1024];
                for (int k; (k = in.read(b)) > 0 && out.size() < 8192; ) out.write(b, 0, k);
            }
            return out.toString(StandardCharsets.UTF_8.name());
        } finally {
            c.disconnect();
        }
    }

    /** The network the new phone's apps use now, or null while their internet is blocked. */
    static Network ofApps(ConnectivityManager m) {
        Network n = m.getActiveNetwork();
        NetworkCapabilities c = n == null ? null : m.getNetworkCapabilities(n);
        return c != null && c.hasTransport(NetworkCapabilities.TRANSPORT_VPN) ? n : null;
    }

    /** The main phone's own connection: the modem's Wi-Fi when there is one. */
    static Network ofModem(ConnectivityManager m) {
        Network sim = null;
        for (Network n : m.getAllNetworks()) {
            NetworkCapabilities c = m.getNetworkCapabilities(n);
            if (c == null || c.hasTransport(NetworkCapabilities.TRANSPORT_VPN)
                    || !c.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)) continue;
            if (!c.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR)) return n;
            sim = n;
        }
        return sim;
    }

    static boolean isSim(ConnectivityManager m, Network n) {
        NetworkCapabilities c = n == null ? null : m.getNetworkCapabilities(n);
        return c != null && c.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR);
    }
}
