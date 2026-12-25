package app.hatif.jadid;

import android.app.ActivityManager;
import android.app.Dialog;
import android.content.ComponentName;
import android.content.Intent;
import android.content.pm.ApplicationInfo;
import android.content.pm.LauncherActivityInfo;
import android.content.pm.LauncherApps;
import android.content.pm.PackageManager;
import android.content.pm.ResolveInfo;
import android.graphics.drawable.Drawable;
import android.net.Uri;
import android.os.Bundle;
import android.os.Process;
import android.os.UserHandle;
import android.text.Editable;
import android.text.TextWatcher;
import android.util.Log;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.BaseAdapter;
import android.widget.GridView;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.PopupMenu;
import android.widget.TextView;
import java.text.Collator;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Date;
import java.util.List;
import java.util.Locale;

/**
 * The icon. In the main phone it is only a door: it creates the new phone the first time, and opens it from then on.
 * In the new phone it is the home screen.
 */
public final class MainActivity extends Screen {
    record Item(ComponentName activity, String label, Drawable icon, boolean system) {
        String pkg() {
            return activity.getPackageName();
        }
    }

    /** What is on the home screen. */
    private record Shown(List<Item> apps, String browser) {}

    private boolean home;
    private Shown shown;
    private String docked;
    private AddressCard card;
    private LauncherApps launcher;
    private final List<Item> apps = new ArrayList<>();
    private final Grid grid = new Grid();
    private final LauncherApps.Callback changes = new LauncherApps.Callback() {
        @Override
        public void onPackageRemoved(String p, UserHandle u) {
            load();
        }

        @Override
        public void onPackageAdded(String p, UserHandle u) {
            load();
        }

        @Override
        public void onPackageChanged(String p, UserHandle u) {
            load();
        }

        @Override
        public void onPackagesAvailable(String[] p, UserHandle u, boolean r) {
            load();
        }

        @Override
        public void onPackagesUnavailable(String[] p, UserHandle u, boolean r) {
            load();
        }
    };

    @Override
    protected void onCreate(Bundle b) {
        super.onCreate(b);
        home = Phone.inside(this);
        setContentView(home ? R.layout.home : R.layout.door);
        findViewById(R.id.wallpaper).setBackground(new Wallpaper(0));
        if (!home) return;
        launcher = getSystemService(LauncherApps.class);
        card = new AddressCard(this);
        GridView g = findViewById(R.id.apps);
        g.setAdapter(grid);
        g.setOnItemClickListener((p, v, i, id) -> open(apps.get(i), v));
        g.setOnItemLongClickListener((p, v, i, id) -> {
            menu(apps.get(i), v);
            return true;
        });
        tap(R.id.address, () -> startActivity(new Intent(this, AddressActivity.class)));
        tap(R.id.choose, () -> startActivity(new Intent(this, AddressActivity.class)));
        tap(R.id.on, () -> {
            show(R.id.on, false);
            text(R.id.off_text, getString(R.string.power_starting));
            App.io.execute(() -> {
                try {
                    Phone.power(this, true);
                } catch (Exception e) {
                    App.note("switch on", e);
                }
                App.ui.post(this::power);
            });
        });
        this.<TextView>findViewById(R.id.clock).addTextChangedListener(new TextWatcher() {
            @Override
            public void beforeTextChanged(CharSequence s, int a, int n, int m) {}

            @Override
            public void onTextChanged(CharSequence s, int a, int n, int m) {}

            @Override
            public void afterTextChanged(Editable s) {
                date();                                          // every minute, so also at midnight
            }
        });
        date();
        launcher.registerCallback(changes, App.ui);
        load();
        if (getLastNonConfigurationInstance() instanceof Shown before) show(before);
    }

    /** For the home screen that takes the place of this one when the phone is turned on its side or gets dark: its apps are there at once. */
    @Override
    public Object onRetainNonConfigurationInstance() {
        return shown;
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (home) {
            Tunnel.ensure(this);
            card.resume();
            power();
            boolean drawn = docked != null;                      // (before that, nothing may keep it waiting)
            if (Phone.owner(this)) App.io.execute(() -> {
                if (!Address.lockedNow(this)) Phone.attempt("lock the internet", () -> Address.enforce(this));
                if (drawn) Phone.systemApps(this);
            });
            return;
        }
        if (isTaskRoot()) enter();                               // (otherwise the setup is open under this, perhaps with Android's screens for it)
        finish();
        overridePendingTransition(android.R.anim.fade_in, android.R.anim.fade_out);
    }

