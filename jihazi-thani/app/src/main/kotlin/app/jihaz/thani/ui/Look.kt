package app.jihaz.thani.ui

import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Shapes
import androidx.compose.material3.Typography
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.Immutable
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalLayoutDirection
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.Font
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.LayoutDirection
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import app.jihaz.thani.R

/** Enamel house-number plates on a painted wall: the one idea the whole app is drawn from. */
@Immutable
class Paint(
    val dark: Boolean, val wall: Color, val lift: Color, val ink: Color, val soft: Color, val line: Color, val enamel: Color,
    val glow: Color, val zinc: Color, val zincInk: Color, val link: Color, val good: Color, val warn: Color, val wash: Color,
)

private val Day = Paint(
    dark = false, wall = Color(0xffe9edf2), lift = Color(0xfff7f9fb), ink = Color(0xff14213a), soft = Color(0xff546276),
    line = Color(0xffc9d2dd), enamel = Color(0xff15479e), glow = Color(0xff0f3a85), zinc = Color(0xffd3dae3), zincInk = Color(0xff3d4a5e),
    link = Color(0xff15479e), good = Color(0xff1b6e4a), warn = Color(0xffa4341a), wash = Color(0xfffbe9e3),
)
private val Night = Paint(
    dark = true, wall = Color(0xff0f1622), lift = Color(0xff182234), ink = Color(0xffe6ecf5), soft = Color(0xff9aa8bc),
    line = Color(0xff2a3547), enamel = Color(0xff2558b4), glow = Color(0xff3a6fd0), zinc = Color(0xff28344a), zincInk = Color(0xffb6c2d4),
    link = Color(0xff8fb4ff), good = Color(0xff6fcf9f), warn = Color(0xffff9d82), wash = Color(0xff35211c),
)

val LocalPaint = staticCompositionLocalOf { Day }
val paint: Paint @Composable get() = LocalPaint.current

val Plex = FontFamily(
    Font(R.font.plex_regular, FontWeight.Normal), Font(R.font.plex_medium, FontWeight.Medium),
    Font(R.font.plex_semibold, FontWeight.SemiBold), Font(R.font.plex_bold, FontWeight.Bold),
)

/** Narrow figures, the way numbers are stamped on plates. For addresses only. */
val Figures = FontFamily(Font(R.font.barlow_medium, FontWeight.Medium), Font(R.font.barlow_semibold, FontWeight.SemiBold))

private fun plex(size: Int, line: Int, weight: FontWeight = FontWeight.Normal) =
    TextStyle(fontFamily = Plex, fontSize = size.sp, lineHeight = line.sp, fontWeight = weight)

object Type {
    val screen = plex(24, 36, FontWeight.Bold)
    val head = plex(18, 28, FontWeight.SemiBold)
    val body = plex(16, 27)
    val strong = plex(16, 27, FontWeight.SemiBold)
    val small = plex(14, 23)
    val tiny = plex(12, 18, FontWeight.Medium)
    val number = plex(64, 76, FontWeight.Bold)
    val figure = TextStyle(fontFamily = Figures, fontSize = 28.sp, lineHeight = 34.sp, fontWeight = FontWeight.SemiBold)
    val figureSmall = TextStyle(fontFamily = Figures, fontSize = 18.sp, lineHeight = 24.sp, fontWeight = FontWeight.Medium)
}

private val material = Typography(
    displayLarge = Type.number, displayMedium = Type.number, displaySmall = Type.screen, headlineLarge = Type.screen,
    headlineMedium = Type.screen, headlineSmall = Type.head, titleLarge = Type.head, titleMedium = Type.strong, titleSmall = Type.strong,
    bodyLarge = Type.body, bodyMedium = Type.small, bodySmall = Type.small, labelLarge = Type.strong, labelMedium = Type.tiny, labelSmall = Type.tiny,
)

@Composable
fun Look(content: @Composable () -> Unit) {
    val dark = isSystemInDarkTheme()
    val p = if (dark) Night else Day
    val base = if (dark) darkColorScheme() else lightColorScheme()
    val scheme = base.copy(
        primary = if (dark) p.link else p.enamel, onPrimary = if (dark) p.wall else Color.White, primaryContainer = p.enamel, onPrimaryContainer = Color.White,
        secondary = p.link, secondaryContainer = p.zinc, onSecondaryContainer = p.ink, background = p.wall, onBackground = p.ink,
        surface = p.wall, onSurface = p.ink, surfaceVariant = p.zinc, onSurfaceVariant = p.soft, surfaceContainerLowest = p.lift,
        surfaceContainerLow = p.lift, surfaceContainer = p.lift, surfaceContainerHigh = p.lift, surfaceContainerHighest = p.zinc,
        outline = p.line, outlineVariant = p.line, error = p.warn, onError = if (dark) p.wall else Color.White, errorContainer = p.wash, onErrorContainer = p.warn,
        surfaceTint = Color.Transparent,
    )
    CompositionLocalProvider(LocalPaint provides p, LocalLayoutDirection provides LayoutDirection.Rtl) {
        MaterialTheme(
            colorScheme = scheme, typography = material,
            shapes = Shapes(
                extraSmall = RoundedCornerShape(6.dp), small = RoundedCornerShape(8.dp), medium = RoundedCornerShape(12.dp),
                large = RoundedCornerShape(16.dp), extraLarge = RoundedCornerShape(20.dp),
            ),
            content = content,
        )
    }
}

private val DIGITS = "٠١٢٣٤٥٦٧٨٩"

/** Numbers on plates are written the way they are on the street here. */
fun Int.plate(): String = toString().map { if (it in '0'..'9') DIGITS[it - '0'] else it }.joinToString("")
