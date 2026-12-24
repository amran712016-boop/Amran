package app.hatif.jadid;

import android.content.Intent;
import android.content.pm.LauncherActivityInfo;
import android.content.pm.PackageManager;
import android.os.Build;
import android.os.Bundle;
import android.os.SystemClock;
import android.os.UserManager;
import android.view.View;
import android.widget.ImageView;
import java.util.Locale;

/** In the main phone, while there is no new phone: creates it, or says why this device will not. */
public final class SetupActivity extends Screen {
    private static final int CREATE = 1;
    private boolean creating;
    /** Which of Android's two ways to try. The other one is next when this one does not get there. */
    private boolean alone = true;
    private int waited;
    private long stopped;                                        // since when the new phone is there and does not start
    private final Runnable watching = this::watch;

    @Override
    protected void onCreate(Bundle b) {
        super.onCreate(b);
        setContentView(R.layout.setup);
        creating = b != null && b.getBoolean("creating");
        alone = b == null || b.getBoolean("alone");
        findViewById(R.id.wallpaper).setBackground(new Wallpaper(0));
        this.<ImageView>findViewById(R.id.picture).setImageDrawable(new PhonePicture(dp(90)));
        tap(R.id.create, this::create);
        tap(R.id.details, this::copyDetails);
        if (Phone.door(this) == null && !Phone.canCreate(this)) refused();
    }

    @Override
    protected void onSaveInstanceState(Bundle b) {
        super.onSaveInstanceState(b);
        b.putBoolean("creating", creating);
        b.putBoolean("alone", alone);
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (!creating) watch();
    }

    @Override
    protected void onPause() {
        App.ui.removeCallbacks(watching);
        super.onPause();
    }

    /** The new phone may have been created meanwhile, or by an earlier attempt that this screen gave up too soon. */
    private void watch() {
        if (!enter()) App.ui.postDelayed(watching, 1000);
    }

    private void create() {
        try {
            creating = true;
            startActivityForResult(Phone.create(this, alone), CREATE);
        } catch (RuntimeException e) {                           // no such screen on this device, or not for us
            App.note("create", e);
            creating = false;
            refused();
        }
    }

    @Override
    protected void onActivityResult(int request, int result, Intent data) {
        if (request != CREATE) return;
        if (result == RESULT_OK) {
            waited = 0;
            waitForIt();
            return;
        }
        creating = false;
        alone = !alone;
        if (enter()) return;
        if (!Phone.canCreate(this)) refused();
        else {
            text(R.id.note, getString(R.string.setup_stopped));
            text(R.id.create, getString(R.string.setup_again));
            show(R.id.details, true);
        }
    }

    /** Android says "created" a little before the new phone can be opened. */
    private void waitForIt() {
        if (isDestroyed()) return;
        text(R.id.text, getString(R.string.setup_wait));
        show(R.id.note, false);
        show(R.id.create, false);
        if (enter()) return;
        if (++waited < 180) App.ui.postDelayed(this::waitForIt, 500);
        else {
            creating = false;
            recreate();
        }
    }

    private boolean enter() {
        LauncherActivityInfo door = Phone.door(this);
        if (door == null) return false;
        if (Phone.stopped(this, door)) {
            long now = SystemClock.elapsedRealtime();
            if (stopped == 0) stopped = now;
            text(R.id.text, getString(now - stopped < 20_000 ? R.string.opening : R.string.stopped_text));
            show(R.id.note, false);
            show(R.id.create, false);
            return false;
        }
        try {
            Phone.open(this, door);
        } catch (RuntimeException e) {
            App.note("open the new phone", e);
            return false;
        }
        finish();
        return true;
    }

    private void refused() {
        int why = !getPackageManager().hasSystemFeature(PackageManager.FEATURE_MANAGED_USERS) ? R.string.refused_never
                : getSystemService(UserManager.class).getUserProfiles().size() > 1 ? R.string.refused_other : R.string.refused_unknown;
        String maker = Build.MANUFACTURER.toLowerCase(Locale.ROOT);
        int instead = maker.contains("samsung") ? R.string.refused_samsung
                : maker.contains("xiaomi") ? R.string.refused_xiaomi
                : Build.VERSION.SDK_INT >= 35 ? R.string.refused_private : 0;
        text(R.id.title, getString(R.string.refused_title));
        text(R.id.text, getString(why));
        findViewById(R.id.note).setVisibility(instead == 0 ? View.GONE : View.VISIBLE);
        if (instead != 0) text(R.id.note, getString(instead));
        text(R.id.create, getString(R.string.setup_again));
        show(R.id.details, true);
    }
}
