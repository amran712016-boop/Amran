package app.hatif.jadid;

import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.pm.LauncherActivityInfo;
import android.content.pm.LauncherApps;
import android.content.pm.PackageInstaller;
import android.content.pm.PackageManager;
import android.content.pm.ResolveInfo;
import android.graphics.drawable.Drawable;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.ParcelFileDescriptor;
import android.os.Process;
import android.os.SystemClock;
import android.provider.Settings;
import android.view.View;
import android.widget.ImageView;
import android.widget.ProgressBar;
import android.widget.TextView;
import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.util.HashSet;
import java.util.List;
import java.util.Set;

/** In the new phone: installs an app the user chose in the main phone, then offers to open it. */
public final class InstallActivity extends Screen {
    private static InstallActivity open;                          // used on the main thread only
    private String pkg;
    private String[] files;
    private Uri file;
    private boolean system, started, inFront;
    private int session = -1;
    private Intent question;                                     // Android's own window, until it can be shown
    private boolean asked;                                       // whether it has been, and nothing is known since
    private long askedAt, backAt;
    private boolean installing;                                  // it was a yes, and Android is at it
    private final Set<String> had = new HashSet<>();             // the apps that were here then
    private int refused;                                         // how many times this one was
    private boolean no;                                          // and whether that is what the sheet says now
    private final Runnable unanswered = this::unanswered, late = this::late;

    @Override
    protected void onCreate(Bundle b) {
        super.onCreate(b);
        setContentView(R.layout.install);
        tap(R.id.close, () -> {
            abandon();
            finish();
        });
        open = this;
        take(getIntent());
    }

    @Override
    protected void onNewIntent(Intent i) {
        super.onNewIntent(i);
        if (started && session >= 0 && !asked) return;            // one at a time: this one first
        abandon();
        take(i);
        begin();
    }

    @Override
    protected void onResume() {
        super.onResume();
        inFront = true;
        if (!started) begin();
        else if (question != null) put();
        else if (no) late();
        else if (asked) {
            backAt = SystemClock.elapsedRealtime();
            App.ui.postDelayed(unanswered, 400);
        }
    }

    @Override
    protected void onPause() {
        inFront = false;
        App.ui.removeCallbacks(unanswered);
        App.ui.removeCallbacks(late);
        super.onPause();
    }

    @Override
    protected void onDestroy() {
        if (open == this) open = null;
        super.onDestroy();
    }

    private void take(Intent i) {
        started = asked = false;
        question = null;
        refused = 0;
        says(false);
        system = i.getBooleanExtra("system", false);
        pkg = i.getStringExtra("package");
        files = i.getStringArrayExtra("files");
        file = i.getClipData() == null ? null : i.getClipData().getItemAt(0).getUri();
        text(R.id.title, i.getStringExtra("label"));
        findViewById(R.id.icon).setVisibility(View.GONE);
        if (files != null) {
            App.io.execute(() -> {
                android.content.pm.PackageInfo p = getPackageManager().getPackageArchiveInfo(files[0], 0);
                if (p == null) return;
                p.applicationInfo.sourceDir = p.applicationInfo.publicSourceDir = files[0];
                Drawable d = p.applicationInfo.loadUnbadgedIcon(getPackageManager());
                App.ui.post(() -> icon(d));
            });
        }
    }

    private void icon(Drawable d) {
        ImageView v = findViewById(R.id.icon);
        v.setImageDrawable(d);
        v.setVisibility(View.VISIBLE);
    }

    private void begin() {
        if (system && Phone.owner(this)) {
            started = true;
            status(R.string.install_copying, true);
            show(R.id.act, false);
            String app = pkg;
            App.io.execute(() -> enable(app));
            return;
        }
        if (files == null && file == null) {
            finish();
            return;
        }
        if (!getPackageManager().canRequestPackageInstalls()) {
            permit();
            return;
        }
        started = true;
        status(R.string.install_copying, true);
        show(R.id.act, false);
        App.io.execute(this::copy);
    }

    /** An app that came with the device is there already, and only has to be switched on for the new phone. */
    private void enable(String app) {
        boolean there = false;
        try {
            Phone.policy(this).setApplicationHidden(Phone.admin(this), app, false);
            if (Phone.installerFree(this)) Phone.policy(this).enableSystemApp(Phone.admin(this), app);
            getPackageManager().getApplicationInfo(app, 0);       // (Android does not say so when it did not)
            there = true;
        } catch (PackageManager.NameNotFoundException | RuntimeException e) {
            App.note("enable " + app, e);
        }
        boolean ok = there;
        App.ui.post(() -> {
            if (!app.equals(pkg) || isDestroyed()) return;        // (another one was chosen since)
            if (ok) {
                done();
                return;
            }
            system = started = false;                             // not one Android can switch on: copy it like any other
            begin();
        });
    }

