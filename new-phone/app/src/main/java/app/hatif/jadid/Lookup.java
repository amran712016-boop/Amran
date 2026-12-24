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

    /** How a question gets out: over a network of Android's, or through this app's own tunnel ({@link Tunnel#fetch}). */
    interface Way {
        String get(URL url) throws IOException;
    }

    static Answer ask(Network n) {
        return ask(url -> get(n, url));
    }

    /** Null when nobody answered. Not for the main thread. */
    static Answer ask(Way way) {
        for (String url : ASK) {
            try {
                Answer a = read(way.get(new URL(url)));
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

    /**
     * The network of the VPN app that carries the new phone's apps, or null while it is not connected. This app's own tunnel
     * is not seen here, because this app itself stays outside of it.
     */
    static Network ofApps(ConnectivityManager m) {
        Network n = m.getActiveNetwork();
        NetworkCapabilities c = n == null ? null : m.getNetworkCapabilities(n);
        return c != null && c.hasTransport(NetworkCapabilities.TRANSPORT_VPN) ? n : null;
    }

    /** The main phone's own connection, by Android's own rule: one that leads to the internet, and rather the modem's Wi-Fi than the SIM. */
    static Network ofModem(ConnectivityManager m) {
        Network best = null;
        int most = -1;
        for (Network n : m.getAllNetworks()) {
            NetworkCapabilities c = m.getNetworkCapabilities(n);
            if (c == null || c.hasTransport(NetworkCapabilities.TRANSPORT_VPN)
                    || !c.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)) continue;
            int worth = (c.hasCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED) ? 2 : 0)
                    + (c.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR) ? 0 : 1);
            if (worth <= most) continue;
            best = n;
            most = worth;
        }
        return best;
    }

    /** Whether the main phone is on the internet, as far as Android knows. */
    static boolean works(ConnectivityManager m) {
        Network n = ofModem(m);
        NetworkCapabilities c = n == null ? null : m.getNetworkCapabilities(n);
        return c != null && c.hasCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED);
    }

    static boolean isSim(ConnectivityManager m, Network n) {
        NetworkCapabilities c = n == null ? null : m.getNetworkCapabilities(n);
        return c != null && c.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR);
    }
}
