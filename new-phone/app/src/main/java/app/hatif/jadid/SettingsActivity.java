package app.hatif.jadid;

import android.app.admin.DevicePolicyManager;
import android.content.Intent;
import android.os.Bundle;
import android.widget.Switch;
import java.util.function.Consumer;
import java.util.function.Supplier;

/** In the new phone: what it keeps from the main one, its lock, and its end. */
public final class SettingsActivity extends Screen {
    @Override
    protected void onCreate(Bundle b) {
        super.onCreate(b);
        setContentView(R.layout.settings);
        boolean owner = Phone.owner(this);
        tap(R.id.back, this::finish);
        tap(R.id.address_row, () -> startActivity(new Intent(this, AddressActivity.class)));
        for (int id : new int[]{R.id.power, R.id.share, R.id.place, R.id.lock, R.id.delete}) show(id, owner);
        if (owner) {
            toggle(R.id.share, R.id.share_switch, () -> Phone.sharing(this), on -> Phone.setSharing(this, on));
            toggle(R.id.place, R.id.place_switch, () -> Phone.locationOff(this), on -> Phone.setLocationOff(this, on));
            tap(R.id.power, this::off);
            tap(R.id.lock, () -> startActivity(new Intent(DevicePolicyManager.ACTION_SET_NEW_PASSWORD)));
            tap(R.id.delete, () -> ask(getString(R.string.delete_ask), getString(R.string.delete_ask_text), R.string.delete_button,
                    () -> tell(() -> Phone.delete(this), () -> {})));
        }
        tap(R.id.details, this::copyDetails);
        text(R.id.details_text, getString(R.string.version, BuildConfig.VERSION_NAME));
    }

    @Override
    protected void onResume() {
        super.onResume();
        text(R.id.address_row_text, switch (Address.source(this)) {
            case NONE -> getString(AddressCard.locked(this));
            case SIM -> getString(R.string.via_sim);
            case SERVER -> getString(R.string.via_server, Address.detail(this));
            case APP -> getString(R.string.via_server, new AddressCard(this).name(Address.detail(this)));
        });
    }

    private void off() {
        findViewById(R.id.power).setEnabled(false);
        App.io.execute(() -> {
            try {
                Phone.power(this, false);
            } catch (Exception e) {
                App.note("switch off", e);
            }
            App.ui.post(this::finish);                           // the home screen shows that it is off
        });
    }

    private void toggle(int row, int id, Supplier<Boolean> is, Consumer<Boolean> set) {
        Switch s = findViewById(id);
        s.setChecked(is.get());
        tap(row, () -> {
            boolean on = !s.isChecked();
            s.setChecked(on);
            findViewById(row).setEnabled(false);
            tell(() -> set.accept(on), () -> {
                s.setChecked(is.get());                          // as it really is now
                findViewById(row).setEnabled(true);
            });
        });
    }

    /** Tells Android what the user wants. It may refuse, and on a busy device it may take its time. */
    private void tell(Runnable wish, Runnable then) {
        App.io.execute(() -> {
            try {
                wish.run();
            } catch (RuntimeException e) {
                App.note("setting", e);
                App.ui.post(() -> say(R.string.choice_failed));
            }
            App.ui.post(then);
        });
    }
}
