package app.hatif.jadid;

import android.annotation.SuppressLint;
import android.os.Bundle;
import android.util.Log;

/** What the user sees until this phone's storage is open. Then the screen that was to open comes in its place: see {@link Gate}. */
@SuppressLint("Registered")
public final class EarlyActivity extends Screen {
    private final Runnable looking = this::look;

    @Override
    protected void onCreate(Bundle b) {
        setTheme(R.style.Dawn);
        super.onCreate(null);
        setContentView(R.layout.door);
        findViewById(R.id.wallpaper).setBackground(new Wallpaper(0));
        Log.i("NewPhone", "too early");
    }

    @Override
    protected void onSaveInstanceState(Bundle b) {}              // nothing of this one is for the other

    @Override
    protected void onResume() {
        super.onResume();
        look();
    }

    @Override
    protected void onPause() {
        App.ui.removeCallbacks(looking);
        super.onPause();
    }

    private void look() {
        if (App.readable()) recreate();
        else App.ui.postDelayed(looking, 200);
    }
}
