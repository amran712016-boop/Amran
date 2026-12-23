package app.jihaz.thani

import android.app.admin.DeviceAdminReceiver
import android.content.Context
import android.content.Intent

/** Android calls this inside the new space as soon as it has been created. */
class AdminReceiver : DeviceAdminReceiver() {
    override fun onProfileProvisioningComplete(c: Context, i: Intent) {
        Space.prefs(c).edit().putBoolean("provisioned", true).commit()
        Space.finish(c)
    }
}
