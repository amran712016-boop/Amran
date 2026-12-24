package app.hatif.jadid;

import java.util.ArrayList;
import java.util.Base64;
import java.util.List;
import java.util.Locale;

/** A WireGuard file (.conf): what it says, or a plain sentence about what is wrong with it. */
final class WgConfig {
    /** What is wrong, in words for the user. */
    static final class Bad extends Exception {
        Bad(String message) {
            super(message);
        }
    }

    static final class Peer {
        String publicKey, sharedKey, host;
        int port, keepalive;
        final List<String> allowed = new ArrayList<>();
    }

    String privateKey;
    int mtu;
    final List<String> addresses = new ArrayList<>();
    final List<String> dns = new ArrayList<>();
    final List<Peer> peers = new ArrayList<>();

    private WgConfig() {}

    static WgConfig parse(String text) throws Bad {
        WgConfig c = new WgConfig();
        Peer peer = null;
        String section = "";
        for (String raw : text.replace("\uFEFF", "").split("[\r\n]+")) {
            String line = raw.replaceFirst("[#;].*", "").trim();
            if (line.isEmpty()) continue;
            if (line.startsWith("[")) {
                section = line.toLowerCase(Locale.ROOT);
                if (section.equals("[peer]")) c.peers.add(peer = new Peer());
                else if (!section.equals("[interface]")) throw new Bad("هذا ليس ملف WireGuard. ابحث عن ملف ينتهي بـ \u2066.conf\u2069");
                continue;
            }
            int at = line.indexOf('=');
            if (at < 0 || section.isEmpty()) throw new Bad("هذا ليس ملف WireGuard. ابحث عن ملف ينتهي بـ \u2066.conf\u2069");
            String key = line.substring(0, at).trim().toLowerCase(Locale.ROOT), value = line.substring(at + 1).trim();
            if (value.isEmpty()) continue;
            if (peer == null) c.own(key, value);
            else c.peer(peer, key, value);
        }
        c.check();
        return c;
    }

    private void own(String key, String value) throws Bad {
        switch (key) {
            case "privatekey" -> privateKey = hex(value, "المفتاح الخاص (PrivateKey)");
            case "address" -> {
                for (String a : list(value)) addresses.add(subnet(a));
            }
            case "dns" -> {
                for (String a : list(value)) if (isAddress(a)) dns.add(a);     // (names here are search domains)
            }
            case "mtu" -> mtu = number(value, 576, 9000, "MTU");
            case "jc", "jmin", "jmax", "s1", "s2", "h1", "h2", "h3", "h4" ->
                    throw new Bad("هذا ملف AmneziaWG، والتطبيق يقبل WireGuard العادي فقط.");
            default -> { }
        }
    }

    private void peer(Peer p, String key, String value) throws Bad {
        switch (key) {
            case "publickey" -> p.publicKey = hex(value, "المفتاح العام (PublicKey)");
            case "presharedkey" -> p.sharedKey = hex(value, "المفتاح المشترك (PresharedKey)");
            case "persistentkeepalive" -> p.keepalive = value.equalsIgnoreCase("off") ? 0
                    : number(value, 0, 65535, "PersistentKeepalive");
            case "allowedips" -> {
                for (String a : list(value)) p.allowed.add(subnet(a));
            }
            case "endpoint" -> {
                int colon = value.lastIndexOf(':');
                if (colon < 1) throw new Bad("عنوان الخادم (Endpoint) ناقص: " + value);
                p.host = value.substring(0, colon).replaceAll("[\\[\\]]", "");
                p.port = number(value.substring(colon + 1), 1, 65535, "منفذ الخادم (Endpoint)");
            }
            default -> { }
        }
    }

