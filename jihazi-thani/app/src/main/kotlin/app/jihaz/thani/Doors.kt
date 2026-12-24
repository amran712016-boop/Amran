package app.jihaz.thani

import android.content.Context
import android.content.Intent
import android.content.pm.ShortcutInfo
import android.content.pm.ShortcutManager
import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Paint
import android.graphics.RectF
import android.graphics.drawable.Icon
import app.jihaz.thani.ui.plate
import app.jihaz.thani.web.WebDevice
import app.jihaz.thani.web.WebStore

/** Ways in from outside the app: an icon on the phone's home screen for each device, with its number on it. */
object Doors {
    private var last = ""

    /** The device's plate as a home-screen icon. */
    private fun icon(c: Context, number: Int): Icon {
        val n = 432                                              // 108 dp at the largest density; the middle 72 are always seen
        val b = Bitmap.createBitmap(n, n, Bitmap.Config.ARGB_8888)
        val k = Canvas(b)
        k.drawColor(0xff15479e.toInt())
        val p = Paint(Paint.ANTI_ALIAS_FLAG)
        p.color = 0xffffffff.toInt()
        p.style = Paint.Style.STROKE
        p.strokeWidth = 9f
        k.drawRoundRect(RectF(106f, 124f, 326f, 308f), 22f, 22f, p)
        p.style = Paint.Style.FILL
        p.typeface = runCatching { c.resources.getFont(R.font.plex_bold) }.getOrNull()
        p.textAlign = Paint.Align.CENTER
        p.textSize = 150f
        val m = p.fontMetrics
        k.drawText(number.plate(), n / 2f, 216f - (m.ascent + m.descent) / 2, p)
        return Icon.createWithAdaptiveBitmap(b)
    }

    private fun web(c: Context, d: WebDevice) = ShortcutInfo.Builder(c, "web${d.slot}").setShortLabel(d.name).setLongLabel(d.name)
        .setIcon(icon(c, d.number)).setIntent(WebStore.intent(c, d.slot).setAction(Intent.ACTION_VIEW)).build()

    private fun space(c: Context) = ShortcutInfo.Builder(c, "space").setShortLabel("الجهاز الثاني").setLongLabel("ادخل الجهاز الثاني")
        .setIcon(icon(c, 2)).setIntent(Intent(c, MainActivity::class.java).setAction(Intent.ACTION_VIEW).putExtra("enter", true)).build()

    /** Asks the home screen to keep an icon. False when this home screen cannot. */
    fun pin(c: Context, d: WebDevice?): Boolean = try {
        val m = c.getSystemService(ShortcutManager::class.java)
        m.isRequestPinShortcutSupported && m.requestPinShortcut(if (d == null) space(c) else web(c, d), null)
    } catch (e: Throwable) {
        Crash.note(c, "pin", e)
        false
    }

    /** Keeps the list behind a long press on the app's icon true to what there is. */
    fun sync(c: Context, n: Desk.Now) {
        if (n.inside || !n.loaded) return
        val key = "${n.spaces.isNotEmpty()} ${n.web.map { "${it.slot}${it.name}" }}"
        if (key == last) return
        last = key
        try {
            val m = c.getSystemService(ShortcutManager::class.java)
            val l = n.web.take(3).map { web(c, it) }
            m.dynamicShortcuts = if (n.spaces.isEmpty()) l else listOf(space(c)) + l
            val gone = m.pinnedShortcuts.map { it.id }.filter { id -> id.startsWith("web") && n.web.none { "web${it.slot}" == id } }
            if (gone.isNotEmpty()) m.disableShortcuts(gone, "حُذف هذا الجهاز من «جهازي الثاني».")
            val back = m.pinnedShortcuts.filter { !it.isEnabled && it.id !in gone }.map { it.id }
            if (back.isNotEmpty()) m.enableShortcuts(back)
        } catch (e: Throwable) {
            Crash.note(c, "shortcuts", e)
        }
    }
}
