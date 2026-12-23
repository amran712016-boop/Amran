package app.jihaz.thani.ui

import android.graphics.BitmapFactory
import android.view.ViewGroup
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.systemBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.GridItemSpan
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.Add
import androidx.compose.material.icons.rounded.Computer
import androidx.compose.material.icons.rounded.ContentCopy
import androidx.compose.material.icons.rounded.GridView
import androidx.compose.material.icons.rounded.Lock
import androidx.compose.material.icons.rounded.LockOpen
import androidx.compose.material.icons.rounded.MoreVert
import androidx.compose.material.icons.rounded.Refresh
import androidx.compose.material.icons.rounded.Share
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.text.TextRange
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.TextFieldValue
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextDirection
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import app.jihaz.thani.Link
import app.jihaz.thani.web.Page
import app.jihaz.thani.web.Site
import app.jihaz.thani.web.WebActivity
import app.jihaz.thani.web.WebStore
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/** A web device: its door with its sites behind it, and whichever site is open. */
@Composable
fun WebScreen(a: WebActivity) {
    val p = a.page
    BackHandler(p != null || a.film != null) { a.back() }
    Box(Modifier.fillMaxSize().background(paint.wall)) {
        if (p == null) Door(a) else Reading(a, p)
        val film = a.film
        if (film != null) AndroidView({ film.also { v -> (v.parent as? ViewGroup)?.removeView(v) } }, Modifier.fillMaxSize().background(Color.Black))
    }
    val w = a.wish
    if (w != null) Sheet({ a.answer(false) }) {
        Title(if (w.camera && w.sound) "يطلب ${w.host} الكاميرا والميكروفون" else if (w.camera) "يطلب ${w.host} الكاميرا" else "يطلب ${w.host} الميكروفون")
        Say("يستخدمها هذا الموقع ما دام مفتوحًا فقط.")
        Spacer(Modifier.height(16.dp))
        Go("اسمح") { a.answer(true) }
        Spacer(Modifier.height(10.dp))
        Quiet("لا تسمح") { a.answer(false) }
    }
}

// ---------------------------------------------------------------- the door: its plate and its sites

@Composable
private fun Door(a: WebActivity) {
    val d = a.device ?: return
    var adding by remember { mutableStateOf(false) }
    var gone by remember { mutableStateOf<Site?>(null) }
    LazyVerticalGrid(
        GridCells.Adaptive(82.dp), Modifier.fillMaxSize().systemBarsPadding(), contentPadding = PaddingValues(16.dp, 14.dp, 16.dp, 28.dp),
        horizontalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        item(span = { GridItemSpan(maxLineSpan) }) {
            Column(Modifier.padding(horizontal = 4.dp)) {
                Plate(
                    d.number, d.name,
                    when {
                        a.live && a.feed.mode == Link.SAME -> "على عنوان هاتفك نفسه"
                        a.live -> ""
                        a.feed.phase == Link.Phase.WAIT -> "لحظة…"
                        else -> "بلا عنوان الآن"
                    },
                    if (a.live) Tone.LIT else Tone.BARE, address = if (a.live) a.feed.ip else "",
                )
                if (!a.live && a.feed.phase != Link.Phase.WAIT) {
                    Spacer(Modifier.height(14.dp))
                    Say("لا تُفتح مواقعه حتى يكون له عنوان، كي لا تستخدم عنوان هاتفك.")
                    Spacer(Modifier.height(12.dp))
                    Go("أعطه عنوانًا") { a.giveAddress() }
                }
                Section("مواقعه")
            }
        }
        items(d.sites, key = { it.url }) { s -> SiteTile(a, s, { a.open(s) }) { gone = s } }
        item {
            Column(
                Modifier.clip(RoundedCornerShape(12.dp)).clickable { adding = true }.padding(vertical = 10.dp, horizontal = 4.dp),
                horizontalAlignment = Alignment.CenterHorizontally,
            ) {
                Box(Modifier.size(52.dp).clip(RoundedCornerShape(12.dp)).background(paint.zinc), contentAlignment = Alignment.Center) { Icon(Icons.Rounded.Add, null, tint = paint.zincInk) }
                Spacer(Modifier.height(6.dp))
                Text("أضف موقعًا", color = paint.ink, style = Type.tiny, textAlign = TextAlign.Center)
            }
        }
        item(span = { GridItemSpan(maxLineSpan) }) { Note("اضغط مطوّلًا على أي موقع لإزالته. الحسابات هنا منفصلة عن هاتفك وعن الأجهزة الأخرى.", Modifier.padding(4.dp, 12.dp)) }
    }
    if (adding) AddSheet(d.sites, { adding = false }) { s ->
        adding = false
        if (d.sites.none { it.url == s.url }) a.change(d.copy(sites = d.sites + s))
    }
    gone?.let { s ->
        Sheet({ gone = null }) {
            Title("تزيل ${s.name}؟")
            Say("يختفي من هذه الصفحة فقط. لا يُحذف حسابك.")
            Spacer(Modifier.height(16.dp))
            Go("أزله") {
                gone = null
                a.pages.firstOrNull { it.site.url == s.url }?.let { a.drop(it) }
                a.change(d.copy(sites = d.sites - s))
            }
            Spacer(Modifier.height(10.dp))
            Quiet("تراجع") { gone = null }
        }
    }
}