    private void check() throws Bad {
        if (privateKey == null) throw new Bad("المفتاح الخاص (PrivateKey) غير موجود في الملف.");
        if (addresses.isEmpty()) throw new Bad("عنوان الجهاز (Address) غير موجود في الملف.");
        if (peers.isEmpty()) throw new Bad("بيانات الخادم (Peer) غير موجودة في الملف.");
        boolean all = false;
        for (Peer p : peers) {
            if (p.publicKey == null) throw new Bad("المفتاح العام للخادم (PublicKey) غير موجود في الملف.");
            all |= p.allowed.contains("0.0.0.0/0") || p.allowed.contains("0.0.0.0/1") && p.allowed.contains("128.0.0.0/1");
        }
        if (peers.get(0).host == null) throw new Bad("عنوان الخادم (Endpoint) غير موجود في الملف.");
        // A partial tunnel would leave the new phone without internet, or suggest an address it does not have.
        if (!all) throw new Bad("هذا الملف يمرّر جزءًا من الإنترنت فقط. اطلب من مزوّدك ملفًا فيه AllowedIPs = 0.0.0.0/0");
        if (dns.isEmpty()) {                   // without one, the names of sites would be asked of the modem's network
            dns.add("1.1.1.1");
            dns.add("9.9.9.9");
        }
    }

    int mtu() {
        return mtu > 0 ? mtu : 1280;
    }

    /** The DNS servers that can be reached from the addresses it has. */
    List<String> servers() {
        List<String> l = new ArrayList<>();
        for (String s : dns) if (six() || !s.contains(":")) l.add(s);
        return l;
    }

    boolean six() {
        for (String a : addresses) if (a.contains(":")) return true;
        return false;
    }

    /** For the core. {@code ip} is the resolved address of the first peer's host. */
    String settings(String ip) {
        StringBuilder s = new StringBuilder("private_key=").append(privateKey).append("\nreplace_peers=true\n");
        for (int i = 0; i < peers.size(); i++) {
            Peer p = peers.get(i);
            s.append("public_key=").append(p.publicKey).append('\n');
            if (p.sharedKey != null) s.append("preshared_key=").append(p.sharedKey).append('\n');
            String to = i == 0 ? ip : isAddress(p.host) ? p.host : null;
            if (to != null) s.append("endpoint=").append(to.contains(":") ? "[" + to + "]" : to).append(':').append(p.port).append('\n');
            // Always on: networks forget a silent connection, and calls and messages would stop arriving.
            s.append("persistent_keepalive_interval=").append(p.keepalive > 0 ? p.keepalive : 25).append('\n');
            for (String a : p.allowed) s.append("allowed_ip=").append(a).append('\n');
        }
        return s.toString();
    }

    private static List<String> list(String value) {
        List<String> l = new ArrayList<>();
        for (String s : value.split(",")) if (!s.trim().isEmpty()) l.add(s.trim());
        return l;
    }

    private static String hex(String key, String name) throws Bad {
        try {
            byte[] b = Base64.getDecoder().decode(key);
            if (b.length != 32) throw new IllegalArgumentException();
            StringBuilder s = new StringBuilder();
            for (byte x : b) s.append(String.format(Locale.ROOT, "%02x", x));
            return s.toString();
        } catch (IllegalArgumentException e) {
            throw new Bad(name + " غير صحيح. تأكد أنك نسخت الملف كاملًا.");
        }
    }

    private static int number(String value, int min, int max, String name) throws Bad {
        try {
            int n = Integer.parseInt(value.trim());
            if (n >= min && n <= max) return n;
        } catch (NumberFormatException e) {
            // said below
        }
        throw new Bad(name + " غير صحيح: " + value);
    }

    /** "10.0.0.2" and "10.0.0.2/32" both come out as the second. */
    private static String subnet(String value) throws Bad {
        String[] p = value.split("/", 2);
        boolean six = p[0].contains(":");
        if (!isAddress(p[0])) throw new Bad("عنوان غير صحيح في الملف: " + value);
        return p[0] + "/" + (p.length == 1 ? six ? 128 : 32 : number(p[1], 0, six ? 128 : 32, "العنوان " + value));
    }

    /** True for a written address, without ever asking DNS about a name. */
    static boolean isAddress(String s) {
        if (s == null) return false;
        if (s.contains(":")) return s.matches("[0-9a-fA-F:.]+") && s.indexOf(':') != s.lastIndexOf(':');
        String[] p = s.split("\\.", -1);
        if (p.length != 4) return false;
        for (String x : p) if (!x.matches("\\d{1,3}") || Integer.parseInt(x) > 255) return false;
        return true;
    }
}
