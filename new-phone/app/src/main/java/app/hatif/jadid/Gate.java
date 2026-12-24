package app.hatif.jadid;

import android.app.Activity;
import android.app.AppComponentFactory;
import android.content.Intent;

/**
 * Has {@link EarlyActivity} stand in for any screen that Android opens before it has opened this phone's storage. That
 * happens to a new phone with a PIN of its own: on a busy device, Android does not wait for the one before it does the other.
 * And {@link BrokenActivity} in a new phone that can never work.
 */
public final class Gate extends AppComponentFactory {
    @Override
    public Activity instantiateActivity(ClassLoader l, String name, Intent i)
            throws InstantiationException, IllegalAccessException, ClassNotFoundException {
        return !App.readable() ? new EarlyActivity() : App.broken() ? new BrokenActivity() : super.instantiateActivity(l, name, i);
    }
}
