package app.hatif.jadid;

import android.content.Intent;
import android.os.Bundle;

/** The first thing the user sees of the new phone, while it is being prepared. Android opens it by itself. */
public final class BornActivity extends Screen {
    @Override
    protected void onCreate(Bundle b) {
        super.onCreate(b);
        setContentView(R.layout.door);
        findViewById(R.id.wallpaper).setBackground(new Wallpaper(0));
        text(R.id.message, getString(R.string.setup_wait));
        App.io.execute(() -> {
            Phone.prepareOnce(this);
            App.ui.post(() -> {
                startActivity(new Intent(this, MainActivity.class).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
                finish();
            });
        });
    }
}
