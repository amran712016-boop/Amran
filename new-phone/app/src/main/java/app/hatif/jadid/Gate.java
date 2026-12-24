package app.hatif.jadid;

import android.app.Activity;
import android.app.AppComponentFactory;
import android.content.Intent;

/**
 * Has {@link EarlyActivity} stand in for any screen that Android opens before it has opened this phone's storage. That
 * happens to a new phone with a PIN of its own: on a busy device, Android does not wait for the one before it does the other.
 */
public final class Gate extends AppComponentFactory {
    @Override
    public Activity instantiateActivity(ClassLoader l, String name, Intent i)
            throws InstantiationException, IllegalAccessException, ClassNotFoundException {
        return App.readable() ? super.instantiateActivity(l, name, i) : new EarlyActivity();
    }
}
