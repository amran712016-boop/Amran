package app.hatif.jadid;

import android.annotation.SuppressLint;
import android.os.Bundle;
import android.widget.ImageView;

/**
 * When the device goes down in the very second in which it creates the new phone, Android has not yet written down which
 * rights the apps in it have. It then starts it without any, and nothing in it can work. See {@link Gate}.
 */
@SuppressLint("Registered")
public final class BrokenActivity extends Screen {
    @Override
    protected void onCreate(Bundle b) {
        setTheme(R.style.DawnOverSheet);
        super.onCreate(null);
        setContentView(R.layout.setup);
        findViewById(R.id.wallpaper).setBackground(new Wallpaper(0));
        this.<ImageView>findViewById(R.id.picture).setImageDrawable(new PhonePicture(dp(90)));
        text(R.id.title, getString(R.string.broken_title));
        text(R.id.text, getString(R.string.broken_text));
        text(R.id.create, getString(R.string.delete_title));
        show(R.id.note, false);
        tap(R.id.create, () -> ask(getString(R.string.delete_ask), getString(R.string.delete_ask_text), R.string.delete_button,
                () -> App.io.execute(() -> Phone.attempt("delete", () -> Phone.delete(this)))));
    }

    @Override
    protected void onSaveInstanceState(Bundle b) {}              // nothing of this one is for the other
}
