package app.jihaz.thani;

/** A very small JSON writer for the values handed to the screen. */
final class Json {
    private final StringBuilder b = new StringBuilder("{");
    private boolean more;

    private void key(String k) {
        if (more) b.append(',');
        more = true;
        b.append(quote(k)).append(':');
    }

    Json text(String k, String v) {
        key(k);
        b.append(v == null ? "null" : quote(v));
        return this;
    }

    Json num(String k, long v) {
        key(k);
        b.append(v);
        return this;
    }

    Json flag(String k, boolean v) {
        key(k);
        b.append(v ? "true" : "false");
        return this;
    }

    String end() {
        return b.append('}').toString();
    }

    static String quote(String s) {
        StringBuilder q = new StringBuilder("\"");
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            if (c == '"' || c == '\\') q.append('\\').append(c);
            else if (c < 32 || c == 0x2028 || c == 0x2029 || c == '<') {
                String h = Integer.toHexString(c);
                q.append("\\u");
                for (int k = h.length(); k < 4; k++) q.append('0');
                q.append(h);
            } else q.append(c);
        }
        return q.append('"').toString();
    }
}
