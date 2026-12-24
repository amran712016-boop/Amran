package app.hatif.jadid;

import android.app.Application;
import android.content.Context;
import android.os.Handler;
import android.os.Looper;
import android.util.Log;
import java.util.ArrayDeque;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/** The app's process, which runs once in the main phone and once in the new one, with separate data in each. */
public final class App extends Application {
    static final Handler ui = new Handler(Looper.getMainLooper());
    static final ExecutorService io = Executors.newCachedThreadPool();
    private static final ArrayDeque<String> notes = new ArrayDeque<>();

    @Override
    public void onCreate() {
        super.onCreate();
        Thread.UncaughtExceptionHandler android = Thread.getDefaultUncaughtExceptionHandler();
        Thread.setDefaultUncaughtExceptionHandler((thread, error) -> {
            String trace = Log.getStackTraceString(error);
            getSharedPreferences("crash", MODE_PRIVATE).edit()
                    .putString("last", trace.substring(0, Math.min(trace.length(), 6000))).commit();
            android.uncaughtException(thread, error);
        });
        if (Phone.owner(this)) io.execute(() -> {
            Phone.prepareOnce(this);
            Phone.settle(this);
            Phone.attempt("lock the internet", () -> Address.enforce(this));
            Phone.systemApps(this);
            Keeper.hire(this);
        });
    }

    /** Something Android refused. Not worth stopping for, but worth knowing when a user asks why. */
    static void note(String what, Throwable why) {
        Log.w("NewPhone", what, why);
        synchronized (notes) {
            if (notes.size() == 20) notes.removeFirst();
            notes.add(what + ": " + why);
        }
    }

    static String notes(Context c) {
        StringBuilder s = new StringBuilder();
        synchronized (notes) {
            for (String n : notes) s.append(n).append('\n');
        }
        return s + c.getSharedPreferences("crash", MODE_PRIVATE).getString("last", "");
    }
}
