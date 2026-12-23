package app.jihaz.thani.ui

import androidx.compose.animation.animateColorAsState
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.rounded.ArrowBack
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.produceState
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextDirection
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import app.jihaz.thani.Apps
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/** How a plate looks: lit while connected, bare metal while not, a pencilled outline where none hangs yet. */
enum class Tone { LIT, BARE, OUTLINE }

private fun DrawScope.screws(color: Color) {
    val r = 3.dp.toPx()
    val x = 16.dp.toPx()
    for (at in listOf(Offset(x, x), Offset(size.width - x, x), Offset(x, size.height - x), Offset(size.width - x, size.height - x))) drawCircle(color, r, at)
}

/** One device, as the number plate on its door. */
@Composable
fun Plate(
    number: Int, title: String, line: String, tone: Tone, modifier: Modifier = Modifier, address: String = "", small: Boolean = false,
    onClick: (() -> Unit)? = null,
) {
    val p = paint
    val back by animateColorAsState(if (tone == Tone.LIT) p.enamel else if (tone == Tone.BARE) p.zinc else p.wall, label = "plate")
    val ink = when (tone) {
        Tone.LIT -> Color.White
        Tone.BARE -> p.zincInk
        Tone.OUTLINE -> p.soft
    }
    val shape = RoundedCornerShape(if (small) 10.dp else 14.dp)
    Row(
        modifier.fillMaxWidth().clip(shape).background(back)
            .then(if (onClick != null) Modifier.clickable(role = Role.Button, onClick = onClick) else Modifier)
            .drawBehind {
                val gap = (if (small) 4.dp else 6.dp).toPx()
                val dash = if (tone == Tone.OUTLINE) PathEffect.dashPathEffect(floatArrayOf(7.dp.toPx(), 5.dp.toPx())) else null
                drawRoundRect(
                    ink.copy(alpha = if (tone == Tone.LIT) .95f else .55f), Offset(gap, gap), Size(size.width - 2 * gap, size.height - 2 * gap),
                    CornerRadius((if (small) 7.dp else 9.dp).toPx()), Stroke((if (small) 1.2.dp else 1.8.dp).toPx(), pathEffect = dash),
                )
                if (!small) screws(ink.copy(alpha = if (tone == Tone.OUTLINE) .45f else .8f))
            }
            .padding(horizontal = if (small) 16.dp else 30.dp, vertical = if (small) 12.dp else 20.dp)
            .heightIn(min = if (small) 44.dp else 96.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(
            number.plate(), color = ink, style = if (small) Type.number.copy(fontSize = 36.sp, lineHeight = 44.sp) else Type.number,
            modifier = Modifier.widthIn(min = if (small) 28.dp else 44.dp), textAlign = TextAlign.Center,
        )
        Spacer(Modifier.width(if (small) 14.dp else 20.dp))
        Box(Modifier.width(1.dp).height(if (small) 36.dp else 72.dp).background(ink.copy(alpha = .4f)))
        Spacer(Modifier.width(if (small) 14.dp else 20.dp))
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.Center) {
            Text(title, color = ink, style = if (small) Type.strong else Type.head, maxLines = 1, overflow = TextOverflow.Ellipsis)
            if (address.isNotEmpty()) Figure(address, ink, if (small) Type.figureSmall else Type.figure)
            if (line.isNotEmpty()) Text(line, color = ink.copy(alpha = .88f), style = Type.small)
        }
    }
}

/** An address: always left to right, always in the stamped figures, however long. */
@Composable
fun Figure(s: String, color: Color = paint.ink, style: androidx.compose.ui.text.TextStyle = Type.figureSmall, modifier: Modifier = Modifier) {
    val fit = if (s.length > 17) style.copy(fontSize = style.fontSize * .72f) else style
    Text(s, modifier, color = color, style = fit.copy(textDirection = TextDirection.Ltr), maxLines = 1, softWrap = false, overflow = TextOverflow.Ellipsis)
}

@Composable
fun Go(text: String, modifier: Modifier = Modifier, enabled: Boolean = true, busy: Boolean = false, danger: Boolean = false, onClick: () -> Unit) {
    val p = paint
    Button(
        onClick, modifier.fillMaxWidth().heightIn(min = 54.dp), enabled = enabled && !busy, shape = RoundedCornerShape(12.dp),
        colors = ButtonDefaults.buttonColors(
            containerColor = if (danger) (if (p.dark) Color(0xffb8452a) else p.warn) else p.enamel, contentColor = Color.White,
            disabledContainerColor = p.zinc, disabledContentColor = p.soft,
        ),
    ) {
        if (busy) {
            CircularProgressIndicator(Modifier.size(20.dp), color = p.soft, strokeWidth = 2.dp)
            Spacer(Modifier.width(12.dp))
        }
        Text(text, style = Type.strong, textAlign = TextAlign.Center)
    }
}

