package app.jihaz.thani

import android.app.Application
import android.app.NotificationChannel
import android.app.NotificationManager
import android.content.Context
import android.webkit.WebView

class App : Application() {
    override fun onCreate() {
        super.onCreate()
        Crash.install(this)
        // Every web device lives in a process of its own, with a store of its own.
        val slot = getProcessName().substringAfter(":web", "")
        if (slot.isNotEmpty()) WebView.setDataDirectorySuffix("web$slot") else Notes.open(this)
    }
}

object Notes {
    const val LINK = "link"
    const val PAIR = "pair"

    fun open(c: Context) {
        val m = c.getSystemService(NotificationManager::class.java)
        m.createNotificationChannel(NotificationChannel(LINK, "اتصال الجهاز الثاني", NotificationManager.IMPORTANCE_LOW))
        m.createNotificationChannel(NotificationChannel(PAIR, "إنشاء الجهاز الثاني", NotificationManager.IMPORTANCE_HIGH))
    }

    fun allowed(c: Context) = c.getSystemService(NotificationManager::class.java).areNotificationsEnabled()
}
