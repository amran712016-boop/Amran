package app.jihaz.thani.ui

import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.calculateEndPadding
import androidx.compose.foundation.layout.calculateStartPadding
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.GridItemSpan
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.AcUnit
import androidx.compose.material.icons.rounded.Delete
import androidx.compose.material.icons.rounded.Info
import androidx.compose.material.icons.rounded.PhoneAndroid
import androidx.compose.material.icons.rounded.Shop
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.LayoutDirection
import androidx.compose.ui.unit.dp
import app.jihaz.thani.AppItem
import app.jihaz.thani.Apps
import app.jihaz.thani.Desk
import app.jihaz.thani.Hands
import app.jihaz.thani.Link

/** The second device seen from within: its plate, then its apps. */
@Composable
fun InsideTab(desk: Desk, now: Desk.Now, link: Link.State, hands: Hands, pad: PaddingValues) {
    val c = LocalContext.current
    var menu by remember { mutableStateOf<AppItem?>(null) }
    var adding by remember { mutableStateOf(false) }
    var all by rememberSaveable { mutableStateOf(false) }
    val on = link.phase == Link.Phase.ON

    LazyVerticalGrid(
        GridCells.Adaptive(82.dp), Modifier.fillMaxSize(),
        contentPadding = PaddingValues(
            pad.calculateStartPadding(LayoutDirection.Rtl) + 16.dp, pad.calculateTopPadding() + 14.dp,
            pad.calculateEndPadding(LayoutDirection.Rtl) + 16.dp, pad.calculateBottomPadding() + 28.dp,
        ),
        horizontalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        item(span = { GridItemSpan(maxLineSpan) }) {
            Column(Modifier.padding(horizontal = 4.dp)) {
                Text("أنت داخل الجهاز الثاني", color = paint.ink, style = Type.screen)
                Spacer(Modifier.height(14.dp))
                LinkPlate(now, link)
                Spacer(Modifier.height(14.dp))
                if (!now.ready) Say("يجهّز أندرويد التطبيقات الأساسية. ثوانٍ وتظهر هنا…")
                else if (link.phase == Link.Phase.OFF || link.phase == Link.Phase.FAIL) {
                    Say(
                        if (now.guard) "الإنترنت مقفل هنا حتى تعطيه عنوانًا مستقلًا، كي لا يستخدم عنوان هاتفك."
                        else "يستخدم الآن عنوان هاتفك نفسه حتى تعطيه عنوانًا مستقلًا.",
                    )
                    Spacer(Modifier.height(14.dp))
                    Go("أعطه عنوانًا") { desk.tab = 1 }
                }
                Section("تطبيقاته", action = "أضف تطبيقات") { adding = true }
            }
        }
        items(now.apps, key = { it.pkg }) { a -> Tile(a, { if (!Apps.open(c, a.pkg)) hands.toast("تعذر فتح ${a.label}.") }) { menu = a } }
        item(span = { GridItemSpan(maxLineSpan) }) {
            Column(Modifier.padding(horizontal = 4.dp)) {
                if (now.apps.isEmpty()) Say("لا تطبيقات بعد. أضفها من المتجر أو من هاتفك.")
                else Note("اضغط مطوّلًا على أي تطبيق لتجميده أو حذفه.", Modifier.padding(top = 8.dp))
                if (now.hidden.isNotEmpty()) Section("مجمّدة (${now.hidden.size})", "لا تعمل ولا تظهر في الهاتف. اضغط على التطبيق ليعود.", if (all) "أخفها" else "أظهرها") { all = !all }
            }
        }
        if (all) items(now.hidden, key = { "h" + it.pkg }) { a ->
            Tile(a, {
                if (Apps.hide(c, a.pkg, false)) hands.toast("عاد ${a.label} إلى الجهاز الثاني.") else hands.toast("تعذر إعادة ${a.label}.")
                desk.refresh()
            }) { }
        }
    }

    menu?.let { a ->
        Sheet({ menu = null }) {
            Title(a.label)
            if (now.owner) Line("جمّده", "يتوقف تمامًا ويختفي حتى تعيده. تبقى بياناته.", Icons.Rounded.AcUnit, onClick = {
                menu = null
                if (!Apps.hide(c, a.pkg, true)) hands.toast("لا يمكن تجميد ${a.label}.")
                desk.refresh()
            })
            Line("أذوناته وتخزينه", "صفحة التطبيق في إعدادات أندرويد.", Icons.Rounded.Info, onClick = {
                menu = null
                Apps.details(c, a.pkg)
            })
            if (!a.system) Line("احذفه من الجهاز الثاني", icon = Icons.Rounded.Delete, danger = true, onClick = {
                menu = null
                Apps.remove(c, a.pkg)
            })
        }
    }
    if (adding) Sheet({ adding = false }) {
        Title("أضف تطبيقات")
        Line(
            "من متجر Play", "سجّل فيه بحساب آخر إن أردت أن يبقى منفصلًا تمامًا.", Icons.Rounded.Shop,
            onClick = {
                adding = false
                if (!Apps.open(c, "com.android.vending")) hands.toast("لا يوجد متجر Play هنا.")
                else if (!on) hands.toast("المتجر يحتاج عنوانًا. أعط الجهاز الثاني عنوانًا أولًا.")
            },
        )
        Rule()
        Line(
            "من هاتفك",
            if (now.owner) "اخرج من هنا، وافتح «جهازي الثاني» من هاتفك (الأيقونة التي بلا علامة)، ثم اضغط «انسخ إليه تطبيقات من هاتفك»."
            else "من قائمة إضافة التطبيقات في المساحة نفسها.",
            Icons.Rounded.PhoneAndroid,
        )
    }
}

@OptIn(ExperimentalFoundationApi::class)
@Composable
private fun Tile(a: AppItem, onOpen: () -> Unit, onMore: () -> Unit) {
    Column(
        Modifier.clip(RoundedCornerShape(12.dp)).combinedClickable(onLongClick = onMore, onClick = onOpen).padding(vertical = 10.dp, horizontal = 4.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        AppIcon(a.pkg, faded = a.hidden)
        Spacer(Modifier.height(6.dp))
        Text(a.label, color = if (a.hidden) paint.soft else paint.ink, style = Type.tiny, textAlign = TextAlign.Center, maxLines = 2, overflow = TextOverflow.Ellipsis)
    }
}

/** The second device's plate as its link stands now. */
@Composable
fun LinkPlate(now: Desk.Now, link: Link.State) {
    val same = link.mode == Link.SAME
    when (link.phase) {
        Link.Phase.ON -> Plate(2, "الجهاز الثاني", if (same) "على عنوان هاتفك نفسه" else app.jihaz.thani.Report.kind(link.side.kind), if (same) Tone.BARE else Tone.LIT, address = if (same) now.phone.ip else link.side.ip)
        Link.Phase.WAIT -> Plate(2, "الجهاز الثاني", "ينتظر موافقتك في نافذة أندرويد…", Tone.OUTLINE)
        Link.Phase.LOST -> Plate(2, "الجهاز الثاني", "انقطع اتصاله. الإنترنت متوقف داخله.", Tone.BARE)
        else -> Plate(2, "الجهاز الثاني", "بلا عنوان الآن", Tone.BARE)
    }
}