@Composable
fun Quiet(text: String, modifier: Modifier = Modifier, danger: Boolean = false, onClick: () -> Unit) {
    val p = paint
    OutlinedButton(
        onClick, modifier.fillMaxWidth().heightIn(min = 52.dp), shape = RoundedCornerShape(12.dp), border = BorderStroke(1.5.dp, p.line),
        colors = ButtonDefaults.outlinedButtonColors(contentColor = if (danger) p.warn else p.ink),
    ) { Text(text, style = Type.strong, textAlign = TextAlign.Center) }
}

@Composable
fun Tap(text: String, modifier: Modifier = Modifier, onClick: () -> Unit) =
    TextButton(onClick, modifier, colors = ButtonDefaults.textButtonColors(contentColor = paint.link)) { Text(text, style = Type.strong) }

/** The title of a section, with at most one thing to do beside it. */
@Composable
fun Section(title: String, note: String = "", action: String = "", onAction: () -> Unit = {}) {
    Column(Modifier.fillMaxWidth().padding(top = 28.dp, bottom = 10.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(title, Modifier.weight(1f), color = paint.ink, style = Type.head)
            if (action.isNotEmpty()) Tap(action, onClick = onAction)
        }
        if (note.isNotEmpty()) Text(note, color = paint.soft, style = Type.small)
    }
}

/** A sentence that tells how things stand: plain, good, or needing care. */
@Composable
fun Say(text: String, mood: Int = 0, modifier: Modifier = Modifier) {
    val p = paint
    if (mood >= 0) Text(text, modifier.fillMaxWidth(), color = if (mood > 0) p.good else p.soft, style = Type.body)
    else Text(
        text, modifier.fillMaxWidth().clip(RoundedCornerShape(10.dp)).background(p.wash).padding(14.dp),
        color = if (p.dark) p.ink else p.warn, style = Type.body,
    )
}

/** One line of a list: what it is, what it means, and something at the end. */
@Composable
fun Line(
    title: String, note: String = "", icon: ImageVector? = null, danger: Boolean = false, onClick: (() -> Unit)? = null, lead: (@Composable () -> Unit)? = null,
    end: (@Composable RowScope.() -> Unit)? = null,
) {
    val p = paint
    Row(
        Modifier.fillMaxWidth().then(if (onClick != null) Modifier.clickable(onClick = onClick) else Modifier).padding(vertical = 13.dp).heightIn(min = 30.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        if (icon != null) {
            Icon(icon, null, Modifier.size(24.dp), tint = if (danger) p.warn else p.link)
            Spacer(Modifier.width(16.dp))
        }
        if (lead != null) {
            lead()
            Spacer(Modifier.width(14.dp))
        }
        Column(Modifier.weight(1f)) {
            Text(title, color = if (danger) p.warn else p.ink, style = Type.strong)
            if (note.isNotEmpty()) Text(note, color = p.soft, style = Type.small)
        }
        if (end != null) {
            Spacer(Modifier.width(12.dp))
            end()
        }
    }
}

@Composable
fun Rule() = HorizontalDivider(color = paint.line)

/** Lines that belong together, on one raised board. */
@Composable
fun Board(modifier: Modifier = Modifier, content: @Composable ColumnScope.() -> Unit) =
    Column(modifier.fillMaxWidth().clip(RoundedCornerShape(14.dp)).background(paint.lift).padding(horizontal = 16.dp, vertical = 4.dp), content = content)

@Composable
fun AppIcon(pkg: String, size: Dp = 52.dp, faded: Boolean = false) {
    val c = LocalContext.current
    val image: ImageBitmap? by produceState(Apps.cached(pkg), pkg) { value = value ?: withContext(Dispatchers.IO) { Apps.icon(c, pkg) } }
    val i = image
    val m = Modifier.size(size).alpha(if (faded) .45f else 1f)
    if (i != null) Image(i, null, m) else Box(m.clip(RoundedCornerShape(12.dp)).background(paint.zinc))
}

/** A page opened from another: its title and the way back. */
@Composable
fun Bar(title: String, onBack: () -> Unit) {
    Row(Modifier.fillMaxWidth().padding(vertical = 8.dp), verticalAlignment = Alignment.CenterVertically) {
        IconButton(onBack, Modifier.padding(end = 4.dp)) { Icon(Icons.AutoMirrored.Rounded.ArrowBack, "رجوع", tint = paint.ink) }
        Text(title, color = paint.ink, style = Type.head, modifier = Modifier.weight(1f), maxLines = 1, overflow = TextOverflow.Ellipsis)
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun Sheet(onClose: () -> Unit, content: @Composable ColumnScope.() -> Unit) {
    ModalBottomSheet(
        onDismissRequest = onClose, sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true), containerColor = paint.lift, contentColor = paint.ink,
        shape = RoundedCornerShape(topStart = 20.dp, topEnd = 20.dp),
    ) {
        Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState()).padding(horizontal = 22.dp).padding(bottom = 22.dp).navigationBarsPadding(), content = content)
    }
}

@Composable
fun Title(text: String) = Text(text, Modifier.padding(bottom = 8.dp), color = paint.ink, style = Type.head)

@Composable
fun Note(text: String, modifier: Modifier = Modifier) = Text(text, modifier, color = paint.soft, style = Type.small)
