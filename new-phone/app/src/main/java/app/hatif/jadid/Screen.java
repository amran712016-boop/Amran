package app.hatif.jadid;

import android.app.Activity;
import android.app.AlertDialog;
import android.graphics.Insets;
import android.os.Build;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowInsets;
import android.widget.TextView;
import android.widget.Toast;

/** What every screen here has in common: right to left whatever the device's language, and room for the bars. */
abstract class Screen extends Activity {
    @Override
    public void setContentView(int layout) {
        super.setContentView(layout);
        getWindow().getDecorView().setLayoutDirection(View.LAYOUT_DIRECTION_RTL);
        View root = this.<ViewGroup>findViewById(android.R.id.content).getChildAt(0);
        if (Build.VERSION.SDK_INT >= 30) getWindow().setDecorFitsSystemWindows(false);
        else root.setSystemUiVisibility(root.getSystemUiVisibility() | View.SYSTEM_UI_FLAG_LAYOUT_STABLE
                | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION);
        if (Build.VERSION.SDK_INT >= 29) getWindow().setNavigationBarContrastEnforced(false);
        makeRoom(root, true, true);
    }

    /** Pads the views tagged "insets", "top" or "bottom", so that nothing sits under the bars or the keyboard. */
    static void makeRoom(View v, boolean top, boolean bottom) {
        View above = v.findViewWithTag("top"), below = v.findViewWithTag("bottom"), both = v.findViewWithTag("insets");
        if (both != null) above = below = both;
        View first = top ? above : null, last = bottom ? below : null;
        int t = first == null ? 0 : first.getPaddingTop(), b = last == null ? 0 : last.getPaddingBottom();
        v.setOnApplyWindowInsetsListener((x, insets) -> {
            int up, down;
            if (Build.VERSION.SDK_INT >= 30) {
                Insets bars = insets.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout() | WindowInsets.Type.ime());
                up = bars.top;
                down = bars.bottom;
            } else {
                up = insets.getSystemWindowInsetTop();
                down = insets.getSystemWindowInsetBottom();
            }
            if (first != null) first.setPaddingRelative(first.getPaddingStart(), t + up, first.getPaddingEnd(), first.getPaddingBottom());
            if (last != null) last.setPaddingRelative(last.getPaddingStart(), last.getPaddingTop(), last.getPaddingEnd(), b + down);
            return insets;
        });
        v.requestApplyInsets();
    }

    int dp(float n) {
        return Math.round(n * getResources().getDisplayMetrics().density);
    }

    void text(int id, CharSequence s) {
        this.<TextView>findViewById(id).setText(s);
    }

    void show(int id, boolean visible) {
        findViewById(id).setVisibility(visible ? View.VISIBLE : View.GONE);
    }

    void tap(int id, Runnable r) {
        findViewById(id).setOnClickListener(v -> r.run());
    }

    void say(int message) {
        say(getString(message));
    }

    void say(String message) {
        Toast.makeText(this, message, Toast.LENGTH_LONG).show();
    }

    void ask(CharSequence title, CharSequence message, int yes, Runnable then) {
        AlertDialog d = new AlertDialog.Builder(this).setTitle(title).setMessage(message)
                .setPositiveButton(yes, (x, y) -> then.run()).setNegativeButton(R.string.cancel, null).create();
        d.getWindow().getDecorView().setLayoutDirection(View.LAYOUT_DIRECTION_RTL);
        d.show();
    }

    void copyDetails() {
        App.io.execute(() -> {
            String s = Phone.details(this);
            App.ui.post(() -> {
                getSystemService(android.content.ClipboardManager.class)
                        .setPrimaryClip(android.content.ClipData.newPlainText(getString(R.string.app_name), s));
                say(R.string.details_copied);
            });
        });
    }
}
