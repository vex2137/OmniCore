package io.github.vex2137.omnicore.ui.theme

import android.app.Activity
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.Immutable
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.view.WindowCompat

@Immutable
data class OmniPalette(
    val isDark: Boolean,
    val canvas: Color,
    val surface: Color,
    val surfaceElevated: Color,
    val surfaceInput: Color,
    val border: Color,
    val borderStrong: Color,
    val textPrimary: Color,
    val textSecondary: Color,
    val textMuted: Color,
    val accent: Color,
    val accentIndigo: Color,
    val accentSoft: Color,
    val success: Color,
    val successSoft: Color,
    val warning: Color,
    val warningSoft: Color,
    val danger: Color,
    val dangerSoft: Color,
    val userBubble: Color,
    val userBubbleBorder: Color,
    val assistantBubble: Color,
    val codeSurface: Color,
)

val DarkOmniPalette =
    OmniPalette(
        isDark = true,
        canvas = Color(0xFF0B0F17),
        surface = Color(0xFF101622),
        surfaceElevated = Color(0xFF151C2C),
        surfaceInput = Color(0xFF0E131E),
        border = Color(0xFF1E273B),
        borderStrong = Color(0xFF31405C),
        textPrimary = Color(0xFFEEF2F8),
        textSecondary = Color(0xFFA2B0C6),
        textMuted = Color(0xFF76859F),
        accent = Color(0xFF3B82F6),
        accentIndigo = Color(0xFF6366F1),
        accentSoft = Color(0x263B82F6),
        success = Color(0xFF10B981),
        successSoft = Color(0x2410B981),
        warning = Color(0xFFF59E0B),
        warningSoft = Color(0x24F59E0B),
        danger = Color(0xFFEF4444),
        dangerSoft = Color(0x24EF4444),
        userBubble = Color(0xFF1D3557),
        userBubbleBorder = Color(0xFF2D4F7C),
        assistantBubble = Color(0xFF131A28),
        codeSurface = Color(0xFF090D14),
    )

val LightOmniPalette =
    OmniPalette(
        isDark = false,
        canvas = Color(0xFFF4F6FA),
        surface = Color(0xFFFFFFFF),
        surfaceElevated = Color(0xFFFFFFFF),
        surfaceInput = Color(0xFFF8FAFD),
        border = Color(0xFFD8E0EC),
        borderStrong = Color(0xFFB8C5DA),
        textPrimary = Color(0xFF0F172A),
        textSecondary = Color(0xFF475569),
        textMuted = Color(0xFF64748B),
        accent = Color(0xFF2563EB),
        accentIndigo = Color(0xFF4F46E5),
        accentSoft = Color(0x1E2563EB),
        success = Color(0xFF059669),
        successSoft = Color(0x1E059669),
        warning = Color(0xFFD97706),
        warningSoft = Color(0x1ED97706),
        danger = Color(0xFFDC2626),
        dangerSoft = Color(0x1ADC2626),
        userBubble = Color(0xFFDBEAFE),
        userBubbleBorder = Color(0xFFBFDBFE),
        assistantBubble = Color(0xFFFFFFFF),
        codeSurface = Color(0xFFF1F5F9),
    )

val LocalOmniPalette = staticCompositionLocalOf { DarkOmniPalette }

val OmniShapes =
    Shapes(
        small = RoundedCornerShape(10.dp),
        medium = RoundedCornerShape(14.dp),
        large = RoundedCornerShape(16.dp),
        extraLarge = RoundedCornerShape(24.dp),
    )

