package app.hatif.jadid;

import android.annotation.SuppressLint;
import android.content.ComponentName;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.content.pm.ResolveInfo;
import android.net.Uri;
import android.net.VpnService;
import android.os.Bundle;
import android.os.PowerManager;
import android.provider.Settings;
import android.telephony.TelephonyManager;
import android.view.View;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.TextView;
import java.io.IOException;

/** In the new phone: its address, and where it comes from. */
public final class AddressActivity extends Screen {
    private static final int CONSENT = 1;
    private AddressCard card;
    private Address.Source wanted;
    private String wantedDetail;
    private final Runnable changed = this::show;

    @Override
    protected void onCreate(Bundle b) {
        super.onCreate(b);
        setContentView(R.layout.address);
        findViewById(R.id.panel).setBackground(new Wallpaper(dp(24)));
        findViewById(R.id.address).setBackground(null);
        card = new AddressCard(this);
        boolean owner = Phone.owner(this);
        tap(R.id.back, this::finish);
        tap(R.id.sim, this::sim);
        tap(R.id.server, () -> {
            if (Address.source(this) == Address.Source.SERVER) return;
            if (Servers.names(this).isEmpty()) addServer();
            else choose(Address.Source.SERVER, Servers.names(this).get(0));
        });
        tap(R.id.server_add, this::addServer);
        tap(R.id.vpn_add, () -> {
            if (!Bridge.send(this, new Intent(Bridge.PICK_APP).putExtra("vpn", true))) say(R.string.main_phone_away);
        });
        tap(R.id.vpn, () -> {
            if (Address.source(this) == Address.Source.APP) return;
            if (Address.apps(this).isEmpty()) findViewById(R.id.vpn_add).performClick();
            else choose(Address.apps(this).get(0));
        });
        tap(R.id.sim_settings, () -> {
            for (String s : new String[]{Settings.ACTION_NETWORK_OPERATOR_SETTINGS, Settings.ACTION_WIRELESS_SETTINGS}) {
                try {
                    startActivity(new Intent(s));                // Android shows the main phone's: the SIM is there
                    return;
                } catch (RuntimeException e) {
                    App.note("open " + s, e);
                }
            }
        });
        tap(R.id.battery_allow, this::stayOn);
        // Only the owner of a phone may put another app in charge of its connection. Elsewhere the user does.
        ((View) findViewById(R.id.vpn).getParent()).setVisibility(owner ? View.VISIBLE : View.GONE);
        show(R.id.vpn_settings, !owner);
        tap(R.id.vpn_settings, () -> startActivity(new Intent(Settings.ACTION_VPN_SETTINGS)));
        if (b == null) take(getIntent());
    }

    @Override
    protected void onNewIntent(Intent i) {
        super.onNewIntent(i);
        take(i);
    }

    @Override
    protected void onResume() {
        super.onResume();
        Tunnel.ensure(this);
        card.resume();
        Tunnel.watch(changed);
        show();
    }

    @Override
    protected void onPause() {
        Tunnel.unwatch(changed);
        card.pause();
        super.onPause();
    }

    // ---------------------------------------------------------------- the three sources

    private void show() {
        Address.Source s = Address.source(this);
        String detail = Address.detail(this);
        findViewById(R.id.sim_mark).setActivated(s == Address.Source.SIM);
        findViewById(R.id.server_mark).setActivated(s == Address.Source.SERVER);
        findViewById(R.id.vpn_mark).setActivated(s == Address.Source.APP);
        show(R.id.battery, (s == Address.Source.SIM || s == Address.Source.SERVER) && Tunnel.state == Tunnel.State.ON
                && !getSystemService(PowerManager.class).isIgnoringBatteryOptimizations(getPackageName()));
        show(R.id.sim_settings, s == Address.Source.SIM && Tunnel.state == Tunnel.State.WAITING);
        text(R.id.promise, getString(Address.locked(this) ? R.string.promise
                : Phone.owner(this) ? R.string.promise_unlocked : R.string.promise_not_owner));
        text(R.id.sim_text, getString(s == Address.Source.SIM && Tunnel.state == Tunnel.State.ON
                ? R.string.source_sim_another : R.string.source_sim_text));
        // (the app itself may reach the internet before it is connected, the browser may not)
        text(R.id.vpn_text, getString(s != Address.Source.APP ? R.string.source_app_text
                : Address.locked(this) && !card.connected() ? R.string.source_app_sign_in : R.string.source_app_another));

        LinearLayout servers = findViewById(R.id.server_list);
        servers.removeAllViews();
        for (String name : Servers.names(this)) {
            boolean used = s == Address.Source.SERVER && name.equals(detail);
            View v = item(servers, name, used, () -> choose(Address.Source.SERVER, name));
            v.<ImageView>findViewById(R.id.icon).setVisibility(View.GONE);
            v.findViewById(R.id.remove).setOnClickListener(x -> ask(getString(R.string.server_remove, name), null, R.string.app_remove, () -> {
                Servers.remove(this, name);
                if (used) choose(Address.Source.NONE, "");
                else show();
            }));
        }
        LinearLayout apps = findViewById(R.id.vpn_list);
        apps.removeAllViews();
        for (ResolveInfo r : Address.apps(this)) {
            boolean used = s == Address.Source.APP && r.serviceInfo.packageName.equals(detail);
            String name = r.serviceInfo.applicationInfo.loadLabel(getPackageManager()).toString();
            View v = item(apps, used ? getString(R.string.vpn_open_button, name) : name, used, () -> {
                if (used) openApp(r.serviceInfo.packageName);
                else choose(r);
            });
            v.<ImageView>findViewById(R.id.icon).setImageDrawable(r.serviceInfo.applicationInfo.loadUnbadgedIcon(getPackageManager()));
            v.findViewById(R.id.remove).setVisibility(View.GONE);
        }
    }

