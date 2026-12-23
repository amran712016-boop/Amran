package app.jihaz.thani;

import android.content.Context;
import android.os.Build;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.PrintWriter;
import java.io.StringWriter;

/** Keeps a short error log on the phone, so a fault can be copied and reported. */
public final class Crash implements Thread.UncaughtExceptionHandler {
    private static final int MAX = 12000;
    private final Context c;
    private final Thread.UncaughtExceptionHandler next;

    private Crash(Context c, Thread.UncaughtExceptionHandler next) {
        this.c = c;
        this.next = next;
    }

    public static void install(Context c) {
        Thread.UncaughtExceptionHandler h = Thread.getDefaultUncaughtExceptionHandler();
        if (!(h instanceof Crash)) Thread.setDefaultUncaughtExceptionHandler(new Crash(c, h));
    }

    public void uncaughtException(Thread t, Throwable e) {
        note(c, "crash in " + t.getName(), e);
        if (next != null) next.uncaughtException(t, e);
    }

    public static void note(Context c, String where, Throwable e) {
        StringWriter w = new StringWriter();
        if (e != null) e.printStackTrace(new PrintWriter(w));
        String s = "[" + where + "] " + Build.MANUFACTURER + " " + Build.MODEL
                + " / Android " + Build.VERSION.RELEASE + " (" + Build.VERSION.SDK_INT + ")\n" + w + "\n" + read(c);
        if (s.length() > MAX) s = s.substring(0, MAX);
        write(c, s);
    }

    private static File file(Context c) {
        return new File(c.getFilesDir(), "log.txt");
    }

    public static String read(Context c) {
        try {
            File f = file(c);
            if (!f.exists()) return "";
            byte[] b = new byte[(int) f.length()];
            FileInputStream in = new FileInputStream(f);
            int n = 0;
            while (n < b.length) {
                int k = in.read(b, n, b.length - n);
                if (k <= 0) break;
                n += k;
            }
            in.close();
            return new String(b, 0, n, "UTF-8");
        } catch (IOException e) {
            return "";
        }
    }

    public static void write(Context c, String s) {
        try {
            FileOutputStream out = new FileOutputStream(file(c));
            out.write(s.getBytes("UTF-8"));
            out.close();
        } catch (IOException e) {
            return;
        }
    }
}
