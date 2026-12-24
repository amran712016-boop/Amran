package app.jihaz.thani.shell

import android.content.Context
import android.os.Build
import app.jihaz.thani.Crash
import io.github.muntashirakon.adb.AbsAdbConnectionManager
import io.github.muntashirakon.adb.AdbPairingRequiredException
import io.github.muntashirakon.adb.AdbStream
import io.github.muntashirakon.adb.android.AdbMdns
import java.io.ByteArrayOutputStream
import java.io.IOException
import java.net.InetSocketAddress
import java.net.Socket
import java.security.PrivateKey
import java.security.cert.Certificate
import java.util.Timer
import java.util.TimerTask
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicReference
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.withContext

/** Something that runs a line in the phone's own command shell and gives back what it printed. */
fun interface Shell {
    fun run(line: String): String
}

/**
 * Talks to this same phone's wireless debugging, over the loopback only.
 * The person allows it with the six digits Android shows; nothing leaves the phone and no computer is needed.
 */
class Adb(c: Context) : AbsAdbConnectionManager(), Shell {
    private val keys = Keys.load(c)

    init {
        api = Build.VERSION.SDK_INT
        hostAddress = HOST
        setTimeout(12, TimeUnit.SECONDS)
    }

    override fun getPrivateKey(): PrivateKey = keys.key

    override fun getCertificate(): Certificate = keys.cert

    override fun getDeviceName(): String = "Jihazi"

    private var pipe: AdbStream? = null
    private var count = 0

    /**
     * One quiet shell for every command. The library can miss the phone's answer to an opening when it comes at once,
     * as it does inside the same phone, and then waits forever. An empty shell does nothing, so opening it again is safe.
     */
    private fun shell(): AdbStream {
        pipe?.let { if (!it.isClosed) return it }
        repeat(8) {
            val got = AtomicReference<AdbStream?>()
            val t = Thread { runCatching { got.set(openStream("exec:sh")) } }
            t.isDaemon = true
            t.start()
            t.join(2500)
            got.get()?.let { s ->
                pipe = s
                return s
            }
            t.interrupt()
            t.join(500)
        }
        throw IOException("the phone gave no shell")
    }

    @Synchronized
    override fun run(line: String): String {
        val s = shell()
        // The shell may repeat what it is told, as a terminal does. The marks are written broken in two in the command
        // and come out whole only in the answer, so whatever stands between them is the answer and nothing else.
        val n = ++count
        val from = "@@A$n@"
        val to = "@@Z$n@"
        val text = "echo '@@''A$n@'; ( $line ) 2>&1 </dev/null; echo '@@''Z$n@'\n".toByteArray()
        // A command that never answers must not leave the person waiting forever.
        val guard = Timer(true)
        guard.schedule(object : TimerTask() {
            override fun run() {
                runCatching { s.close() }
            }
        }, 45_000)
        val out = ByteArrayOutputStream()
        try {
            s.write(text, 0, text.size)
            s.flush()
            val b = ByteArray(8192)
            while (to !in out.toString("UTF-8")) {
                val k = s.read(b, 0, b.size)
                if (k < 0) throw IOException("the shell closed during: $line")
                out.write(b, 0, k)
            }
        } finally {
            guard.cancel()
        }
        return out.toString("UTF-8").replace("\r", "").substringAfter(from).substringBefore(to).trim()
    }

    override fun close() {
        runCatching { pipe?.close() }
        super.close()
    }

    companion object {
        const val HOST = "127.0.0.1"

        /** Open ports of this phone in the range debugging picks from: only a knock on our own door. */
        suspend fun ports(): List<Int> = withContext(Dispatchers.IO) {
            coroutineScope {
                (30000..60999).chunked(1300).map { part -> async { part.filter { knock(it) } } }.awaitAll().flatten()
            }
        }

        private fun knock(port: Int): Boolean = try {
            Socket().use { it.connect(InetSocketAddress(HOST, port), 250) }
            true
        } catch (e: IOException) {
            false
        }

        fun needsPairing(e: Throwable): Boolean = generateSequence(e) { it.cause }.any { it is AdbPairingRequiredException }
    }
}

/** Listens for the port on which this phone's debugging service answers. */
class Finder(private val c: Context, private val kind: String, private val found: (Int) -> Unit) {
    private var mdns: AdbMdns? = null

    fun start() {
        try {
            mdns = AdbMdns(c, kind) { _, port -> if (port > 0) found(port) }.also { it.start() }
        } catch (e: Throwable) {
            Crash.note(c, "find $kind", e)
        }
    }

    fun stop() {
        runCatching { mdns?.stop() }
        mdns = null
    }
}
