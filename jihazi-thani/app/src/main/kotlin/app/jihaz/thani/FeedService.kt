package app.jihaz.thani

import android.app.Service
import android.content.Intent
import android.net.Network
import android.os.Bundle
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.Message
import android.os.Messenger
import android.os.RemoteException
import app.jihaz.thani.web.WebStore
import kotlinx.coroutines.MainScope
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch

/** What a web device may use right now. */
data class Feed(val phase: Link.Phase = Link.Phase.WAIT, val mode: String = "", val ip: String = "", val network: Network? = null) {
    fun pack() = Bundle().apply {
        putString("phase", phase.name)
        putString("mode", mode)
        putString("ip", ip)
        putParcelable("net", network)
    }

    companion object {
        @Suppress("DEPRECATION")
        fun unpack(b: Bundle): Feed {
            b.classLoader = Network::class.java.classLoader
            return Feed(Link.Phase.valueOf(b.getString("phase", "OFF")), b.getString("mode", ""), b.getString("ip", ""), b.getParcelable("net"))
        }
    }
}

/** Tells the web devices, which run in processes of their own, what connection they may use, and keeps their lists. */
class FeedService : Service() {
    companion object {
        const val HELLO = 1
        const val KEEP = 2
    }

    private val scope = MainScope()
    private val clients = LinkedHashMap<IBinder, Messenger>()
    private val inbox = Messenger(Handler(Looper.getMainLooper()) { m ->
        when (m.what) {
            HELLO -> m.replyTo?.let {
                clients[it.binder] = it
                tell(it, Link.state.value)
            }
            KEEP -> m.data.getString("device")?.let { WebStore.keep(this, it) }
        }
        true
    })

    override fun onCreate() {
        super.onCreate()
        Link.restore(this)
        scope.launch { Link.state.collect { s -> clients.values.toList().forEach { tell(it, s) } } }
    }

    override fun onBind(i: Intent): IBinder = inbox.binder

    override fun onDestroy() {
        scope.cancel()
        super.onDestroy()
    }

    private fun tell(to: Messenger, s: Link.State) {
        val m = Message.obtain()
        m.data = Feed(s.phase, s.mode, s.side.ip, s.network).pack()
        try {
            to.send(m)
        } catch (e: RemoteException) {
            clients.remove(to.binder)
        }
    }
}
