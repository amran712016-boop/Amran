package app.jihaz.thani.web

import android.Manifest
import android.annotation.SuppressLint
import android.content.ClipData
import android.content.ClipboardManager
import android.content.ComponentName
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.content.ServiceConnection
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.net.ConnectivityManager
import android.net.Network
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.Message
import android.os.Messenger
import android.os.RemoteException
import android.provider.MediaStore
import android.view.View
import android.webkit.CookieManager
import android.webkit.GeolocationPermissions
import android.webkit.PermissionRequest
import android.webkit.RenderProcessGoneDetail
import android.webkit.URLUtil
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.lifecycle.lifecycleScope
import app.jihaz.thani.Crash
import app.jihaz.thani.Feed
import app.jihaz.thani.FeedService
import app.jihaz.thani.Link
import app.jihaz.thani.MainActivity
import app.jihaz.thani.ui.Look
import app.jihaz.thani.ui.WebScreen
import java.io.File
import java.net.HttpURLConnection
import java.net.URL
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/** One site kept open in a web device. */
class Page(val site: Site, val web: WebView) {
    var title by mutableStateOf(site.name)
    var url by mutableStateOf(site.url)
    var progress by mutableIntStateOf(0)
    var broken by mutableStateOf(false)
    var secure by mutableStateOf(site.url.startsWith("https"))
}

/** A site asking for the camera or the microphone. */
class Wish(val host: String, val camera: Boolean, val sound: Boolean, val request: PermissionRequest)

/**
 * A web device: a small browser with accounts of its own, in a process of its own.
 * Every connection this process opens is tied to the second address, and nothing loads without it.
 */
open class WebActivity(private val slot: Int) : ComponentActivity() {
    var device by mutableStateOf<WebDevice?>(null)
        private set
    var feed by mutableStateOf(Feed())
        private set
    var page by mutableStateOf<Page?>(null)
        private set
    var film by mutableStateOf<View?>(null)
        private set
    var wish by mutableStateOf<Wish?>(null)
        private set
    var icons by mutableIntStateOf(0)
        private set
    val pages = mutableStateListOf<Page>()

    private var filmEnd: WebChromeClient.CustomViewCallback? = null
    private var asked: ValueCallback<Array<Uri>>? = null
    private var hub: Messenger? = null
    private var tied = false
    private var over: Network? = null

