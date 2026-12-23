package app.jihaz.thani.ui

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.systemBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.CheckCircle
import androidx.compose.material.icons.rounded.Error
import androidx.compose.material.icons.rounded.RemoveCircleOutline
import androidx.compose.material.icons.rounded.Search
import androidx.compose.material3.Checkbox
import androidx.compose.material3.CheckboxDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import app.jihaz.thani.AppItem
import app.jihaz.thani.CopyJob

/** Chooses any number of apps from this side. */
@Composable
fun PickPage(title: String, note: String, apps: List<AppItem>, start: Set<String>, action: String, onBack: () -> Unit, onDone: (Set<String>) -> Unit) {
    var chosen by remember { mutableStateOf(start) }
    var query by remember { mutableStateOf("") }
    val order = remember(apps) { apps.sortedByDescending { it.pkg in start } }
    Column(Modifier.fillMaxSize().systemBarsPadding().imePadding().padding(horizontal = 20.dp)) {
        Bar(title, onBack)
        Note(note)
        Spacer(Modifier.height(12.dp))
        OutlinedTextField(
            query, { query = it }, Modifier.fillMaxWidth(), placeholder = { Text("ابحث عن تطبيق") }, singleLine = true,
            leadingIcon = { Icon(Icons.Rounded.Search, null, tint = paint.soft) },
        )
        Spacer(Modifier.height(6.dp))
        val hit = order.filter { query.isBlank() || it.label.contains(query.trim(), true) }
        LazyColumn(Modifier.weight(1f)) {
            items(hit, key = { it.pkg }) { a ->
                val on = a.pkg in chosen
                Row(
                    Modifier.fillMaxWidth().clickable(role = Role.Checkbox) { chosen = if (on) chosen - a.pkg else chosen + a.pkg }.padding(vertical = 9.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    AppIcon(a.pkg, 42.dp)
                    Spacer(Modifier.width(14.dp))
                    Text(a.label, Modifier.weight(1f), color = paint.ink, style = Type.body, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    Checkbox(on, null, Modifier.padding(8.dp), colors = CheckboxDefaults.colors(checkedColor = paint.enamel, uncheckedColor = paint.soft, checkmarkColor = Color.White))
                }
            }
            if (hit.isEmpty()) item { Say("لا يوجد تطبيق بهذا الاسم.", modifier = Modifier.padding(vertical = 20.dp)) }
        }
        val n = chosen.size
        Go(if (n == 0) action else "$action (${n.plate()})", Modifier.padding(vertical = 12.dp), enabled = n > 0 || start.isNotEmpty()) { onDone(chosen) }
    }
}

/** Copies on their way in, one line for each. */
@Composable
fun CopyScreen(jobs: List<CopyJob>, needsLeave: Boolean, onLeave: () -> Unit, onClose: () -> Unit) {
    val left = jobs.count { it.state == CopyJob.State.WAITING || it.state == CopyJob.State.COPYING || it.state == CopyJob.State.ASKING }
    Column(Modifier.fillMaxSize().systemBarsPadding().padding(horizontal = 20.dp)) {
        Bar(if (left > 0) "نسخ التطبيقات" else "انتهى النسخ", onClose)
        if (needsLeave) {
            Say("يطلب أندرويد إذنك مرة واحدة ليثبّت هذا التطبيق تطبيقات داخل الجهاز الثاني. فعّل الإذن ثم ارجع.")
            Spacer(Modifier.height(14.dp))
            Go("افتح صفحة الإذن", onClick = onLeave)
            Spacer(Modifier.height(8.dp))
        } else if (left > 0) Say("وافق على نافذة التثبيت لكل تطبيق.")
        LazyColumn(Modifier.weight(1f).padding(top = 8.dp)) {
            items(jobs, key = { it.pkg }) { j ->
                Row(Modifier.fillMaxWidth().padding(vertical = 13.dp), verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(1f)) {
                        Text(j.label, color = paint.ink, style = Type.strong, maxLines = 1, overflow = TextOverflow.Ellipsis)
                        Text(
                            when (j.state) {
                                CopyJob.State.WAITING -> "في الانتظار"
                                CopyJob.State.COPYING -> "يُنسخ الآن"
                                CopyJob.State.ASKING -> "ينتظر موافقتك"
                                CopyJob.State.DONE -> "صار في الجهاز الثاني"
                                CopyJob.State.SKIPPED -> "لم توافق عليه"
                                CopyJob.State.FAILED -> "تعذر نسخه. نزّله من المتجر داخل الجهاز الثاني."
                            },
                            color = paint.soft, style = Type.small,
                        )
                    }
                    when (j.state) {
                        CopyJob.State.DONE -> Icon(Icons.Rounded.CheckCircle, null, tint = paint.good)
                        CopyJob.State.FAILED -> Icon(Icons.Rounded.Error, null, tint = paint.warn)
                        CopyJob.State.SKIPPED -> Icon(Icons.Rounded.RemoveCircleOutline, null, tint = paint.soft)
                        CopyJob.State.WAITING -> Unit
                        else -> CircularProgressIndicator(Modifier.size(22.dp), color = paint.link, strokeWidth = 2.dp)
                    }
                }
                Rule()
            }
        }
        if (left == 0) Go("تم", Modifier.padding(vertical = 12.dp), onClick = onClose)
    }
}
