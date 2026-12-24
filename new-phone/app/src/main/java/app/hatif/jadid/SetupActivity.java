package app.hatif.jadid;

import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.LauncherActivityInfo;
import android.content.pm.PackageManager;
import android.os.Build;
import android.os.Bundle;
import android.os.SystemClock;
import android.os.UserManager;
import android.provider.Settings;
import android.view.View;
import android.widget.ImageView;
import java.util.Locale;

/** In the main phone, while there is no new phone to open: creates it, waits for it, or says why this device will not. */
public final class SetupActivity extends Screen {
    private static final int CREATE = 1;
    private boolean seen;                                        // whether this screen is the one in front
    private boolean creating;
    /** How often it has not got there. Android has two ways to do it, and they take turns. */
    private int failed;
    private int waited;
    private long there;                                          // since when the new phone is there and cannot be opened
    private long knocked;                                        // when it was last tried nevertheless
    private long hoping;                                         // since when one that was begun is waited for
    private boolean left;                                        // it will never be ready, and has to be removed first
    private final Runnable watching = this::watch;

    @Override
    protected void onCreate(Bundle b) {
        super.onCreate(b);
        setContentView(R.layout.setup);
        creating = b != null && b.getBoolean("creating");
        failed = b == null ? 0 : b.getInt("failed");
        findViewById(R.id.wallpaper).setBackground(new Wallpaper(0));
        this.<ImageView>findViewById(R.id.picture).setImageDrawable(new PhonePicture(dp(90)));
        tap(R.id.create, () -> {
            if (there != 0 || left) showAccounts();
            else create();
        });
        tap(R.id.details, this::copyDetails);
        if (Phone.door(this) == null && !Phone.canCreate(this)) hope();
    }

    @Override
    protected void onSaveInstanceState(Bundle b) {
        super.onSaveInstanceState(b);
        b.putBoolean("creating", creating);
        b.putInt("failed", failed);
    }

    @Override
    protected void onResume() {
        super.onResume();
        seen = true;
        if (!creating) watch();
    }

    @Override
    protected void onPause() {
        seen = false;
        App.ui.removeCallbacks(watching);
        super.onPause();
    }

    @Override
    protected void onStop() {
        super.onStop();
        if (knocked != 0) finish();                              // Android asks for its PIN over this, and opens it then
    }

    /** The new phone may have been created meanwhile, or by an earlier attempt that this screen gave up too soon. */
    private void watch() {
        if (enter()) return;
        // The user has removed it meanwhile, in Android's settings.
        if ((left || there != 0 && Phone.door(this) == null) && Phone.canCreate(this)) {
            begun(false);
            recreate();
            return;
        }
        if (hoping != 0 && SystemClock.elapsedRealtime() - hoping > 60_000) {
            hoping = 0;
            prefs().edit().putBoolean("in vain", true).apply();
            refused();
        }
        App.ui.postDelayed(watching, 500);
    }

    private SharedPreferences prefs() {
        return getSharedPreferences("setup", MODE_PRIVATE);
    }

    /** Whether Android has begun with a new phone, and nobody has seen the end of it. */
    private void begun(boolean yes) {
        if (prefs().getBoolean("begun", false) != yes) prefs().edit().putBoolean("begun", yes).remove("in vain").apply();
    }

    /**
     * There is none to open, and Android will not create any. When that is because one was cut short, it gets ready by itself
     * (see {@link Resident}). Unless the device was cut off right at the start: then it is left with one that never starts.
     */
    private void hope() {
        if (!prefs().getBoolean("begun", false) || prefs().getBoolean("in vain", false)) {
            refused();
            return;
        }
        hoping = SystemClock.elapsedRealtime();
        text(R.id.text, getString(R.string.setup_wait));
        show(R.id.note, false);
        show(R.id.create, false);
    }

    private void create() {
        try {
            begun(Phone.canCreate(this));
            creating = true;
            startActivityForResult(Phone.create(this, failed % 2 == 0), CREATE);
        } catch (RuntimeException e) {                           // no such screen on this device, or not for us
            App.note("create", e);
            creating = false;
            refused();
        }
    }