val OmniTypography =
    Typography(
        headlineMedium =
            TextStyle(
                fontWeight = FontWeight.SemiBold,
                fontSize = 24.sp,
                lineHeight = 30.sp,
                letterSpacing = (-0.3).sp,
            ),
        headlineSmall =
            TextStyle(
                fontWeight = FontWeight.SemiBold,
                fontSize = 20.sp,
                lineHeight = 26.sp,
                letterSpacing = (-0.2).sp,
            ),
        titleLarge =
            TextStyle(
                fontWeight = FontWeight.SemiBold,
                fontSize = 18.sp,
                lineHeight = 24.sp,
            ),
        titleMedium =
            TextStyle(
                fontWeight = FontWeight.SemiBold,
                fontSize = 15.sp,
                lineHeight = 21.sp,
            ),
        titleSmall =
            TextStyle(
                fontWeight = FontWeight.Medium,
                fontSize = 13.sp,
                lineHeight = 18.sp,
            ),
        bodyLarge =
            TextStyle(
                fontWeight = FontWeight.Normal,
                fontSize = 15.sp,
                lineHeight = 22.sp,
            ),
        bodyMedium =
            TextStyle(
                fontWeight = FontWeight.Normal,
                fontSize = 14.sp,
                lineHeight = 20.sp,
            ),
        bodySmall =
            TextStyle(
                fontWeight = FontWeight.Normal,
                fontSize = 12.sp,
                lineHeight = 17.sp,
            ),
        labelLarge =
            TextStyle(
                fontWeight = FontWeight.SemiBold,
                fontSize = 13.sp,
                lineHeight = 18.sp,
            ),
        labelMedium =
            TextStyle(
                fontWeight = FontWeight.Medium,
                fontSize = 12.sp,
                lineHeight = 16.sp,
            ),
        labelSmall =
            TextStyle(
                fontWeight = FontWeight.Medium,
                fontSize = 11.sp,
                lineHeight = 14.sp,
            ),
    )

fun TextStyle.tabular(): TextStyle = copy(fontFeatureSettings = "tnum")

fun TextStyle.mono(): TextStyle = copy(fontFamily = FontFamily.Monospace)

@Composable
fun OmniTheme(darkTheme: Boolean, content: @Composable () -> Unit) {
    val palette = if (darkTheme) DarkOmniPalette else LightOmniPalette
    val colorScheme =
        if (darkTheme) {
            darkColorScheme(
                primary = palette.accent,
                onPrimary = Color.White,
                primaryContainer = Color(0xFF1D3557),
                onPrimaryContainer = palette.textPrimary,
                secondary = palette.accentIndigo,
                onSecondary = Color.White,
                secondaryContainer = palette.userBubble,
                onSecondaryContainer = palette.textPrimary,
                tertiary = palette.success,
                onTertiary = Color.White,
                background = palette.canvas,
                onBackground = palette.textPrimary,
                surface = palette.surface,
                onSurface = palette.textPrimary,
                surfaceVariant = palette.surfaceElevated,
                onSurfaceVariant = palette.textSecondary,
                surfaceContainer = palette.surfaceElevated,
                surfaceContainerHigh = Color(0xFF1B2436),
                surfaceContainerLow = palette.surface,
                outline = palette.borderStrong,
                outlineVariant = palette.border,
                error = palette.danger,
                onError = Color.White,
                errorContainer = Color(0xFF2B1419),
                onErrorContainer = Color(0xFFFCA5A5),
            )
        } else {
            lightColorScheme(
                primary = palette.accent,
                onPrimary = Color.White,
                primaryContainer = Color(0xFFDBEAFE),
                onPrimaryContainer = Color(0xFF1E3A8A),
                secondary = palette.accentIndigo,
                onSecondary = Color.White,
                secondaryContainer = palette.userBubble,
                onSecondaryContainer = palette.textPrimary,
                tertiary = palette.success,
                onTertiary = Color.White,
                background = palette.canvas,
                onBackground = palette.textPrimary,
                surface = palette.surface,
                onSurface = palette.textPrimary,
                surfaceVariant = Color(0xFFE9EFF8),
                onSurfaceVariant = palette.textSecondary,
                surfaceContainer = palette.surfaceElevated,
                surfaceContainerHigh = Color(0xFFEFF3FA),
                surfaceContainerLow = palette.surfaceInput,
                outline = palette.borderStrong,
                outlineVariant = palette.border,
                error = palette.danger,
                onError = Color.White,
                errorContainer = Color(0xFFFEE2E2),
                onErrorContainer = Color(0xFF991B1B),
            )
        }

    val view = LocalView.current
    if (!view.isInEditMode) {
        SideEffect {
            val window = (view.context as? Activity)?.window ?: return@SideEffect
            val insetsController = WindowCompat.getInsetsController(window, view)
            insetsController.isAppearanceLightStatusBars = !darkTheme
            insetsController.isAppearanceLightNavigationBars = !darkTheme
        }
    }

    CompositionLocalProvider(LocalOmniPalette provides palette) {
        MaterialTheme(
            colorScheme = colorScheme,
            typography = OmniTypography,
            shapes = OmniShapes,
            content = content,
        )
    }
}

