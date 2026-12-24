package app.jihaz.thani

import android.app.admin.DevicePolicyManager
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.SharedPreferences
import android.content.pm.ApplicationInfo
import android.content.pm.CrossProfileApps
import android.net.Uri
import android.os.Build
import android.os.Process
import android.os.UserHandle
import android.os.UserManager
import android.provider.MediaStore
import android.provider.Settings

/** The isolated space itself: an Android managed profile that this app owns, or one it was put into. */
object Space {
    const val COPY = "app.jihaz.thani.COPY"

    /** Why Android would not make a new space, as far as an ordinary app can tell. */
    enum class Refusal { NEVER, KNOX, DUAL, FOLDER, WORK, RULE, DEVELOPER, UNKNOWN }

    /** What kind of space an id belongs to. */
    enum class Kind { OURS, DUAL, FOLDER }

    /** A space on this phone in which this app is installed too. */
    data class Seen(val handle: UserHandle, val id: Int, val kind: Kind)

    private val DUAL = setOf(95, 128, 998, 999)

    fun kind(id: Int) = when (id) {
        in DUAL -> Kind.DUAL
        in 150..159 -> Kind.FOLDER
        else -> Kind.OURS
    }

    fun prefs(c: Context): SharedPreferences = c.getSharedPreferences("s", Context.MODE_PRIVATE)

    fun dpm(c: Context): DevicePolicyManager = c.getSystemService(DevicePolicyManager::class.java)

    fun admin(c: Context) = ComponentName(c, AdminReceiver::class.java)

    /** The number Android gives the user this copy of the app runs for. The phone itself is 0. */
    val user: Int get() = Process.myUid() / 100000

    /** True when this app created the space it runs in, and so may manage it. */
    fun owner(c: Context): Boolean = runCatching { dpm(c).isProfileOwnerApp(c.packageName) }.getOrDefault(false)

    /** True in a space the phone keeps apart: the one we made, or one the phone already had. */
    fun inside(c: Context): Boolean {
        if (owner(c)) return true
        if (user == 0) return false
        return Build.VERSION.SDK_INT < 30 || c.getSystemService(UserManager::class.java).isProfile
    }

    /** Set-up is counted by version, so a space made by an older one gets what is new. */
    private const val SET = 2

    fun ready(c: Context) = !owner(c) || prefs(c).getInt("set", 0) >= SET

    /** The other spaces this app can open, seen from the phone. */
    fun seen(c: Context): List<Seen> = runCatching {
        c.getSystemService(CrossProfileApps::class.java).targetUserProfiles.map { Seen(it, it.hashCode(), kind(it.hashCode())) }
    }.getOrDefault(emptyList())

    /** Every other space that shares this phone with us, by the number Android gives each one. */
    fun others(c: Context): List<Int> = runCatching {
        c.getSystemService(UserManager::class.java).userProfiles.filter { it != Process.myUserHandle() }.map { it.hashCode() }
    }.getOrDefault(emptyList())

    fun allowed(c: Context): Boolean =
        runCatching { dpm(c).isProvisioningAllowed(DevicePolicyManager.ACTION_PROVISION_MANAGED_PROFILE) }.getOrDefault(false)

    fun refusal(c: Context): Refusal {
        val pm = c.packageManager
        if (!pm.hasSystemFeature("android.software.managed_users") || !pm.hasSystemFeature("android.software.device_admin")) return Refusal.NEVER
        if (knox() == true) return Refusal.KNOX
        others(c).firstOrNull()?.let {
            return when (kind(it)) {
                Kind.DUAL -> Refusal.DUAL
                Kind.FOLDER -> Refusal.FOLDER
                Kind.OURS -> Refusal.WORK
            }
        }
        if (c.getSystemService(UserManager::class.java).hasUserRestriction(UserManager.DISALLOW_ADD_MANAGED_PROFILE)) return Refusal.RULE
        if (Build.VERSION.SDK_INT >= 33 && !developer(c)) return Refusal.DEVELOPER
        return Refusal.UNKNOWN
    }

    val samsung: Boolean get() = Build.MANUFACTURER.equals("samsung", true)

    /** Samsung burns this mark when the phone's system was ever replaced. Null when the phone does not say. */
    fun knox(): Boolean? = mark

    private val mark: Boolean? by lazy {
        if (!samsung) null else when (prop("ro.boot.warranty_bit").ifEmpty { prop("ro.warranty_bit") }) {
            "1" -> true
            "0" -> false
            else -> null
        }
    }

    fun prop(name: String): String = runCatching {
        ProcessBuilder("getprop", name).start().inputStream.bufferedReader().use { it.readText().trim() }
    }.getOrDefault("")

    fun developer(c: Context) = Settings.Global.getInt(c.contentResolver, Settings.Global.DEVELOPMENT_SETTINGS_ENABLED, 0) != 0

    private const val FOLDER = "com.samsung.knox.securefolder"

    /** Samsung's own locked folder: whether this phone has it, and the way in once it has been set up. */
    fun hasFolder(c: Context) = samsung && runCatching { c.packageManager.getPackageInfo(FOLDER, 0) }.isSuccess

    fun folder(c: Context): Intent? = c.packageManager.getLaunchIntentForPackage(FOLDER)

    /** Apps of the phone itself that should go out through the second address. */
    fun picks(c: Context): Set<String> =
        (prefs(c).getString("picks", "") ?: "").split(',').filter { it.isNotEmpty() }.toSet()

    fun picks(c: Context, set: Set<String>) = prefs(c).edit().putString("picks", set.joinToString(",")).apply()

