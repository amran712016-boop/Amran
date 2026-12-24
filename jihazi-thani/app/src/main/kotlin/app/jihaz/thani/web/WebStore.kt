package app.jihaz.thani.web

import android.app.ActivityManager
import android.content.Context
import android.content.Intent
import android.os.Process
import app.jihaz.thani.Space
import java.io.File
import org.json.JSONArray
import org.json.JSONObject

data class Site(val name: String, val url: String) {
    val key: String get() = Integer.toHexString(url.hashCode())
}

/** A second device made of web pages: its own accounts, its own store, in a process of its own. */
data class WebDevice(val slot: Int, val name: String, val sites: List<Site>, val desktop: Boolean = false) {
    /** The number on its plate. The phone is one, the isolated space is two. */
    val number: Int get() = slot + 2

    fun json(): String = JSONObject().put("slot", slot).put("name", name).put("desktop", desktop)
        .put("sites", JSONArray().also { a -> sites.forEach { a.put(JSONObject().put("n", it.name).put("u", it.url)) } }).toString()

    companion object {
        fun of(s: String): WebDevice? = runCatching {
            val o = JSONObject(s)
            val a = o.getJSONArray("sites")
            WebDevice(
                o.getInt("slot"), o.getString("name"),
                (0 until a.length()).map { k -> a.getJSONObject(k).let { Site(it.getString("n"), it.getString("u")) } },
                o.optBoolean("desktop"),
            )
        }.getOrNull()
    }
}

/** The list of web devices. Only the main process writes it. */
object WebStore {
    const val MAX = 6
    val START = listOf(
        Site("بحث Google", "https://www.google.com"), Site("X", "https://x.com"), Site("فيسبوك", "https://m.facebook.com"),
        Site("إنستغرام", "https://www.instagram.com"), Site("يوتيوب", "https://m.youtube.com"),
        Site("تيليجرام", "https://web.telegram.org/k/"), Site("واتساب", "https://web.whatsapp.com"), Site("تيك توك", "https://www.tiktok.com"),
    )
    private val SCREENS = listOf(Web1::class.java, Web2::class.java, Web3::class.java, Web4::class.java, Web5::class.java, Web6::class.java)

    fun all(c: Context): List<WebDevice> = runCatching {
        val a = JSONArray(Space.prefs(c).getString("web", "[]"))
        (0 until a.length()).mapNotNull { WebDevice.of(a.getString(it)) }.sortedBy { it.slot }
    }.getOrDefault(emptyList())

    private fun save(c: Context, l: List<WebDevice>) =
        Space.prefs(c).edit().putString("web", JSONArray(l.map { it.json() }).toString()).commit()

    fun create(c: Context, name: String): WebDevice? {
        val l = all(c)
        val slot = (1..MAX).firstOrNull { s -> l.none { it.slot == s } } ?: return null
        scrub(c, slot)
        return WebDevice(slot, name, START).also { save(c, l + it) }
    }

    fun keep(c: Context, json: String) {
        val d = WebDevice.of(json) ?: return
        val l = all(c)
        if (l.any { it.slot == d.slot }) save(c, l.map { if (it.slot == d.slot) d else it })
    }

    fun rename(c: Context, slot: Int, name: String) = save(c, all(c).map { if (it.slot == slot) it.copy(name = name) else it })

    fun remove(c: Context, slot: Int) {
        save(c, all(c).filter { it.slot != slot })
        scrub(c, slot)
    }

    /** Closes the device and erases its accounts and pages, as if it had just been bought. */
    fun scrub(c: Context, slot: Int) {
        val am = c.getSystemService(ActivityManager::class.java)
        am.runningAppProcesses.orEmpty().filter { it.processName == "${c.packageName}:web$slot" }.forEach { Process.killProcess(it.pid) }
        val home = File(c.applicationInfo.dataDir)
        home.listFiles().orEmpty().filter { it.name == "app_webview_web$slot" }.forEach { it.deleteRecursively() }
        c.cacheDir.listFiles().orEmpty().filter { it.name.equals("WebView_web$slot", true) }.forEach { it.deleteRecursively() }
        icons(c, slot).deleteRecursively()
    }

    fun icons(c: Context, slot: Int) = File(c.filesDir, "icons$slot")

    fun intent(c: Context, slot: Int) = Intent(c, SCREENS[slot - 1]).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)

    /** Opens a web device, at its home or straight at a page such as a network's sign-in. */
    fun open(c: Context, d: WebDevice, go: String? = null) = c.startActivity(intent(c, d.slot).putExtra("device", d.json()).putExtra("go", go))
}
