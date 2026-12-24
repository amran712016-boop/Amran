package app.hatif.jadid;

import android.app.Activity;
import android.app.Dialog;
import android.graphics.Insets;
import android.os.Build;
import android.text.TextUtils;
import android.view.DisplayCutout;
import android.view.View;
import android.view.ViewGroup;
import android.view.Window;
import android.view.WindowInsets;
import android.widget.TextView;
import android.widget.Toast;

/** What every screen here has in common: right to left whatever the device's language, and room for the bars. */
abstract class Screen extends Activity {
    @Override
    public void setContentView(int layout) {
        super.setContentView(layout);
        getWindow().getDecorView().setLayoutDirection(View.LAYOUT_DIRECTION_RTL);
        makeRoom(getWindow(), this.<ViewGroup>findViewById(android.R.id.content).getChildAt(0), true, true);
        if (Build.VERSION.SDK_INT < 29 && findViewById(R.id.back) != null) {     // (newer ones veil it themselves)
            getWindow().setNavigationBarColor(getColor(R.color.page) & 0xE6FFFFFF);
        }
    }

    /**
     * Draws behind the bars, and pads the views tagged "insets", "top" or "bottom" so that nothing to read or tap sits
     * under them or under the keyboard. On its side, a phone has its buttons or its camera at the left or the right: the
     * same room is then left at the other end, to keep everything in the middle.
     */
    static void makeRoom(Window w, View v, boolean top, boolean bottom) {
        if (Build.VERSION.SDK_INT >= 30) w.setDecorFitsSystemWindows(false);
        else v.setSystemUiVisibility(v.getSystemUiVisibility() | View.SYSTEM_UI_FLAG_LAYOUT_STABLE
                | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION);
        View above = v.findViewWithTag("top"), below = v.findViewWithTag("bottom"), both = v.findViewWithTag("insets");
        if (both != null) above = below = both;
        View first = top ? above : null, last = bottom ? below : null;
        int t = first == null ? 0 : first.getPaddingTop(), b = last == null ? 0 : last.getPaddingBottom();
        int l = v.getPaddingLeft(), r = v.getPaddingRight();
        v.setOnApplyWindowInsetsListener((x, insets) -> {
            int up, down, side;
            if (Build.VERSION.SDK_INT >= 30) {
                Insets bars = insets.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout() | WindowInsets.Type.ime());
                up = bars.top;
                down = bars.bottom;
                side = Math.max(bars.left, bars.right);
            } else {
                DisplayCutout hole = insets.getDisplayCutout();
                up = Math.max(insets.getSystemWindowInsetTop(), hole == null ? 0 : hole.getSafeInsetTop());
                down = insets.getSystemWindowInsetBottom();
                side = Math.max(Math.max(insets.getSystemWindowInsetLeft(), insets.getSystemWindowInsetRight()),
                        hole == null ? 0 : Math.max(hole.getSafeInsetLeft(), hole.getSafeInsetRight()));
            }
            v.setPadding(l + side, v.getPaddingTop(), r + side, v.getPaddingBottom());
            if (first != null) first.setPaddingRelative(first.getPaddingStart(), t + up, first.getPaddingEnd(), first.getPaddingBottom());
            if (last != null) last.setPaddingRelative(last.getPaddingStart(), last.getPaddingTop(), last.getPaddingEnd(), b + down);
            return insets;
        });
        v.requestApplyInsets();
    }

    int dp(float n) {
        return Math.round(n * getResources().getDisplayMetrics().density);
    }

    /** A text that is there already is left alone: whoever has the screen read out would hear it again and again. */
    void text(int id, CharSequence s) {
        TextView v = findViewById(id);
        if (!TextUtils.equals(v.getText(), s)) v.setText(s);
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

    /** A sheet that comes up from the bottom, over this screen. A tap beside it closes it. */
    Dialog sheet(int layout) {
        Dialog d = new Dialog(this, R.style.Sheet);
        d.setContentView(layout);
        d.getWindow().getDecorView().setLayoutDirection(View.LAYOUT_DIRECTION_RTL);
        d.getWindow().setLayout(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT);
        View outside = d.findViewById(R.id.outside);
        makeRoom(d.getWindow(), outside, false, true);
        outside.setOnClickListener(v -> d.dismiss());
        return d;
    }

    /** Before something that cannot simply be undone. */
    void ask(CharSequence title, CharSequence message, int yes, Runnable then) {
        Dialog d = sheet(R.layout.ask);
        d.<TextView>findViewById(R.id.title).setText(title);
        d.<TextView>findViewById(R.id.text).setText(message);
        d.findViewById(R.id.text).setVisibility(message == null ? View.GONE : View.VISIBLE);
        d.<TextView>findViewById(R.id.yes).setText(yes);
        d.findViewById(R.id.yes).setOnClickListener(v -> {
            d.dismiss();
            then.run();
        });
        d.findViewById(R.id.no).setOnClickListener(v -> d.dismiss());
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