    /** With the guard on, Android itself keeps the second device off the internet unless our link carries it. */
    fun guard(c: Context, on: Boolean): Boolean = try {
        dpm(c).setAlwaysOnVpnPackage(admin(c), if (on) c.packageName else null, on)
        prefs(c).edit().putBoolean("guard", on).apply()
        true
    } catch (e: Throwable) {
        Crash.note(c, "guard $on", e)
        false
    }

    fun guarded(c: Context) = prefs(c).getBoolean("guard", false) &&
        runCatching { dpm(c).getAlwaysOnVpnPackage(admin(c)) == c.packageName }.getOrDefault(false)

    /** First-time set-up, run inside the new space. Safe to repeat. */
    fun finish(c: Context) {
        val d = dpm(c)
        val a = admin(c)
        fun step(name: String, what: () -> Unit) {
            try {
                what()
            } catch (e: Throwable) {
                Crash.note(c, "set-up: $name", e)
            }
        }
        step("name") { d.setProfileName(a, "جهازي الثاني") }
        step("owner name") { d.setOrganizationName(a, "جهازي الثاني") }
        step("enable") { d.setProfileEnabled(a) }
        for (r in listOf(
            UserManager.DISALLOW_INSTALL_APPS, UserManager.DISALLOW_INSTALL_UNKNOWN_SOURCES, UserManager.DISALLOW_UNINSTALL_APPS,
            UserManager.DISALLOW_APPS_CONTROL, UserManager.DISALLOW_MODIFY_ACCOUNTS, UserManager.DISALLOW_CONFIG_VPN,
            UserManager.DISALLOW_CONFIG_LOCATION, UserManager.DISALLOW_SHARE_INTO_MANAGED_PROFILE,
        )) step(r) { d.clearUserRestriction(a, r) }
        // Copies travel one way, from the phone inwards; shared files travel both ways.
        step("clean ways") { d.clearCrossProfileIntentFilters(a) }
        step("copy way") {
            d.addCrossProfileIntentFilter(a, IntentFilter(COPY).apply { addCategory(Intent.CATEGORY_DEFAULT) }, DevicePolicyManager.FLAG_MANAGED_CAN_ACCESS_PARENT)
        }
        step("share way") {
            val f = IntentFilter(Intent.ACTION_SEND)
            f.addAction(Intent.ACTION_SEND_MULTIPLE)
            f.addCategory(Intent.CATEGORY_DEFAULT)
            f.addDataType("*/*")
            d.addCrossProfileIntentFilter(a, f, DevicePolicyManager.FLAG_PARENT_CAN_ACCESS_MANAGED or DevicePolicyManager.FLAG_MANAGED_CAN_ACCESS_PARENT)
        }
        step("contacts apart") {
            d.setCrossProfileCallerIdDisabled(a, true)
            d.setCrossProfileContactsSearchDisabled(a, true)
        }
        essentials(c, d, a)
        val first = prefs(c).getInt("set", 0) == 0 && !prefs(c).getBoolean("ready", false)
        if (first && !prefs(c).getBoolean("provisioned", false)) step("tidy") { tidy(c, d, a) }
        if (Link.mode(c) != Link.SAME) guard(c, true)
        prefs(c).edit().putInt("set", SET).apply()
    }

    private val KEEP = listOf(
        "com.android.vending", "com.google.android.gms", "com.google.android.gsf", "com.android.chrome",
        "com.google.android.documentsui", "com.android.documentsui", "com.android.providers.downloads",
        "com.android.providers.downloads.ui", "com.google.android.contacts", "com.android.contacts",
        "com.sec.android.app.sbrowser", "com.sec.android.app.samsungapps", "com.sec.android.app.myfiles",
        "com.samsung.android.app.contacts", "com.sec.android.gallery3d", "com.sec.android.app.camera",
        "com.huawei.appmarket", "com.xiaomi.mipicks",
    )

    /** Switches on the store, a browser, the file picker and the camera in the new space. */
    private fun essentials(c: Context, d: DevicePolicyManager, a: ComponentName) {
        for (p in KEEP) runCatching { d.enableSystemApp(a, p) }            // this phone may not have it
        val web = Intent(Intent.ACTION_VIEW, Uri.parse("https://example.com")).addCategory(Intent.CATEGORY_BROWSABLE)
        val pick = Intent(Intent.ACTION_OPEN_DOCUMENT).setType("*/*").addCategory(Intent.CATEGORY_OPENABLE)
        for (i in listOf(web, pick, Intent(MediaStore.ACTION_IMAGE_CAPTURE))) runCatching { d.enableSystemApp(a, i) }
    }

    /**
     * A space made through the command line starts with every app of the phone's maker in it.
     * Put away the ones nobody asked for, so it starts like a new device; each can be brought back.
     */
    private fun tidy(c: Context, d: DevicePolicyManager, a: ComponentName) {
        val pm = c.packageManager
        val stay = KEEP.toMutableSet().apply { add(c.packageName) }
        val web = Intent(Intent.ACTION_VIEW, Uri.parse("https://example.com")).addCategory(Intent.CATEGORY_BROWSABLE)
        for (i in listOf(web, Intent(MediaStore.ACTION_IMAGE_CAPTURE)))
            pm.queryIntentActivities(i, 0).forEach { stay.add(it.activityInfo.packageName) }
        pm.queryIntentActivities(Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER), 0)
            .map { it.activityInfo.applicationInfo }
            .distinctBy { it.packageName }
            .filter { it.flags and ApplicationInfo.FLAG_SYSTEM != 0 && it.packageName !in stay && "settings" !in it.packageName }
            .forEach { runCatching { d.setApplicationHidden(a, it.packageName, true) } }
    }

    /** Erases the whole space with everything in it. */
    fun wipe(c: Context) = dpm(c).wipeData(0)
}