    @Override
    protected void onActivityResult(int request, int result, Intent data) {
        if (request != CREATE) return;
        if (Phone.canCreate(this)) begun(false);
        if (result == RESULT_OK) {
            waited = 0;
            waitForIt();
            return;
        }
        creating = false;
        failed++;
        if (enter()) return;
        if (!Phone.canCreate(this)) hope();
        else if (failed > 1) refused();                          // both ways have failed: there may be another one on this device
        else {
            text(R.id.note, getString(R.string.setup_stopped));
            text(R.id.create, getString(R.string.setup_again));
            show(R.id.details, true);
        }
    }

    /** Android says "created" a little before the new phone can be opened. */
    private void waitForIt() {
        if (isDestroyed() || enter()) return;
        if (there != 0) {                                        // it is there, and the rest is as on any other day
            creating = false;
            if (seen) watch();
            return;
        }
        text(R.id.text, getString(R.string.setup_wait));
        show(R.id.note, false);
        show(R.id.create, false);
        if (++waited < 180) App.ui.postDelayed(this::waitForIt, 500);
        else {
            creating = false;
            recreate();
        }
    }

    private boolean enter() {
        LauncherActivityInfo door = Phone.door(this);
        if (door == null) return false;
        begun(false);
        Phone.Behind behind = Phone.behind(this, door);
        long now = SystemClock.elapsedRealtime();
        if (behind != Phone.Behind.READY) {
            if (there == 0) there = now;
            boolean late = now - there > 20_000;
            text(R.id.text, getString(late ? R.string.stopped_text : R.string.opening));
            text(R.id.create, getString(R.string.accounts));
            show(R.id.create, late);
            show(R.id.note, false);
            // What opens while Android is still starting it can get lost. When that takes long, it is a PIN that Android waits for.
            if (behind == Phone.Behind.STOPPED || now - Math.max(there, knocked) < 2_500) return false;
            knocked = now;
        }
        try {
            Phone.open(this, door);
        } catch (RuntimeException e) {
            App.note("open the new phone", e);
            return false;
        }
        if (behind != Phone.Behind.READY) return false;
        finish();
        return true;
    }

    /**
     * To Android's own switch for the new phone, and to its removal. No app may lead any nearer than its page of accounts, and
     * the one that Android 17 opens here leaves out those of a second phone: there the way begins at the first page.
     */
    private void showAccounts() {
        for (String page : new String[]{Build.VERSION.SDK_INT < 37 ? Settings.ACTION_SYNC_SETTINGS : Settings.ACTION_SETTINGS, Settings.ACTION_SETTINGS}) {
            try {
                // Apart from this app, or its icon would lead back there; and from the start, not where the user left off.
                startActivity(new Intent(page).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TASK));
                return;
            } catch (RuntimeException e) {                       // not on this device
                App.note(page, e);
            }
        }
    }

    private void refused() {
        int why = !getPackageManager().hasSystemFeature(PackageManager.FEATURE_MANAGED_USERS) ? R.string.refused_never
                : getSystemService(UserManager.class).getUserProfiles().size() > 1 ? R.string.refused_other
                : prefs().getBoolean("begun", false) && !Phone.canCreate(this) ? R.string.refused_left : R.string.refused_unknown;
        left = why == R.string.refused_left;
        String maker = Build.MANUFACTURER.toLowerCase(Locale.ROOT);
        int instead = maker.contains("samsung") ? R.string.refused_samsung
                : maker.contains("xiaomi") ? R.string.refused_xiaomi
                : Build.VERSION.SDK_INT < 35 ? 0
                : left ? R.string.left_private : R.string.refused_private;       // (Android 17 shows nowhere what was left)
        text(R.id.title, getString(left ? R.string.setup_title : R.string.refused_title));
        text(R.id.text, getString(why));
        findViewById(R.id.note).setVisibility(instead == 0 ? View.GONE : View.VISIBLE);
        if (instead != 0) text(R.id.note, getString(instead));
        text(R.id.create, getString(left ? R.string.accounts : R.string.setup_again));
        show(R.id.create, true);
        show(R.id.details, !left);
    }
}
