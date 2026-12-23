package app.jihaz.thani

import android.app.Activity
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.pm.ApplicationInfo
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Parcelable
import android.provider.Settings
import android.util.LruCache
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.core.graphics.drawable.toBitmap
import java.text.Collator
import java.util.Locale

data class AppItem(val pkg: String, val label: String, val system: Boolean, val hidden: Boolean = false)

/** The apps on this side: the phone's own, or the second device's. */
object Apps {
    private val icons = LruCache<String, ImageBitmap>(260)
    private val order: Comparator<AppItem> = run {
        val c = Collator.getInstance(Locale("ar"))
        compareBy<AppItem> { it.system }.thenComparator { a, b -> c.compare(a.label, b.label) }
    }

    fun list(c: Context): List<AppItem> {
        val pm = c.packageManager
        return pm.queryIntentActivities(Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER), 0)
            .distinctBy { it.activityInfo.packageName }
            .filter { it.activityInfo.packageName != c.packageName }
            .map { AppItem(it.activityInfo.packageName, it.loadLabel(pm).toString(), system(it.activityInfo.applicationInfo)) }
            .sortedWith(order)
    }

    /** Apps the second device has put away: frozen by the person, or never brought out. */
    fun hidden(c: Context): List<AppItem> {
        if (!Space.owner(c)) return emptyList()
        val pm = c.packageManager
        val d = Space.dpm(c)
        val a = Space.admin(c)
        return pm.getInstalledApplications(PackageManager.MATCH_UNINSTALLED_PACKAGES)
            .filter { runCatching { d.isApplicationHidden(a, it.packageName) }.getOrDefault(false) }
            .map { AppItem(it.packageName, it.loadLabel(pm).toString(), system(it), true) }
            .sortedWith(order)
    }

    private fun system(i: ApplicationInfo?) = i != null && i.flags and ApplicationInfo.FLAG_SYSTEM != 0

    fun cached(pkg: String): ImageBitmap? = icons.get(pkg)

    fun icon(c: Context, pkg: String): ImageBitmap? = icons.get(pkg) ?: runCatching {
        val pm = c.packageManager
        val i = pm.getApplicationInfo(pkg, PackageManager.MATCH_UNINSTALLED_PACKAGES)
        i.loadIcon(pm).toBitmap(144, 144).asImageBitmap()
    }.getOrNull()?.also { icons.put(pkg, it) }

    fun open(c: Context, pkg: String): Boolean = try {
        val i = c.packageManager.getLaunchIntentForPackage(pkg)
        if (i != null) c.startActivity(i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        i != null
    } catch (e: Throwable) {
        Crash.note(c, "open $pkg", e)
        false
    }

    fun web(c: Context, url: String): Boolean = try {
        c.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        true
    } catch (e: Throwable) {
        Crash.note(c, "open a page", e)
        false
    }

    fun show(c: Context, action: String, pkg: String? = null): Boolean = try {
        val i = Intent(action)
        if (pkg != null) i.data = Uri.parse("package:$pkg")
        c.startActivity(i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        true
    } catch (e: Throwable) {
        Crash.note(c, "show $action", e)
        false
    }

    fun details(c: Context, pkg: String) = show(c, Settings.ACTION_APPLICATION_DETAILS_SETTINGS, pkg)

    @Suppress("DEPRECATION")
    fun remove(c: Context, pkg: String) = show(c, Intent.ACTION_UNINSTALL_PACKAGE, pkg)

    fun hide(c: Context, pkg: String, on: Boolean): Boolean = try {
        Space.dpm(c).setApplicationHidden(Space.admin(c), pkg, on)
    } catch (e: Throwable) {
        Crash.note(c, "hide $pkg $on", e)
        false
    }

    /** From the phone: hands apps over to the second device, which installs copies of its own. */
    fun send(a: Activity, items: List<AppItem>): Boolean = try {
        val pm = a.packageManager
        val jobs = ArrayList<Parcelable>()
        for (x in items) {
            val i = pm.getApplicationInfo(x.pkg, 0)
            jobs.add(CopyJob(x.pkg, x.label, x.system, listOf(i.sourceDir) + i.splitSourceDirs.orEmpty()).pack())
        }
        val go = Intent(Space.COPY).addCategory(Intent.CATEGORY_DEFAULT)
        val way = pm.queryIntentActivities(go, 0).firstOrNull { it.activityInfo.packageName != a.packageName }
        if (way == null) {
            Crash.note(a, "copy: no way across", null)
            false
        } else {
            go.component = ComponentName(way.activityInfo.packageName, way.activityInfo.name)
            go.putParcelableArrayListExtra("jobs", jobs)
            a.startActivity(go)
            true
        }
    } catch (e: Throwable) {
        Crash.note(a, "copy", e)
        false
    }
}