@Composable
fun OmniCard(
    modifier: Modifier = Modifier,
    containerColor: Color = LocalOmniPalette.current.surfaceElevated,
    borderColor: Color = LocalOmniPalette.current.border,
    cornerRadius: Dp = 16.dp,
    contentPadding: PaddingValues = PaddingValues(16.dp),
    content: @Composable ColumnScope.() -> Unit,
) {
    Surface(
        modifier = modifier.fillMaxWidth(),
        shape = RoundedCornerShape(cornerRadius),
        color = containerColor,
        border = BorderStroke(1.dp, borderColor),
    ) {
        Column(
            modifier = Modifier.padding(contentPadding),
            verticalArrangement = Arrangement.spacedBy(12.dp),
            content = content,
        )
    }
}

@Composable
fun OmniSectionHeader(
    title: String,
    icon: ImageVector? = null,
    modifier: Modifier = Modifier,
    trailing: (@Composable () -> Unit)? = null,
) {
    val p = LocalOmniPalette.current
    Row(
        modifier = modifier.fillMaxWidth(),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        if (icon != null) {
            Icon(
                imageVector = icon,
                contentDescription = null,
                tint = p.accent,
                modifier = Modifier.size(18.dp),
            )
        }
        Text(
            text = title,
            style = MaterialTheme.typography.titleMedium,
            color = p.textPrimary,
            modifier = Modifier.weight(1f),
        )
        trailing?.invoke()
    }
}

@Composable
fun StatusPill(
    label: String,
    dotColor: Color,
    backgroundColor: Color,
    textColor: Color = dotColor,
    modifier: Modifier = Modifier,
    onClick: (() -> Unit)? = null,
    enabled: Boolean = true,
) {
    val content: @Composable () -> Unit = {
        Row(
            modifier = Modifier.padding(horizontal = 10.dp, vertical = 6.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Box(
                modifier = Modifier.size(7.dp).clip(CircleShape).background(dotColor)
            )
            Text(
                text = label,
                style = MaterialTheme.typography.labelMedium,
                color = textColor,
                maxLines = 1,
            )
        }
    }
    if (onClick != null) {
        Surface(
            onClick = onClick,
            enabled = enabled,
            modifier = modifier,
            shape = RoundedCornerShape(999.dp),
            color = backgroundColor,
            border = BorderStroke(1.dp, dotColor.copy(alpha = 0.35f)),
            content = content,
        )
    } else {
        Surface(
            modifier = modifier,
            shape = RoundedCornerShape(999.dp),
            color = backgroundColor,
            border = BorderStroke(1.dp, dotColor.copy(alpha = 0.35f)),
            content = content,
        )
    }
}

@Composable
fun BadgeChip(
    text: String,
    modifier: Modifier = Modifier,
    containerColor: Color = LocalOmniPalette.current.surfaceInput,
    contentColor: Color = LocalOmniPalette.current.textSecondary,
    borderColor: Color = LocalOmniPalette.current.border,
) {
    Surface(
        modifier = modifier,
        shape = RoundedCornerShape(8.dp),
        color = containerColor,
        border = BorderStroke(1.dp, borderColor),
    ) {
        Text(
            text = text,
            style = MaterialTheme.typography.labelSmall.tabular(),
            color = contentColor,
            maxLines = 1,
            modifier = Modifier.padding(horizontal = 8.dp, vertical = 4.dp),
        )
    }
}
