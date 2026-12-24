package app.hatif.jadid;

import android.content.Context;
import java.io.File;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;

/** The WireGuard files the user has added, one file for each, in the app's private storage. */
final class Servers {
    private Servers() {}

    private static File folder(Context c) {
        File f = new File(c.getFilesDir(), "servers");
        f.mkdirs();
        return f;
    }

    private static File file(Context c, String name) {
        return new File(folder(c), name + ".conf");
    }

    static List<String> names(Context c) {
        List<String> l = new ArrayList<>();
        String[] files = folder(c).list();
        if (files != null) for (String f : files) if (f.endsWith(".conf")) l.add(f.substring(0, f.length() - 5));
        Collections.sort(l);
        return l;
    }

    static String text(Context c, String name) throws IOException {
        return new String(Files.readAllBytes(file(c, name).toPath()), StandardCharsets.UTF_8);
    }

    /** Checks the file and keeps it. Returns the name it was given. */
    static String add(Context c, String suggested, String text) throws WgConfig.Bad, IOException {
        WgConfig config = WgConfig.parse(text);
        String name = name(suggested);
        if (name.isEmpty()) name = name(config.peers.get(0).host);
        String free = name;
        for (int i = 2; file(c, free).exists() && !text(c, free).equals(text); i++) free = name + " " + i;
        Files.write(file(c, free).toPath(), text.getBytes(StandardCharsets.UTF_8));
        return free;
    }

    static void remove(Context c, String name) {
        file(c, name).delete();
    }

    /** "folder/Paris 1.conf" becomes "Paris 1". */
    static String name(String file) {
        if (file == null) return "";
        String s = file.substring(file.lastIndexOf('/') + 1).replaceFirst("(?i)\\.(conf|txt)$", "");
        s = s.replaceAll("[\\p{Cntrl}\\\\:*?\"<>|]", " ").replaceAll("^[.\\s]+", "").trim();
        return s.length() > 40 ? s.substring(0, 40).trim() : s;
    }
}