    private val files = registerForActivityResult(ActivityResultContracts.StartActivityForResult()) { r ->
        asked?.onReceiveValue(WebChromeClient.FileChooserParams.parseResult(r.resultCode, r.data))
        asked = null
    }
    private val rights = registerForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) { settle() }

    private val ear = Messenger(Handler(Looper.getMainLooper()) { m ->
        val d = m.data.getString("device")
        if (d != null) meet(WebDevice.of(d))
        hear(Feed.unpack(m.data))
        true
    })
    private val line = object : ServiceConnection {
        override fun onServiceConnected(n: ComponentName, b: IBinder) {
            hub = Messenger(b)
            send(FeedService.HELLO, Bundle().apply { putInt("slot", slot) })
        }

        override fun onServiceDisconnected(n: ComponentName) {
            hub = null
            hear(Feed(Link.Phase.LOST))
        }
    }

    override fun onCreate(b: Bundle?) {
        super.onCreate(b)
        enableEdgeToEdge()
        WebDevice.of(intent.getStringExtra("device") ?: "")?.let { meet(it) }
        bindService(Intent(this, FeedService::class.java), line, Context.BIND_AUTO_CREATE)
        setContent { Look { WebScreen(this) } }
    }

    /** Learns which device this is. A home-screen icon may outlive the device it opened. */
    private fun meet(d: WebDevice?) {
        if (d == null) {
            say("حُذف هذا الجهاز.")
            finishAndRemoveTask()
            return
        }
        device = d
        @Suppress("DEPRECATION")
        setTaskDescription(android.app.ActivityManager.TaskDescription(d.name))
    }

    override fun onNewIntent(i: Intent) {
        super.onNewIntent(i)
        setIntent(i)
        WebDevice.of(i.getStringExtra("device") ?: "")?.let { meet(it) }
        if (hub != null) hear(feed)
    }

    override fun onPause() {
        super.onPause()
        if (pages.isNotEmpty()) CookieManager.getInstance().flush()
    }

    override fun onDestroy() {
        runCatching { unbindService(line) }
        pages.toList().forEach { drop(it) }
        super.onDestroy()
    }

    private fun send(what: Int, data: Bundle) {
        val m = Message.obtain(null, what)
        m.data = data
        m.replyTo = ear
        try {
            hub?.send(m)
        } catch (e: RemoteException) {
            hub = null
        }
    }

    // ------------------------------------------------------------ the address

    /** Ties this whole process to the second address before anything loads, and stops everything when it goes. */
    private fun hear(f: Feed) {
        val cm = getSystemService(ConnectivityManager::class.java)
        val same = f.mode == Link.SAME
        val ok = f.phase == Link.Phase.ON && if (same) cm.bindProcessToNetwork(null) else f.network != null && cm.bindProcessToNetwork(f.network)
        val moved = ok && (!tied || f.network != over)
        // When it is lost, stay tied to the dead network: then nothing can slip out through the phone's own address.
        tied = ok
        if (ok) over = f.network
        feed = if (ok || f.phase != Link.Phase.ON) f else f.copy(phase = Link.Phase.LOST)
        for (p in pages) {
            p.web.settings.blockNetworkLoads = !ok
            if (!ok) p.web.stopLoading()
        }
        if (moved) page?.web?.reload()
        val first = intent.getStringExtra("go")
        if (ok && first != null) {
            intent.removeExtra("go")
            open(Site("صفحة دخول الشبكة", first))
        }
    }

    val live: Boolean get() = feed.phase == Link.Phase.ON

    fun giveAddress() = startActivity(Intent(this, MainActivity::class.java).putExtra("tab", "address").addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))

    // ------------------------------------------------------------ the device itself

    fun change(d: WebDevice) {
        device = d
        send(FeedService.KEEP, Bundle().apply { putString("device", d.json()) })
    }

    fun iconOf(s: Site): File = File(WebStore.icons(this, slot), s.key)

    fun open(s: Site) {
        if (!live) return
        val old = pages.firstOrNull { it.site.url == s.url }
        if (old != null) {
            pages.remove(old)
            pages.add(old)
            page = old
            old.web.onResume()
            return
        }
        while (pages.size >= 4) drop(pages.first())
        page = Page(s, WebView(this)).also {
            pages.add(it)
            dress(it)
            it.web.loadUrl(s.url)
        }
    }

    fun home() {
        page = null
    }

    fun drop(p: Page) {
        if (page === p) page = null
        pages.remove(p)
        p.web.stopLoading()
        (p.web.parent as? android.view.ViewGroup)?.removeView(p.web)
        p.web.destroy()
    }

    fun go(p: Page, typed: String) {
        val t = typed.trim()
        val url = when {
            t.isEmpty() -> return
            Regex("^https?://\\S+$").matches(t) -> t
            Regex("^\\S+\\.\\S{2,}$|^\\S+:\\d+(/\\S*)?$").matches(t) -> "https://$t"
            else -> "https://www.google.com/search?q=" + Uri.encode(t)
        }
        p.web.loadUrl(url)
    }

    fun back(): Boolean {
        val p = page
        when {
            film != null -> endFilm()
            p != null && p.web.canGoBack() -> p.web.goBack()
            p != null -> home()
            else -> return false
        }
        return true
    }

    fun wide(on: Boolean) {
        val d = device ?: return
        change(d.copy(desktop = on))
        for (p in pages) agent(p)
        page?.web?.reload()
    }

    fun share(p: Page) = startActivity(Intent.createChooser(Intent(Intent.ACTION_SEND).setType("text/plain").putExtra(Intent.EXTRA_TEXT, p.url), null))

    fun copy(p: Page) {
        getSystemService(ClipboardManager::class.java).setPrimaryClip(ClipData.newPlainText("link", p.url))
        if (Build.VERSION.SDK_INT < 33) say("نُسخ الرابط.")
    }

    // ------------------------------------------------------------ a page

    private fun agent(p: Page) {
        val ua = WebSettings.getDefaultUserAgent(this)
        val engine = Regex("Chrome/[\\d.]+").find(ua)?.value ?: "Chrome/120.0.0.0"
        val desk = device?.desktop == true || "web.whatsapp.com" in p.site.url
        // This screen is a browser with an address bar, so it says what a browser says.
        p.web.settings.userAgentString =
            if (desk) "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) $engine Safari/537.36"
            else ua.replace("; wv)", ")").replace(Regex(" Version/\\S+"), "")
    }

    @SuppressLint("SetJavaScriptEnabled")
    private fun dress(p: Page) {
        val w = p.web
        with(w.settings) {
            javaScriptEnabled = true
            domStorageEnabled = true
            useWideViewPort = true
            loadWithOverviewMode = true
            builtInZoomControls = true
            displayZoomControls = false
            allowFileAccess = false
            allowContentAccess = true
            blockNetworkLoads = !live
        }
        agent(p)
        CookieManager.getInstance().setAcceptThirdPartyCookies(w, true)
        w.webViewClient = Reader(p)
        w.webChromeClient = Extras(p)
        w.setDownloadListener { url, ua, how, type, _ -> save(url, ua, how, type) }
    }

    private inner class Reader(private val p: Page) : WebViewClient() {
        /** A link to another app would leave through the phone's own address, so it stays closed. */
        override fun shouldOverrideUrlLoading(w: WebView, r: WebResourceRequest): Boolean {
            val s = r.url.scheme
            if (s == "http" || s == "https") return false
            if (r.hasGesture()) say("هذا الرابط يفتح تطبيقًا في هاتفك، فلم يُفتح.")
            return true
        }

        override fun onPageStarted(w: WebView, url: String, i: Bitmap?) {
            p.broken = false
            p.url = url
            p.secure = url.startsWith("https")
        }

        /** Written down at once, so a sign-in survives even if the phone closes the app the next moment. */
        override fun onPageFinished(w: WebView, url: String) = CookieManager.getInstance().flush()

        override fun doUpdateVisitedHistory(w: WebView, url: String, again: Boolean) {
            p.url = url
        }

        override fun onReceivedError(w: WebView, r: WebResourceRequest, e: WebResourceError) {
            if (r.isForMainFrame) p.broken = true
        }

        override fun onRenderProcessGone(w: WebView, d: RenderProcessGoneDetail): Boolean {
            drop(p)
            say("أغلق أندرويد هذه الصفحة لتوفير الذاكرة.")
            return true
        }
    }

    private inner class Extras(private val p: Page) : WebChromeClient() {
        override fun onProgressChanged(w: WebView, n: Int) {
            p.progress = n
        }

        override fun onReceivedTitle(w: WebView, t: String?) {
            if (!t.isNullOrBlank()) p.title = t
        }

        override fun onReceivedIcon(w: WebView, i: Bitmap?) {
            if (i != null && i.width >= 32 && !iconOf(p.site).exists()) keepIcon(p.site, i)
        }

        override fun onReceivedTouchIconUrl(w: WebView, url: String, plain: Boolean) {
            val n = over
            lifecycleScope.launch(Dispatchers.IO) {
                val i = runCatching {
                    val h = (n?.openConnection(URL(url)) ?: URL(url).openConnection()) as HttpURLConnection
                    h.connectTimeout = 8000
                    h.readTimeout = 8000
                    h.inputStream.use { BitmapFactory.decodeStream(it) }
                }.getOrNull()
                if (i != null && i.width >= 48) withContext(Dispatchers.Main) { keepIcon(p.site, i) }
            }
        }

        override fun onShowFileChooser(w: WebView, back: ValueCallback<Array<Uri>>, how: FileChooserParams): Boolean {
            asked?.onReceiveValue(null)
            asked = back
            return try {
                files.launch(how.createIntent())
                true
            } catch (e: Throwable) {
                asked = null
                false
            }
        }

        override fun onShowCustomView(v: View, end: CustomViewCallback) {
            if (film != null) {
                end.onCustomViewHidden()
                return
            }
            filmEnd = end
            film = v
        }

        override fun onHideCustomView() = endFilm()

        /** The second device does not tell sites where the phone is. */
        override fun onGeolocationPermissionsShowPrompt(from: String, back: GeolocationPermissions.Callback) = back.invoke(from, false, false)

        override fun onPermissionRequest(r: PermissionRequest) {
            val camera = PermissionRequest.RESOURCE_VIDEO_CAPTURE in r.resources
            val sound = PermissionRequest.RESOURCE_AUDIO_CAPTURE in r.resources
            if (camera || sound) wish = Wish(r.origin.host ?: "", camera, sound, r) else r.deny()
        }

        override fun onPermissionRequestCanceled(r: PermissionRequest) {
            if (wish?.request === r) wish = null
        }
    }

    fun endFilm() {
        film = null
        filmEnd?.onCustomViewHidden()
        filmEnd = null
    }

    fun answer(yes: Boolean) {
        val w = wish ?: return
        if (!yes) {
            w.request.deny()
            wish = null
            return
        }
        val need = listOfNotNull(Manifest.permission.CAMERA.takeIf { w.camera }, Manifest.permission.RECORD_AUDIO.takeIf { w.sound })
        if (need.all { has(it) }) settle() else rights.launch(need.toTypedArray())
    }

    private fun has(p: String) = checkSelfPermission(p) == PackageManager.PERMISSION_GRANTED

    private fun settle() {
        val w = wish ?: return
        wish = null
        val give = listOfNotNull(
            PermissionRequest.RESOURCE_VIDEO_CAPTURE.takeIf { w.camera && has(Manifest.permission.CAMERA) },
            PermissionRequest.RESOURCE_AUDIO_CAPTURE.takeIf { w.sound && has(Manifest.permission.RECORD_AUDIO) },
        )
        if (give.isEmpty()) w.request.deny() else w.request.grant(give.toTypedArray())
    }

    private fun keepIcon(s: Site, i: Bitmap) {
        runCatching {
            val f = iconOf(s)
            f.parentFile?.mkdirs()
            f.outputStream().use { i.compress(Bitmap.CompressFormat.PNG, 100, it) }
            icons++
        }
    }

    // ------------------------------------------------------------ downloads

    private fun save(url: String, ua: String?, how: String?, type: String?) {
        if (Build.VERSION.SDK_INT < 29 || !url.startsWith("http")) {
            say("لا يمكن تنزيل هذا الملف من هنا.")
            return
        }
        val name = URLUtil.guessFileName(url, how, type)
        val n = over
        val same = feed.mode == Link.SAME
        if (!live || (n == null && !same)) return
        say("بدأ التنزيل…")
        val app = applicationContext
        Thread {
            try {
                val h = (n?.openConnection(URL(url)) ?: URL(url).openConnection()) as HttpURLConnection
                CookieManager.getInstance().getCookie(url)?.let { h.setRequestProperty("Cookie", it) }
                ua?.let { h.setRequestProperty("User-Agent", it) }
                val v = ContentValues()
                v.put(MediaStore.Downloads.DISPLAY_NAME, name)
                if (!type.isNullOrEmpty()) v.put(MediaStore.Downloads.MIME_TYPE, type)
                h.inputStream.use { from ->
                    val u = app.contentResolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, v) ?: throw IllegalStateException("no place to save")
                    app.contentResolver.openOutputStream(u)!!.use { from.copyTo(it, 1 shl 15) }
                }
                say("نزل الملف في مجلد التنزيلات: $name")
            } catch (e: Throwable) {
                Crash.note(app, "download", e)
                say("لم يكتمل تنزيل $name")
            }
        }.start()
    }

    fun say(s: String) {
        val app = applicationContext
        Handler(Looper.getMainLooper()).post { Toast.makeText(app, s, Toast.LENGTH_LONG).show() }
    }
}

class Web1 : WebActivity(1)
class Web2 : WebActivity(2)
class Web3 : WebActivity(3)
class Web4 : WebActivity(4)
class Web5 : WebActivity(5)
class Web6 : WebActivity(6)
