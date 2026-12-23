package app.jihaz.thani;

import android.app.Activity;
import android.app.PendingIntent;
import android.content.Intent;
import android.content.pm.PackageInstaller;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.widget.TextView;
import android.widget.Toast;
import java.io.File;
import java.io.FileInputStream;
import java.io.IOException;
import java.io.OutputStream;

/** Runs inside the second device and installs a copy of an app sent from the phone. */
public final class CloneActivity extends Activity implements Runnable {
    private static final String BACK = "app.jihaz.thani.INSTALLED";
    private static final int ASK_SOURCE = 1;
    private Intent job;
    private TextView text;
    private boolean asked;

    @Override
    protected void onCreate(Bundle b) {
        super.onCreate(b);
        int p = getResources().getDisplayMetrics().densityDpi * 20 / 160;
        text = new TextView(this);
        text.setPadding(p, p, p, p);
        text.setTextSize(18);
        text.setGravity(17);
        text.setTextColor(0xff14201c);
        text.setBackgroundColor(0xffffffff);
        setContentView(text);
        handle(getIntent());
    }

    @Override
    protected void onNewIntent(Intent i) {
        super.onNewIntent(i);
        handle(i);
    }

    @Override
    protected void onActivityResult(int q, int r, Intent d) {
        super.onActivityResult(q, r, d);
        if (q == ASK_SOURCE && job != null) go();
    }

    private void handle(Intent i) {
        if (i == null || !Space.owner(this)) {
            finish();
            return;
        }
        if (BACK.equals(i.getAction())) {
            answer(i);
            return;
        }
        job = i;
        asked = false;
        go();
    }

    private String label() {
        String s = job == null ? null : job.getStringExtra("label");
        return s == null ? "" : s;
    }

    private void go() {
        String pkg = job.getStringExtra("pkg");
        if (pkg == null) {
            finish();
            return;
        }
        if (job.getBooleanExtra("system", false)) {
            try {
                Space.dpm(this).enableSystemApp(Space.admin(this), pkg);
                done("\u0623\u0635\u0628\u062d " + label() + " \u0645\u0648\u062c\u0648\u062f\u064b\u0627 \u0641\u064a \u0627\u0644\u062c\u0647\u0627\u0632 \u0627\u0644\u062b\u0627\u0646\u064a");
                return;
            } catch (Throwable e) {
                Crash.note(this, "enable " + pkg, e);
            }
        }
        if (!getPackageManager().canRequestPackageInstalls()) {
            if (asked) {
                done("\u0644\u0645 \u064a\u064f\u0645\u0646\u062d \u0625\u0630\u0646 \u0627\u0644\u062a\u062b\u0628\u064a\u062a");
                return;
            }
            asked = true;
            text.setText("\u0627\u0633\u0645\u062d \u0644\u062c\u0647\u0627\u0632\u064a \u0627\u0644\u062b\u0627\u0646\u064a \u0628\u062a\u062b\u0628\u064a\u062a \u0627\u0644\u062a\u0637\u0628\u064a\u0642\u0627\u062a\u060c \u062b\u0645 \u0627\u0631\u062c\u0639.");
            startActivityForResult(new Intent("android.settings.MANAGE_UNKNOWN_APP_SOURCES",
                    Uri.parse("package:" + getPackageName())), ASK_SOURCE);
            return;
        }
        text.setText("\u062c\u0627\u0631\u064d \u0646\u0633\u062e " + label() + " \u0625\u0644\u0649 \u0627\u0644\u062c\u0647\u0627\u0632 \u0627\u0644\u062b\u0627\u0646\u064a\u2026");
        new Thread(this, "copy").start();
    }

    /** The copying itself, away from the screen thread. */
    public void run() {
        PackageInstaller.Session s = null;
        try {
            PackageInstaller pi = getPackageManager().getPackageInstaller();
            PackageInstaller.SessionParams sp = new PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL);
            sp.setAppPackageName(job.getStringExtra("pkg"));
            int id = pi.createSession(sp);
            s = pi.openSession(id);
            String[] parts = job.getStringArrayExtra("parts");
            byte[] buf = new byte[65536];
            for (int k = 0; k < parts.length; k++) {
                File f = new File(parts[k]);
                FileInputStream in = new FileInputStream(f);
                OutputStream out = s.openWrite("part" + k + ".apk", 0, f.length());
                int n;
                while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
                s.fsync(out);
                out.close();
                in.close();
            }
            Intent back = new Intent(this, CloneActivity.class);
            back.setAction(BACK);
            back.putExtra("label", label());
            int fl = PendingIntent.FLAG_UPDATE_CURRENT;
            if (Build.VERSION.SDK_INT >= 31) fl |= PendingIntent.FLAG_MUTABLE;
            s.commit(PendingIntent.getActivity(this, id, back, fl).getIntentSender());
            s.close();
        } catch (IOException e) {
            failed(s, e);
        } catch (Throwable e) {
            failed(s, e);
        }
    }

    private void failed(PackageInstaller.Session s, Throwable e) {
        Crash.note(this, "copy " + label(), e);
        if (s != null) s.abandon();
        runOnUiThread(new Done(this, "\u062a\u0639\u0630\u0631 \u0646\u0633\u062e " + label() + ". \u0646\u0632\u0651\u0644\u0647 \u0645\u0646 \u0627\u0644\u0645\u062a\u062c\u0631 \u062f\u0627\u062e\u0644 \u0627\u0644\u062c\u0647\u0627\u0632 \u0627\u0644\u062b\u0627\u0646\u064a."));
    }

    private void answer(Intent i) {
        int st = i.getIntExtra(PackageInstaller.EXTRA_STATUS, 1);
        String name = i.getStringExtra("label");
        if (st == PackageInstaller.STATUS_PENDING_USER_ACTION) {
            Intent ask = i.getParcelableExtra(Intent.EXTRA_INTENT);
            if (ask != null) startActivity(ask);
            return;
        }
        if (st == PackageInstaller.STATUS_SUCCESS) {
            done("\u0623\u0635\u0628\u062d " + name + " \u0645\u0648\u062c\u0648\u062f\u064b\u0627 \u0641\u064a \u0627\u0644\u062c\u0647\u0627\u0632 \u0627\u0644\u062b\u0627\u0646\u064a");
            return;
        }
        String why = i.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE);
        if (st != 3) Crash.note(this, "install " + name + ": " + st + " " + why, null);
        done("\u0644\u0645 \u064a\u0643\u062a\u0645\u0644 \u062a\u062b\u0628\u064a\u062a " + name);
    }

    void done(String s) {
        Toast.makeText(getApplicationContext(), s, 1).show();
        MainActivity.poke();
        finish();
    }

    private static final class Done implements Runnable {
        final CloneActivity a;
        final String s;
        Done(CloneActivity a, String s) {
            this.a = a;
            this.s = s;
        }
        public void run() {
            a.done(s);
        }
    }
}
