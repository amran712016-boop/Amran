package app.hatif.jadid;

import android.app.admin.DeviceAdminService;

/**
 * Android itself starts this in the new phone as soon as that exists, again each time the new phone starts, and keeps it
 * running, without anybody having to open the new phone. So one whose creation was cut short is still finished, and the
 * lock is put right soon where Android forgets it. {@link App} does the work, as whenever this process starts.
 */
public final class Resident extends DeviceAdminService {}
