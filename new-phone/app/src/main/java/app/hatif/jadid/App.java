package app.hatif.jadid;

import android.Manifest;
import android.app.Application;
import android.content.Context;
import android.content.pm.PackageManager;
import android.os.Handler;
import android.os.Looper;
import android.os.UserManager;
import android.util.Log;
import java.util.ArrayDeque;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/** The app's process, which runs once in the main phone and once in the new one, with separate data in each. */
public final class App extends Application {
    static final Handler ui = new Handler(Looper.getMainLooper());
    static final ExecutorService io = Executors.newCachedThreadPool();
    private static final ArrayDeque<String> notes = new ArrayDeque<>();
    private static UserManager phone;
    private static boolean broken;

    /** Whether this phone's storage is open. In a new phone with a PIN of its own it is not, until that has been entered. */
    static boolean readable() {
        return phone.isUserUnlocked();
    }

    /** Whether Android has forgotten to give this app what it gives every app. */
    static boolean broken() {
        return broken;
    }

    @Override
    public void onCreate() {
        super.onCreate();
        phone = getSystemService(UserManager.class);
        broken = checkSelfPermission(Manifest.permission.ACCESS_NETWORK_STATE) != PackageManager.PERMISSION_GRANTED;
        Thread.UncaughtExceptionHandler android = Thread.getDefaultUncaughtExceptionHandler();
        Thread.setDefaultUncaughtExceptionHandler((thread, error) -> {
            try {
                String trace = Log.getStackTraceString(error);
                if (readable()) getSharedPreferences("crash", MODE_PRIVATE).edit()
                        .putString("last", trace.substring(0, Math.min(trace.length(), 6000))).commit();
            } finally {
                android.uncaughtException(thread, error);
            }
        });
        begin();
    }

    private void begin() {
        if (!readable()) ui.postDelayed(this::begin, 200);
        else if (Phone.owner(this)) io.execute(() -> {
            Phone.prepareOnce(this);
            Phone.settle(this);
            Phone.attempt("lock the internet", () -> Address.enforce(this));
            Phone.attempt("keep it connected", () -> Keeper.hire(this));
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