    private View item(LinearLayout list, String name, boolean used, Runnable then) {
        View v = getLayoutInflater().inflate(R.layout.address_item, list, false);
        v.<TextView>findViewById(R.id.name).setText(name);
        v.findViewById(R.id.mark).setVisibility(used ? View.VISIBLE : View.INVISIBLE);
        v.setOnClickListener(x -> then.run());
        list.addView(v);
        return v;
    }

    private void sim() {
        TelephonyManager t = getSystemService(TelephonyManager.class);
        if (t == null || !getPackageManager().hasSystemFeature(PackageManager.FEATURE_TELEPHONY)
                || t.getSimState() == TelephonyManager.SIM_STATE_ABSENT) {
            say(R.string.source_sim_missing);
            return;
        }
        try {
            if (!t.isDataEnabled()) say(R.string.source_sim_off);    // chosen all the same: it connects when turned on
        } catch (SecurityException e) {
            App.note("ask whether the SIM's data is on", e);
        }
        choose(Address.Source.SIM, "");
    }

    /** Android asks the user, once. An app without this is not started again after it was ended, before Keeper looks. */
    @SuppressLint("BatteryLife")
    private void stayOn() {
        for (Intent i : new Intent[]{
                new Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.fromParts("package", getPackageName(), null)),
                new Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS)}) {
            try {
                startActivity(i);
                return;
            } catch (RuntimeException e) {
                App.note("open " + i.getAction(), e);
            }
        }
    }

    private void choose(ResolveInfo app) {
        String name = app.serviceInfo.applicationInfo.loadLabel(getPackageManager()).toString();
        if (!Address.lasting(app)) {
            say(getString(R.string.vpn_unsupported, name));
            return;
        }
        String p = app.serviceInfo.packageName;
        choose(Address.Source.APP, p, () -> {
            if (Address.source(this) == Address.Source.APP && Address.detail(this).equals(p)) openApp(p);
        });
    }

    private void openApp(String p) {
        Intent i = getPackageManager().getLaunchIntentForPackage(p);
        if (i != null) startActivity(i);
    }

    private void choose(Address.Source s, String detail) {
        choose(s, detail, () -> {});
    }

    private void choose(Address.Source s, String detail, Runnable then) {
        // In a phone we do not own, Android asks the user once whether this app may carry the traffic.
        Intent consent = s == Address.Source.NONE || Phone.owner(this) ? null : VpnService.prepare(this);
        if (consent != null) {
            wanted = s;
            wantedDetail = detail;
            startActivityForResult(consent, CONSENT);
            return;
        }
        App.io.execute(() -> {
            try {
                Address.choose(this, s, detail);
            } catch (Exception e) {
                App.note("choose " + s + " " + detail, e);
                App.ui.post(() -> say(R.string.choice_failed));
            }
            App.ui.post(() -> {
                if (!isDestroyed()) then.run();
            });
        });
    }

    @Override
    protected void onActivityResult(int request, int result, Intent data) {
        if (request == CONSENT && result == RESULT_OK && wanted != null) choose(wanted, wantedDetail);
    }

    // ---------------------------------------------------------------- a new server

    private void addServer() {
        Intent i = new Intent(Bridge.PICK_SERVER);
        if (!Bridge.send(this, i)) startActivity(i.setComponent(new ComponentName(this, PickFileActivity.class)));
    }

    private void take(Intent i) {
        for (ResolveInfo r : Address.apps(this)) {
            if (r.serviceInfo.packageName.equals(i.getStringExtra("vpn"))) choose(r);
        }
        i.removeExtra("vpn");
        if (!Bridge.SERVER.equals(i.getAction()) || i.getStringExtra("text") == null) return;
        try {
            choose(Address.Source.SERVER, Servers.add(this, i.getStringExtra("name"), i.getStringExtra("text")));
        } catch (WgConfig.Bad e) {
            say(e.getMessage());
        } catch (IOException e) {
            App.note("keep a server", e);
            say(R.string.file_unreadable);
        }
        i.setAction(null);
    }
}
