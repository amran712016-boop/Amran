package app.hatif.jadid;

import android.content.Intent;
import android.content.pm.ApplicationInfo;
import android.content.pm.LauncherActivityInfo;
import android.content.pm.LauncherApps;
import android.content.pm.ResolveInfo;
import android.graphics.drawable.Drawable;
import android.net.Uri;
import android.os.Bundle;
import android.os.Process;
import android.os.UserHandle;
import android.text.Editable;
import android.text.TextWatcher;
import android.view.View;
import android.view.ViewGroup;
import android.widget.BaseAdapter;
import android.widget.EditText;
import android.widget.ImageView;
import android.widget.ListView;
import android.widget.TextView;
import java.text.Collator;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;

/** In the main phone: its apps, each to be copied into the new phone. Only the app is copied, none of its data. */
public final class PickAppActivity extends Screen {
    private static final String RISEUP = "se.leap.riseupvpn", PROTON = "ch.protonvpn.android";

    private record Item(ApplicationInfo app, String label, Drawable icon) {}

    /** Only VPN apps are wanted, to give the new phone its address. */
    private boolean vpn;
    /** Those of them that Android can keep on. */
    private volatile Set<String> lasting = Set.of();

    private final List<Item> all = new ArrayList<>(), shown = new ArrayList<>();
    private Set<String> there = new HashSet<>();
    private final Rows rows = new Rows();

    @Override
    protected void onCreate(Bundle b) {
        super.onCreate(b);
        setContentView(R.layout.pick_app);
        tap(R.id.back, this::finish);
        vpn = getIntent().getBooleanExtra("vpn", false);
        if (vpn) text(R.id.title, getString(R.string.pick_vpn_title));
        show(R.id.search, !vpn);
        tap(R.id.riseup, () -> store(RISEUP));
        tap(R.id.proton, () -> store(PROTON));
        ListView list = findViewById(R.id.list);
        list.setAdapter(rows);
        this.<EditText>findViewById(R.id.search).addTextChangedListener(new TextWatcher() {
            @Override
            public void beforeTextChanged(CharSequence s, int a, int n, int m) {}

            @Override
            public void onTextChanged(CharSequence s, int a, int n, int m) {}

            @Override
            public void afterTextChanged(Editable s) {
                filter();
            }
        });
    }

    @Override
    protected void onResume() {
        super.onResume();
        App.io.execute(this::load);                              // again each time: one may have just been copied
    }

    private void store(String app) {
        for (String s : new String[]{"market://details?id=", "https://play.google.com/store/apps/details?id="}) {
            try {
                startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(s + app)));
                return;
            } catch (RuntimeException e) {
                App.note("open the store", e);
            }
        }
    }

    private void load() {
        LauncherApps launcher = getSystemService(LauncherApps.class);
        List<Item> l = new ArrayList<>();
        // (the main phone's settings are the new phone's too: a second copy would have no icon there)
        Set<String> seen = new HashSet<>(Set.of(getPackageName(), "com.android.settings")), have = new HashSet<>();
        Set<String> carriers = new HashSet<>(), good = new HashSet<>();
        for (ResolveInfo r : Address.apps(this)) {
            carriers.add(r.serviceInfo.packageName);
            if (Address.lasting(r)) good.add(r.serviceInfo.packageName);
        }
        lasting = good;
        for (LauncherActivityInfo i : launcher.getActivityList(null, Process.myUserHandle())) {
            if (vpn && !carriers.contains(i.getApplicationInfo().packageName)) continue;
            if (seen.add(i.getApplicationInfo().packageName)) {
                l.add(new Item(i.getApplicationInfo(), i.getApplicationInfo().loadLabel(getPackageManager()).toString(), i.getIcon(0)));
            }
        }
        Collator order = Collator.getInstance(new Locale("ar"));
        l.sort((x, y) -> order.compare(x.label, y.label));
        LauncherActivityInfo door = Phone.door(this);
        UserHandle other = door == null ? null : door.getUser();
        if (other != null) {
            for (LauncherActivityInfo i : launcher.getActivityList(null, other)) have.add(i.getApplicationInfo().packageName);
        }
        App.ui.post(() -> {
            all.clear();
            all.addAll(l);
            there = have;
            show(R.id.suggest, vpn && !carriers.contains(RISEUP) && !carriers.contains(PROTON));
            filter();
        });
    }

    private void filter() {
        String s = this.<EditText>findViewById(R.id.search).getText().toString().trim().toLowerCase(Locale.ROOT);
        shown.clear();
        for (Item i : all) if (i.label.toLowerCase(Locale.ROOT).contains(s) || i.app.packageName.contains(s)) shown.add(i);
        show(R.id.empty, shown.isEmpty() && !all.isEmpty());
        rows.notifyDataSetChanged();
    }

    private void copy(Item i) {
        List<String> files = new ArrayList<>(List.of(i.app.sourceDir));
        if (i.app.splitSourceDirs != null) files.addAll(List.of(i.app.splitSourceDirs));
        Intent send = new Intent(Bridge.INSTALL).putExtra("package", i.app.packageName).putExtra("label", i.label)
                .putExtra("system", (i.app.flags & ApplicationInfo.FLAG_SYSTEM) != 0)
                .putExtra("files", files.toArray(new String[0]));
        if (!Bridge.send(this, send)) say(R.string.new_phone_away);
    }

    private final class Rows extends BaseAdapter {
        @Override
        public int getCount() {
            return shown.size();
        }

        @Override
        public Object getItem(int i) {
            return shown.get(i);
        }

        @Override
        public long getItemId(int i) {
            return i;
        }

        @Override
        public View getView(int at, View v, ViewGroup parent) {
            if (v == null) v = getLayoutInflater().inflate(R.layout.pick_app_item, parent, false);
            Item i = shown.get(at);
            boolean has = there.contains(i.app.packageName), useless = vpn && !lasting.contains(i.app.packageName);
            v.<ImageView>findViewById(R.id.icon).setImageDrawable(i.icon);
            v.<TextView>findViewById(R.id.label).setText(i.label);
            TextView copy = v.findViewById(R.id.copy);
            copy.setText(useless ? R.string.pick_useless : has ? R.string.pick_there : R.string.pick_copy);
            copy.setEnabled(!has && !useless);
            copy.setAlpha(has || useless ? 0.5f : 1);
            copy.setOnClickListener(x -> copy(i));
            return v;
        }
    }
}
