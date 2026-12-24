package app.hatif.jadid;

import android.content.res.ColorStateList;
import android.net.ConnectivityManager;
import android.net.LinkProperties;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.NetworkRequest;
import android.os.SystemClock;
import android.view.View;
import android.widget.TextView;

/**
 * The card on the home screen and on top of the address screen: the address the internet sees for the apps of this
 * phone, beside the modem's. Both are asked of the internet, so the card shows what is, not what should be.
 */
final class AddressCard {
    private static final int GOOD = 0xFF7BE0AE, BUSY = 0xFFF5C77E, BAD = 0xFFF5A08E;
    /** How long an answer counts. An app may have been told to use another server since. */
    private static final long FRESH = 60_000, FRESH_OF_AN_APP = 10_000, NO_ANSWER = 5_000;
    // Kept between screens, so that going back and forth asks nothing again.
    private static volatile Lookup.Answer ours, modem;
    private static volatile boolean modemIsSim;
    private static volatile long asked;
    private static volatile String askedFor = "";

    private final Screen screen;
    private final ConnectivityManager networks;
    private final Runnable changed = this::show;
    private ConnectivityManager.NetworkCallback watching;
    private boolean asking;

    AddressCard(Screen s) {
        screen = s;
        networks = s.getSystemService(ConnectivityManager.class);
    }

    void resume() {
        Tunnel.watch(changed);
        // Another app's VPN says nothing to us. Its network does.
        watching = new ConnectivityManager.NetworkCallback() {
            @Override
            public void onAvailable(Network n) {
                App.ui.post(changed);
            }

            @Override
            public void onLost(Network n) {
                App.ui.post(changed);
            }

            @Override
            public void onLinkPropertiesChanged(Network n, LinkProperties p) {
                App.ui.post(changed);
            }
        };
        networks.registerNetworkCallback(new NetworkRequest.Builder()
                .removeCapability(NetworkCapabilities.NET_CAPABILITY_NOT_VPN).build(), watching);
        show();
    }

    void pause() {
        App.ui.removeCallbacks(changed);
        Tunnel.unwatch(changed);
        networks.unregisterNetworkCallback(watching);
        watching = null;
    }

    boolean connected() {
        return switch (Address.source(screen)) {
            case NONE -> false;
            case SIM, SERVER -> !Address.changing() && Tunnel.state == Tunnel.State.ON;
            case APP -> !Address.changing() && Lookup.ofApps(networks) != null;
        };
    }

    private void show() {
        if (screen.isDestroyed()) return;
        Address.Source s = Address.source(screen);
        boolean none = s == Address.Source.NONE, on = connected();
        String now = s + Address.detail(screen) + Lookup.ofApps(networks) + Lookup.ofModem(networks) + Tunnel.times;
        // Before a source is chosen there is only the modem's to know: the one this phone is not to have.
        long fresh = (none ? modem : ours) == null ? NO_ANSWER : s == Address.Source.APP ? FRESH_OF_AN_APP : FRESH;
        if ((on || none && !Phone.off(screen)) && !asking && (!now.equals(askedFor) || SystemClock.elapsedRealtime() - asked > fresh)) ask(now, s);
        Lookup.Answer a = on && now.equals(askedFor) ? ours : null, m = now.equals(askedFor) ? modem : null;
        boolean same = a != null && m != null && a.ip().equals(m.ip());

        TextView ip = screen.findViewById(R.id.ip);
        color(on ? same ? BUSY : GOOD : none ? BAD : BUSY);
        screen.text(R.id.label, screen.getString(R.string.address_here));
        ip.setTextDirection(a == null ? View.TEXT_DIRECTION_RTL : View.TEXT_DIRECTION_LTR);
        ip.setText(a != null ? a.ip() : screen.getString(none ? locked(screen) : !on ? R.string.address_connecting
                : asking ? R.string.address_checking : R.string.address_unknown));
        ip.setContentDescription(null);
        screen.text(R.id.about, about(s, none, on, a, same));
        screen.show(R.id.about, screen.<TextView>findViewById(R.id.about).length() > 0);
        screen.show(R.id.choose, none && !(screen instanceof AddressActivity));
        screen.show(R.id.modem_row, m != null && (none || a != null));
        screen.text(R.id.verdict, a == null || m == null ? "" : screen.getString(same ? R.string.address_same : R.string.address_other));
        if (m != null) screen.text(R.id.modem, m.ip());
    }

    /** What there is before a source has been chosen. Only the owner of a phone can lock its internet. */
    static int locked(Screen s) {
        return Address.locked(s) ? R.string.address_locked : R.string.address_unlocked;
    }

    private void color(int c) {
        screen.findViewById(R.id.dot).setBackgroundTintList(ColorStateList.valueOf(c));
        screen.<TextView>findViewById(R.id.verdict).setTextColor(c);
    }

    private String about(Address.Source s, boolean none, boolean on, Lookup.Answer a, boolean same) {
        if (none) return screen.getString(Address.locked(screen) ? R.string.address_locked_text : R.string.address_unlocked_text);
        if (same && s == Address.Source.SIM) return screen.getString(modemIsSim ? R.string.address_same_text : R.string.address_same_shared);
        // (some VPN apps only block advertisements, and a server may be behind that very modem)
        if (same) return screen.getString(R.string.address_same_source, s == Address.Source.APP ? name(Address.detail(screen)) : Address.detail(screen));
        String via = via(s);
        // Connected, and yet no answer: with a SIM that is nearly always the balance.
        if (on && a == null && !asking && s == Address.Source.SIM) return screen.getString(R.string.sim_no_internet);
        if (on) return a == null || a.country().isEmpty() ? via : a.countryName() + " · " + via;
        if (s == Address.Source.APP && !Address.changing()) return screen.getString(R.string.vpn_open, name(Address.detail(screen)));
        return Tunnel.note.isEmpty() ? via : Tunnel.note;
    }

    private String via(Address.Source s) {
        return s == Address.Source.SIM ? screen.getString(R.string.via_sim)
                : screen.getString(R.string.via_server, s == Address.Source.APP ? name(Address.detail(screen)) : Address.detail(screen));
    }

    String name(String app) {
        try {
            return screen.getPackageManager().getApplicationInfo(app, 0).loadLabel(screen.getPackageManager()).toString();
        } catch (android.content.pm.PackageManager.NameNotFoundException e) {
            return app;
        }
    }

    private void ask(String what, Address.Source s) {
        asking = true;
        boolean none = s == Address.Source.NONE;
        App.io.execute(() -> {
            Network its = s == Address.Source.APP ? Lookup.ofApps(networks) : null, there = Lookup.ofModem(networks);
            Lookup.Answer a = none ? null : s != Address.Source.APP ? Lookup.ask(Tunnel::fetch) : its == null ? null : Lookup.ask(its);
            Lookup.Answer m = Modem.ask(screen, there, s != Address.Source.APP);
            boolean sim = Lookup.isSim(networks, there);
            App.ui.post(() -> {
                ours = a;
                modem = m;
                modemIsSim = sim;
                askedFor = what;
                asked = SystemClock.elapsedRealtime();
                asking = false;
                show();
                if (s == Address.Source.APP && a == null) App.io.execute(() -> {
                    Address.cure(screen);
                    App.ui.post(changed);
                });
                if ((none ? m : a) == null && watching != null) App.ui.postDelayed(changed, NO_ANSWER + 1_000);
            });
        });
    }
}