    /** Android's own switch, once: this app may offer apps for installing. Nothing can be installed before. */
    private void permit() {
        status(R.string.install_permit, false);
        button(R.string.install_permit_button, () -> startActivity(
                new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.fromParts("package", getPackageName(), null))));
    }

    private void copy() {
        PackageInstaller installer = getPackageManager().getPackageInstaller();
        int id = -1;
        try {
            long total = 0, copied = 0;
            if (files != null) for (String f : files) total += new File(f).length();
            else total = size(file);
            PackageInstaller.SessionParams p = new PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL);
            p.setInstallReason(PackageManager.INSTALL_REASON_USER);
            if (pkg != null) p.setAppPackageName(pkg);
            if (total > 0) p.setSize(total);
            id = installer.createSession(p);
            session = id;
            try (PackageInstaller.Session s = installer.openSession(id)) {
                int parts = files == null ? 1 : files.length;
                for (int k = 0; k < parts; k++) {
                    long size = files == null ? total : new File(files[k]).length();
                    try (InputStream in = files == null ? getContentResolver().openInputStream(file)
                            : new ParcelFileDescriptor.AutoCloseInputStream(ParcelFileDescriptor.open(new File(files[k]), ParcelFileDescriptor.MODE_READ_ONLY));
                         OutputStream out = s.openWrite(k + ".apk", 0, size > 0 ? size : -1)) {
                        if (in == null) throw new IOException("no such file");
                        byte[] b = new byte[1 << 16];
                        for (int n; (n = in.read(b)) > 0; ) {
                            out.write(b, 0, n);
                            copied += n;
                            progress(total > 0 ? (int) (copied * 1000 / total) : 0);
                        }
                        s.fsync(out);
                    }
                }
                Intent result = new Intent(this, Result.class);
                s.commit(PendingIntent.getBroadcast(this, id, result, PendingIntent.FLAG_UPDATE_CURRENT
                        | (Build.VERSION.SDK_INT >= 31 ? PendingIntent.FLAG_MUTABLE : 0)).getIntentSender());
            }
        } catch (IOException | RuntimeException e) {
            App.note("copy " + pkg, e);
            if (id >= 0) try {
                installer.abandonSession(id);
            } catch (RuntimeException gone) {
                App.note("abandon", gone);
            }
            App.ui.post(() -> failed(PackageInstaller.STATUS_FAILURE_INVALID));
        }
    }

    private long size(Uri u) {
        try (ParcelFileDescriptor d = getContentResolver().openFileDescriptor(u, "r")) {
            return d == null ? 0 : d.getStatSize();
        } catch (IOException | RuntimeException e) {
            return 0;
        }
    }

    private void progress(int n) {
        ProgressBar p = findViewById(R.id.progress);
        if (p.getProgress() != n) App.ui.post(() -> p.setProgress(n));
    }

    // ---------------------------------------------------------------- what Android answers

    /** Android's answers about the installation. */
    public static final class Result extends BroadcastReceiver {
        @Override
        public void onReceive(Context c, Intent i) {
            InstallActivity a = open;
            if (a == null || i.getIntExtra(PackageInstaller.EXTRA_SESSION_ID, -1) != a.session) return;
            int status = i.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE);
            if (status == PackageInstaller.STATUS_PENDING_USER_ACTION) {
                a.status(R.string.install_confirm, true);
                a.question = i.getParcelableExtra(Intent.EXTRA_INTENT);
                if (a.inFront) a.put();                           // (Android shows no window for an app that is not)
                return;
            }
            a.session = -1;
            a.asked = false;
            if (status == PackageInstaller.STATUS_SUCCESS) {
                a.pkg = i.getStringExtra(PackageInstaller.EXTRA_PACKAGE_NAME);
                a.done();
            } else {
                App.note("install " + a.pkg, new IOException(i.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE)));
                a.failed(status);
            }
        }
    }

    private void put() {
        Intent i = question;
        question = null;
        asked = true;
        askedAt = System.currentTimeMillis();
        had.clear();
        for (LauncherActivityInfo a : here()) had.add(a.getComponentName().getPackageName());
        startActivity(i);
    }

    /**
     * Android's window is gone, and nobody has said what the user chose. Some never do, such as the one that only explains
     * that it is forbidden. (If it is installed after all, the sheet still says so.)
     */
    private void unanswered() {
        PackageInstaller.SessionInfo s = getPackageManager().getPackageInstaller().getSessionInfo(session);
        if (s == null) return;                                    // the answer is on its way
        if (s.isActive() || s.getProgress() > 0) {
            status(R.string.install_now, true);                   // (it may take minutes, while Android is busy with other apps)
        } else if (SystemClock.elapsedRealtime() - backAt > 2_500) {
            App.note("install " + pkg, new IOException("Android's window has closed without an answer"));
            failed(PackageInstaller.STATUS_FAILURE_ABORTED);
            return;
        }
        App.ui.postDelayed(unanswered, 400);
    }

    /** This app in the new phone, if it is there. All of them, when it is a file and Android has not said whose. */
    private List<LauncherActivityInfo> here() {
        return getSystemService(LauncherApps.class).getActivityList(pkg, Process.myUserHandle());
    }

    /**
     * Whether it was installed after all. Some makers of phones have put an installer of their own in the place of Android's.
     * It does it in its own way, and Android then tells us that the user has refused.
     */
    private boolean arrived() {
        PackageManager m = getPackageManager();
        for (LauncherActivityInfo i : here()) {
            String p = i.getComponentName().getPackageName();
            try {
                if (had.contains(p) && m.getPackageInfo(p, 0).lastUpdateTime < askedAt) continue;
                if (pkg == null && "com.android.vending".equals(m.getInstallerPackageName(p))) continue;      // the store did that
                pkg = p;
                return true;
            } catch (PackageManager.NameNotFoundException | IllegalArgumentException e) {
                App.note("look for " + p, e);                     // (gone again meanwhile)
            }
        }
        return false;
    }

    /** It may even say so first, and install it then. */
    private void late() {
        if (arrived()) done();
        else App.ui.postDelayed(late, 1_000);
    }

    private void says(boolean refused) {
        no = refused;
        App.ui.removeCallbacks(late);
        if (no && inFront) App.ui.postDelayed(late, 1_000);
    }

    /** What has been copied for an installation that will not happen now. One that the user has agreed to goes on by itself. */
    private void abandon() {
        int old = session;
        session = -1;
        if (old >= 0 && !installing) Phone.attempt("abandon", () -> getPackageManager().getPackageInstaller().abandonSession(old));
    }

    private void done() {
        says(false);
        abandon();                                                // (only if it has come in another way)
        status(R.string.install_done, false);
        text(R.id.close, getString(R.string.done));
        try {
            text(R.id.title, getPackageManager().getApplicationInfo(pkg, 0).loadLabel(getPackageManager()));
            icon(getPackageManager().getApplicationInfo(pkg, 0).loadUnbadgedIcon(getPackageManager()));
        } catch (PackageManager.NameNotFoundException e) {
            App.note("look at " + pkg, e);
        }
        Intent i = getPackageManager().getLaunchIntentForPackage(pkg);
        for (ResolveInfo r : Phone.owner(this) ? Address.apps(this) : List.<ResolveInfo>of()) {
            if (!r.serviceInfo.packageName.equals(pkg) || !Address.lasting(r)) continue;
            button(R.string.vpn_use, () -> {
                startActivity(new Intent(this, AddressActivity.class).putExtra("vpn", pkg));
                finish();
            });
            return;
        }
        if (i == null) show(R.id.act, false);
        else button(R.string.open, () -> {
            startActivity(i);
            finish();
        });
    }

    private void failed(int status) {
        if (status == PackageInstaller.STATUS_FAILURE_ABORTED && arrived()) {
            done();
            return;
        }
        boolean store = ++refused > 1 && getPackageManager().getLaunchIntentForPackage("com.android.vending") != null;
        status(switch (status) {
            case PackageInstaller.STATUS_FAILURE_ABORTED -> store ? R.string.install_store : R.string.install_cancelled;
            case PackageInstaller.STATUS_FAILURE_BLOCKED -> R.string.install_blocked;
            case PackageInstaller.STATUS_FAILURE_CONFLICT -> R.string.install_conflict;
            case PackageInstaller.STATUS_FAILURE_INCOMPATIBLE -> R.string.install_incompatible;
            case PackageInstaller.STATUS_FAILURE_STORAGE -> R.string.install_space;
            default -> R.string.install_bad_file;
        }, false);
        says(status == PackageInstaller.STATUS_FAILURE_ABORTED);
        button(R.string.setup_again, () -> {
            says(false);
            abandon();
            started = asked = false;
            begin();
        });
    }

    private void status(int message, boolean busy) {
        installing = message == R.string.install_now;
        text(R.id.status, getString(message));
        text(R.id.close, getString(installing ? R.string.close : R.string.cancel));
        ProgressBar p = findViewById(R.id.progress);
        p.setVisibility(busy ? View.VISIBLE : View.GONE);
        p.setIndeterminate(installing);
    }

    private void button(int name, Runnable then) {
        TextView b = findViewById(R.id.act);
        b.setText(name);
        b.setVisibility(View.VISIBLE);
        b.setOnClickListener(v -> then.run());
    }
}