@OptIn(ExperimentalFoundationApi::class)
@Composable
private fun SiteTile(a: WebActivity, s: Site, onOpen: () -> Unit, onMore: () -> Unit) {
    Column(
        Modifier.clip(RoundedCornerShape(12.dp)).combinedClickable(onLongClick = onMore, onClick = onOpen).padding(vertical = 10.dp, horizontal = 4.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        Box {
            SiteIcon(a, s)
            if (a.pages.any { it.site.url == s.url }) Box(Modifier.align(Alignment.TopEnd).size(12.dp).clip(CircleShape).background(paint.good))
        }
        Spacer(Modifier.height(6.dp))
        Text(s.name, color = paint.ink, style = Type.tiny, textAlign = TextAlign.Center, maxLines = 1, overflow = TextOverflow.Ellipsis)
    }
}

/** The site's own icon once it has been visited, and its first letter until then. */
@Composable
private fun SiteIcon(a: WebActivity, s: Site) {
    val image: ImageBitmap? by produceState<ImageBitmap?>(null, s.url, a.icons) {
        value = withContext(Dispatchers.IO) { runCatching { BitmapFactory.decodeFile(a.iconOf(s).path)?.asImageBitmap() }.getOrNull() }
    }
    val i = image
    val m = Modifier.size(52.dp).clip(RoundedCornerShape(12.dp))
    if (i != null) Image(i, null, m.background(Color.White).padding(if (i.width < 96) 10.dp else 0.dp))
    else Box(m.background(paint.enamel), contentAlignment = Alignment.Center) { Text(s.name.trim().take(1), color = Color.White, style = Type.screen) }
}

@Composable
private fun AddSheet(have: List<Site>, onClose: () -> Unit, onAdd: (Site) -> Unit) {
    var url by remember { mutableStateOf("") }
    var name by remember { mutableStateOf("") }
    var wrong by remember { mutableStateOf(false) }
    Sheet(onClose) {
        Title("أضف موقعًا")
        OutlinedTextField(
            url, { url = it }, Modifier.fillMaxWidth(), label = { Text("عنوان الموقع، مثل example.com") }, singleLine = true, isError = wrong,
            textStyle = Type.body.copy(textDirection = TextDirection.Ltr), keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri),
        )
        Spacer(Modifier.height(10.dp))
        OutlinedTextField(name, { name = it.take(20) }, Modifier.fillMaxWidth(), label = { Text("الاسم الذي يظهر لك") }, singleLine = true)
        if (wrong) {
            Spacer(Modifier.height(10.dp))
            Say("اكتب عنوان الموقع كاملًا، مثل example.com", -1)
        }
        Spacer(Modifier.height(16.dp))
        Go("أضفه") {
            val t = url.trim()
            if (!Regex("^(https?://)?[^\\s/]+(\\.[^\\s/]+|:\\d+)(/\\S*)?$").matches(t)) wrong = true
            else {
                val full = if (t.startsWith("http")) t else "https://$t"
                val host = full.substringAfter("//").substringBefore('/').removePrefix("www.")
                onAdd(Site(name.trim().ifEmpty { host.substringBefore('.') }, full))
            }
        }
        val more = WebStore.START.filter { s -> have.none { it.url == s.url } }
        if (more.isNotEmpty()) {
            Section("أو من المقترحة")
            more.forEachIndexed { k, s ->
                if (k > 0) Rule()
                Line(s.name, s.url.substringAfter("//").trimEnd('/'), onClick = { onAdd(s) })
            }
        }
    }
}

// ---------------------------------------------------------------- an open site