    private void enter() {
        LauncherActivityInfo door = Phone.door(this);
        try {
            if (door != null && Phone.behind(this, door) == Phone.Behind.READY) Phone.open(this, door);
            else startActivity(new Intent(this, SetupActivity.class));
        } catch (RuntimeException e) {
            App.note("open the new phone", e);
            startActivity(new Intent(this, SetupActivity.class));
        }
    }

    @Override
    protected void onPause() {
        if (home) card.pause();
        super.onPause();
    }

    @Override
    protected void onDestroy() {
        if (home) launcher.unregisterCallback(changes);
        super.onDestroy();
    }

    /** In Arabic, like the rest, on a device in any language. An Arabic device keeps its own digits. */
    private void date() {
        Locale l = Locale.getDefault().getLanguage().equals("ar") ? Locale.getDefault() : Locale.forLanguageTag("ar-u-nu-latn");
        text(R.id.date, new SimpleDateFormat("EEEE d MMMM", l).format(new Date()));
    }

    private void power() {
        boolean off = Phone.off(this);
        show(R.id.off, off);
        show(R.id.on, true);
        text(R.id.off_text, getString(R.string.power_is_off));
    }

    // ---------------------------------------------------------------- the apps

    private void load() {
        App.io.execute(() -> {
            if (Phone.owner(this)) Phone.settle(this);
            List<Item> l = new ArrayList<>();
            // (asked for by size, icons come without the briefcase Android puts on a work profile's apps)
            int size = getSystemService(ActivityManager.class).getLauncherLargeIconDensity();
            for (LauncherActivityInfo i : launcher.getActivityList(null, Process.myUserHandle())) {
                ApplicationInfo a = i.getApplicationInfo();
                if (a.packageName.equals(getPackageName())) continue;
                l.add(new Item(i.getComponentName(), i.getLabel().toString(), i.getIcon(size), (a.flags & ApplicationInfo.FLAG_SYSTEM) != 0));
            }
            Collator order = Collator.getInstance(new Locale("ar"));
            l.sort((x, y) -> order.compare(x.label, y.label));
            String browser = browser();
            App.ui.post(() -> show(new Shown(l, browser)));
        });
    }

    private String browser() {
        ResolveInfo r = getPackageManager().resolveActivity(new Intent(Intent.ACTION_VIEW, Uri.parse("https://example.com"))
                .addCategory(Intent.CATEGORY_BROWSABLE), PackageManager.MATCH_DEFAULT_ONLY);
        return r == null ? "" : r.activityInfo.packageName;
    }

    private void show(Shown all) {
        if (isDestroyed()) return;
        shown = all;
        String browser = all.browser;
        apps.clear();
        LinearLayout dock = findViewById(R.id.dock);
        boolean added = false;
        Item store = null, web = null;
        for (Item a : all.apps) {
            added |= !a.system;
            if (a.pkg().equals("com.android.vending")) store = a;
            else if (web == null && a.system && (a.pkg().equals(browser) || browser.equals("android") && a.pkg().equals("com.android.chrome"))) web = a;
            else apps.add(a);
        }
        if (docked == null) {
            Log.i("NewPhone", "open");
            if (Phone.owner(this)) App.io.execute(() -> Phone.systemApps(this));
        }
        String now = (store == null ? "" : store.pkg()) + " " + (web == null ? "" : web.pkg());
        if (!now.equals(docked)) {                               // (otherwise left alone: a finger may be on it)
            docked = now;
            dock.removeAllViews();
            if (store != null) dock(dock, store);
            if (web != null) dock(dock, web);
            dock(dock, R.drawable.dock_add, R.string.add_app, this::add);
            dock(dock, R.drawable.dock_settings, R.string.settings, () -> startActivity(new Intent(this, SettingsActivity.class)));
        }
        show(R.id.hint, !added);
        grid.notifyDataSetChanged();
    }

