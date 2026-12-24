package app.jihaz.thani.ui

import android.app.admin.DevicePolicyManager
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Intent
import android.os.Build
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.Password
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import app.jihaz.thani.BuildConfig
import app.jihaz.thani.Crash
import app.jihaz.thani.Desk
import app.jihaz.thani.Finding
import app.jihaz.thani.Hands
import app.jihaz.thani.Link
import app.jihaz.thani.Report
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/** What this phone allows and what stands in the way, in one page that can be sent as it is. */
@Composable
fun CheckTab(now: Desk.Now, link: Link.State, hands: Hands, pad: PaddingValues) {
    val c = LocalContext.current
    var sure by remember { mutableStateOf(false) }
    val l by produceState<List<Finding>>(emptyList(), now, link) { value = withContext(Dispatchers.Default) { Report.findings(c, now, link) } }

    Column(Modifier.fillMaxSize().padding(pad).verticalScroll(rememberScrollState()).padding(horizontal = 20.dp).padding(top = 14.dp, bottom = 28.dp)) {
        Text("الفحص", color = paint.ink, style = Type.screen)
        Say("ما يسمح به هاتفك، وما الذي يمنع شيئًا من العمل.")
        Spacer(Modifier.height(14.dp))
        Board {
            l.forEachIndexed { k, f ->
                if (k > 0) Rule()
                Row(Modifier.fillMaxWidth().padding(vertical = 12.dp)) {
                    val color = if (f.mood > 0) paint.good else if (f.mood < 0) paint.warn else paint.line
                    Box(Modifier.padding(top = 9.dp).size(9.dp).clip(CircleShape).background(color))
                    Spacer(Modifier.width(14.dp))
                    Column(Modifier.weight(1f)) {
                        Text(f.title, color = paint.ink, style = Type.strong)
                        Text(f.value, color = if (f.mood < 0) paint.warn else paint.soft, style = Type.small)
                    }
                }
            }
        }
        Spacer(Modifier.height(16.dp))
        Go("أرسل التقرير") { hands.send(Report.text(c, now, link)) }
        Spacer(Modifier.height(10.dp))
        Quiet("انسخ التقرير") {
            c.getSystemService(ClipboardManager::class.java).setPrimaryClip(ClipData.newPlainText("report", Report.text(c, now, link)))
            if (Build.VERSION.SDK_INT < 33) hands.toast("نُسخ التقرير.")
        }
        Spacer(Modifier.height(10.dp))
        Note("فيه نوع هاتفك ونتائج هذه الصفحة وسجل الأخطاء. لا يحوي حسابات ولا كلمات مرور.")
        if (Crash.read(c).isNotEmpty()) Tap("امسح سجل الأخطاء") {
            Crash.write(c, "")
            hands.toast("مُسح السجل.")
        }

        if (now.owner) {
            Section("قفل خاص به")
            Board {
                Line("رمز للجهاز الثاني غير رمز هاتفك", "يطلبه أندرويد قبل فتح أي تطبيق فيه.", Icons.Rounded.Password, onClick = {
                    if (!hands.go(Intent(DevicePolicyManager.ACTION_SET_NEW_PASSWORD))) hands.toast("ضع القفل من إعدادات هاتفك: الأمان، ثم قفل ملف العمل.")
                })
            }
            Section("حذف الجهاز الثاني")
            Say("يحذف المساحة كلها: تطبيقاتها وحساباتها وملفاتها. لا يمس هاتفك.")
            Spacer(Modifier.height(12.dp))
            Quiet("احذف الجهاز الثاني", danger = true) { sure = true }
        }
        Spacer(Modifier.height(24.dp))
        Note("الإصدار ${BuildConfig.VERSION_NAME}")
    }
    if (sure) Sheet({ sure = false }) {
        Title("تحذف الجهاز الثاني كله؟")
        Say("تُحذف تطبيقاته وحساباته وصوره وملفاته من هاتفك. لا يمكن التراجع.")
        Spacer(Modifier.height(16.dp))
        Go("احذفه نهائيًا", danger = true) { hands.wipe() }
        Spacer(Modifier.height(10.dp))
        Quiet("تراجع") { sure = false }
    }
}