@Composable
private fun Reading(a: WebActivity, p: Page) {
    Column(Modifier.fillMaxSize().background(paint.lift).statusBarsPadding().navigationBarsPadding().imePadding()) {
        TopBar(a, p)
        Box(Modifier.fillMaxWidth().height(3.dp)) {
            if (p.progress in 1..99) LinearProgressIndicator({ p.progress / 100f }, Modifier.fillMaxWidth().height(3.dp), color = paint.link, trackColor = Color.Transparent)
        }
        Box(Modifier.fillMaxWidth().weight(1f)) {
            key(p) { AndroidView({ p.web.also { v -> (v.parent as? ViewGroup)?.removeView(v) } }, Modifier.fillMaxSize()) }
            if (!a.live || p.broken) Column(Modifier.fillMaxSize().background(paint.wall).padding(24.dp), verticalArrangement = Arrangement.Center) {
                Text(if (!a.live) "انقطع الاتصال المستقل" else "لم تُفتح الصفحة", color = paint.ink, style = Type.head)
                Spacer(Modifier.height(8.dp))
                Say(if (!a.live) "توقفت الصفحة كي لا تستخدم عنوان هاتفك. تعود وحدها حين يعود الاتصال." else "تأكد من العنوان ومن أن شبكة الجهاز الثاني فيها إنترنت.")
                Spacer(Modifier.height(16.dp))
                if (!a.live) Go("أعطه عنوانًا") { a.giveAddress() } else Go("أعد المحاولة") { p.web.reload() }
            }
        }
    }
}

@Composable
private fun TopBar(a: WebActivity, p: Page) {
    var menu by remember { mutableStateOf(false) }
    var typing by remember(p) { mutableStateOf<TextFieldValue?>(null) }
    val focus = remember { FocusRequester() }
    val keys = LocalFocusManager.current
    BackHandler(typing != null) { typing = null }
    Row(Modifier.fillMaxWidth().padding(horizontal = 6.dp, vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
        IconButton({ a.home() }) { Icon(Icons.Rounded.GridView, "مواقع الجهاز", tint = paint.ink) }
        Row(
            Modifier.weight(1f).height(44.dp).clip(RoundedCornerShape(10.dp)).background(paint.zinc.copy(alpha = .6f)).clickable(enabled = typing == null) {
                typing = TextFieldValue(p.url, TextRange(0, p.url.length))
            }.padding(horizontal = 12.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            val t = typing
            if (t != null) {
                BasicTextField(
                    t, { typing = it }, Modifier.weight(1f).focusRequester(focus), singleLine = true, cursorBrush = SolidColor(paint.link),
                    textStyle = Type.small.copy(color = paint.ink, textDirection = TextDirection.Ltr),
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri, imeAction = ImeAction.Go),
                    keyboardActions = KeyboardActions(onGo = {
                        a.go(p, t.text)
                        typing = null
                        keys.clearFocus()
                    }),
                )
                LaunchedEffect(Unit) { focus.requestFocus() }
            } else {
                Icon(if (p.secure) Icons.Rounded.Lock else Icons.Rounded.LockOpen, if (p.secure) "اتصال مشفّر" else "اتصال غير مشفّر", Modifier.size(16.dp), tint = if (p.secure) paint.good else paint.warn)
                Spacer(Modifier.width(8.dp))
                Text(
                    p.url.substringAfter("//").substringBefore('/').removePrefix("www."), Modifier.weight(1f), color = paint.ink,
                    style = Type.small.copy(textDirection = TextDirection.Ltr), textAlign = TextAlign.Center, maxLines = 1, overflow = TextOverflow.Ellipsis,
                )
                Spacer(Modifier.width(8.dp))
                // Which device this is, always in sight.
                Box(Modifier.clip(RoundedCornerShape(5.dp)).background(paint.enamel).padding(horizontal = 8.dp)) { Text((a.device?.number ?: 0).plate(), color = Color.White, style = Type.small) }
            }
        }
        Box {
            IconButton({ menu = true }) { Icon(Icons.Rounded.MoreVert, "خيارات الصفحة", tint = paint.ink) }
            DropdownMenu(menu, { menu = false }, containerColor = paint.lift) {
                @Composable
                fun one(name: String, icon: ImageVector, what: () -> Unit) = DropdownMenuItem(
                    { Text(name, color = paint.ink, style = Type.body) }, {
                        menu = false
                        what()
                    }, leadingIcon = { Icon(icon, null, tint = paint.link) },
                )
                val wide = a.device?.desktop == true
                one("أعد التحميل", Icons.Rounded.Refresh) { p.web.reload() }
                one(if (wide) "نسخة الهاتف" else "نسخة الكمبيوتر", Icons.Rounded.Computer) { a.wide(!wide) }
                one("شارك الرابط", Icons.Rounded.Share) { a.share(p) }
                one("انسخ الرابط", Icons.Rounded.ContentCopy) { a.copy(p) }
                val d = a.device
                if (d != null && d.sites.none { it.url == p.url }) one("أضفها إلى مواقع الجهاز", Icons.Rounded.Add) {
                    a.change(d.copy(sites = d.sites + Site(p.title.take(20), p.url)))
                    a.say("أُضيفت إلى مواقع الجهاز.")
                }
            }
        }
    }
}