    private void dock(LinearLayout dock, Item a) {
        View v = dock(dock, 0, 0, null);
        ((ImageView) v).setImageDrawable(a.icon);
        v.setContentDescription(a.label);
        v.setOnClickListener(x -> open(a, v));
        v.setOnLongClickListener(x -> {
            menu(a, v);
            return true;
        });
    }

    private View dock(LinearLayout dock, int icon, int name, Runnable then) {
        ImageView v = new ImageView(this);
        if (icon != 0) v.setImageResource(icon);
        if (name != 0) v.setContentDescription(getString(name));
        if (then != null) v.setOnClickListener(x -> then.run());
        dock.addView(v, new LinearLayout.LayoutParams(0, dp(56), 1));
        return v;
    }

    private void open(Item a, View from) {
        try {
            launcher.startMainActivity(a.activity, Process.myUserHandle(), null,
                    android.app.ActivityOptions.makeClipRevealAnimation(from, 0, 0, from.getWidth(), from.getHeight()).toBundle());
        } catch (RuntimeException e) {
            App.note("open " + a.pkg(), e);
            say(R.string.app_not_opened);
        }
    }

    private void menu(Item a, View at) {
        PopupMenu m = new PopupMenu(new android.view.ContextThemeWrapper(this, R.style.Plain), at, Gravity.CENTER_HORIZONTAL);
        m.getMenu().add(0, 1, 0, R.string.app_info);
        if (!a.system || Phone.owner(this)) m.getMenu().add(0, 2, 1, R.string.app_remove);
        m.setOnMenuItemClickListener(i -> {
            if (i.getItemId() == 1) launcher.startAppDetailsActivity(a.activity, Process.myUserHandle(), null, null);
            else if (!a.system) startActivity(new Intent(Intent.ACTION_DELETE, Uri.fromParts("package", a.pkg(), null)));
            else ask(getString(R.string.app_remove_system, a.label), getString(R.string.app_remove_system_text), R.string.app_remove,
                        () -> App.io.execute(() -> Phone.attempt("remove " + a.pkg(),
                                () -> Phone.policy(this).setApplicationHidden(Phone.admin(this), a.pkg(), true))));
            return true;
        });
        m.show();
    }

    private final class Grid extends BaseAdapter {
        @Override
        public int getCount() {
            return apps.size();
        }

        @Override
        public Object getItem(int i) {
            return apps.get(i);
        }

        @Override
        public long getItemId(int i) {
            return i;
        }

        @Override
        public View getView(int i, View v, ViewGroup parent) {
            if (v == null) v = getLayoutInflater().inflate(R.layout.home_app, parent, false);
            v.<ImageView>findViewById(R.id.icon).setImageDrawable(apps.get(i).icon);
            v.<TextView>findViewById(R.id.label).setText(apps.get(i).label);
            return v;
        }
    }

    // ---------------------------------------------------------------- adding one

    private void add() {
        Dialog d = sheet(R.layout.add);
        Intent store = getPackageManager().getLaunchIntentForPackage("com.android.vending");
        boolean owner = Phone.owner(this);
        d.findViewById(R.id.store).setVisibility(store == null ? View.GONE : View.VISIBLE);
        d.findViewById(R.id.copy).setVisibility(owner ? View.VISIBLE : View.GONE);
        if (!owner) d.<TextView>findViewById(R.id.file_title).setText(R.string.add_file_here);      // (it is chosen in this phone)
        boolean locked = Address.source(this) == Address.Source.NONE && Address.locked(this);
        if (locked) d.<TextView>findViewById(R.id.store_text).setText(R.string.needs_address);
        d.findViewById(R.id.store).setOnClickListener(v -> {
            d.dismiss();
            startActivity(locked ? new Intent(this, AddressActivity.class) : store);
        });
        d.findViewById(R.id.copy).setOnClickListener(v -> {
            d.dismiss();
            if (!Bridge.send(this, new Intent(Bridge.PICK_APP))) say(R.string.main_phone_away);
        });
        d.findViewById(R.id.file).setOnClickListener(v -> {
            d.dismiss();
            Intent i = new Intent(Bridge.PICK_APK);
            if (!Bridge.send(this, i)) startActivity(i.setComponent(new ComponentName(this, PickFileActivity.class)));
        });
        d.show();
    }
}
