package io.github.vex2137.omnicore.ui.components

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.filled.ContentCopy
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import io.github.vex2137.omnicore.R
import io.github.vex2137.omnicore.ui.theme.LocalOmniPalette
import io.github.vex2137.omnicore.ui.theme.mono
import kotlinx.coroutines.delay

internal sealed interface MarkdownBlock {
    data class Heading(val level: Int, val text: String) : MarkdownBlock

    data class CodeBlock(val language: String, val code: String) : MarkdownBlock

    data class Quote(val text: String) : MarkdownBlock

    data class BulletItem(val marker: String, val text: String) : MarkdownBlock

    data class Paragraph(val text: String) : MarkdownBlock

    data object Divider : MarkdownBlock
}

internal fun parseMarkdownBlocks(raw: String): List<MarkdownBlock> {
    if (raw.isEmpty()) return emptyList()
    val lines = raw.replace("\r\n", "\n").split('\n')
    val blocks = mutableListOf<MarkdownBlock>()
    val paragraph = mutableListOf<String>()

    fun flushParagraph() {
        if (paragraph.isNotEmpty()) {
            blocks.add(MarkdownBlock.Paragraph(paragraph.joinToString("\n")))
            paragraph.clear()
        }
    }

    var i = 0
    while (i < lines.size) {
        val line = lines[i]
        val trimmed = line.trimStart()
        when {
            trimmed.startsWith("```") -> {
                flushParagraph()
                val lang = trimmed.removePrefix("```").trim()
                val codeLines = mutableListOf<String>()
                i++
                while (i < lines.size && !lines[i].trimStart().startsWith("```")) {
                    codeLines.add(lines[i])
                    i++
                }
                blocks.add(MarkdownBlock.CodeBlock(lang, codeLines.joinToString("\n")))
            }
            trimmed.isEmpty() -> flushParagraph()
            trimmed == "---" || trimmed == "***" || trimmed == "___" -> {
                flushParagraph()
                blocks.add(MarkdownBlock.Divider)
            }
            trimmed.startsWith("### ") -> {
                flushParagraph()
                blocks.add(MarkdownBlock.Heading(3, trimmed.removePrefix("### ").trim()))
            }
            trimmed.startsWith("## ") -> {
                flushParagraph()
                blocks.add(MarkdownBlock.Heading(2, trimmed.removePrefix("## ").trim()))
            }
            trimmed.startsWith("# ") -> {
                flushParagraph()
                blocks.add(MarkdownBlock.Heading(1, trimmed.removePrefix("# ").trim()))
            }
            trimmed.startsWith("> ") -> {
                flushParagraph()
                val quoteLines = mutableListOf(trimmed.removePrefix("> "))
                while (i + 1 < lines.size && lines[i + 1].trimStart().startsWith("> ")) {
                    i++
                    quoteLines.add(lines[i].trimStart().removePrefix("> "))
                }
                blocks.add(MarkdownBlock.Quote(quoteLines.joinToString("\n")))
            }
            trimmed.startsWith("- ") || trimmed.startsWith("* ") || trimmed.startsWith("• ") -> {
                flushParagraph()
                blocks.add(MarkdownBlock.BulletItem("•", trimmed.substring(2).trim()))
            }
            ORDERED_LIST_RE.matches(trimmed) -> {
                flushParagraph()
                val match = ORDERED_LIST_RE.matchEntire(trimmed)!!
                blocks.add(MarkdownBlock.BulletItem("${match.groupValues[1]}.", match.groupValues[2]))
            }
            else -> paragraph.add(line)
        }
        i++
    }
    flushParagraph()
    return blocks
}

private val ORDERED_LIST_RE = Regex("^(\\d{1,3})\\.\\s+(.*)$")

internal fun parseInlineMarkdown(
    text: String,
    codeBg: Color,
    codeFg: Color,
): AnnotatedString = buildAnnotatedString {
    var i = 0
    val n = text.length
    while (i < n) {
        when {
            text.startsWith("**", i) -> {
                val end = text.indexOf("**", i + 2)
                if (end > i + 2) {
                    pushStyle(SpanStyle(fontWeight = FontWeight.SemiBold))
                    append(text.substring(i + 2, end))
                    pop()
                    i = end + 2
                } else {
                    append("**")
                    i += 2
                }
            }
            text.startsWith("~~", i) -> {
                val end = text.indexOf("~~", i + 2)
                if (end > i + 2) {
                    pushStyle(SpanStyle(textDecoration = TextDecoration.LineThrough))
                    append(text.substring(i + 2, end))
                    pop()
                    i = end + 2
                } else {
                    append("~~")
                    i += 2
                }
            }
            text[i] == '`' -> {
                val end = text.indexOf('`', i + 1)
                if (end > i + 1) {
                    pushStyle(
                        SpanStyle(
                            fontFamily = FontFamily.Monospace,
                            fontSize = 13.sp,
                            background = codeBg,
                            color = codeFg,
                        )
                    )
                    append(" ${text.substring(i + 1, end)} ")
                    pop()
                    i = end + 1
                } else {
                    append('`')
                    i++
                }
            }
            text[i] == '*' && (i + 1 < n && text[i + 1] != ' ') -> {
                val end = text.indexOf('*', i + 1)
                if (end > i + 1 && text[end - 1] != ' ') {
                    pushStyle(SpanStyle(fontStyle = FontStyle.Italic))
                    append(text.substring(i + 1, end))
                    pop()
                    i = end + 1
                } else {
                    append('*')
                    i++
                }
            }
            else -> {
                append(text[i])
                i++
            }
        }
    }
}

@Composable
fun MarkdownContent(
    text: String,
    modifier: Modifier = Modifier,
    isStreaming: Boolean = false,
    textColor: Color = LocalOmniPalette.current.textPrimary,
    baseStyle: TextStyle = MaterialTheme.typography.bodyLarge,
) {
    val palette = LocalOmniPalette.current
    val blocks = remember(text) { parseMarkdownBlocks(text) }
    val codeBg = if (palette.isDark) Color(0xFF1F2A3F) else Color(0xFFE2E8F0)
    val codeFg = if (palette.isDark) Color(0xFF93C5FD) else Color(0xFF1D4ED8)

    val renderBlocks: @Composable () -> Unit = {
        Column(modifier = modifier, verticalArrangement = Arrangement.spacedBy(8.dp)) {
            blocks.forEach { block ->
                when (block) {
                    is MarkdownBlock.Heading -> {
                        val style =
                            when (block.level) {
                                1 -> MaterialTheme.typography.titleLarge
                                2 -> MaterialTheme.typography.titleMedium
                                else -> MaterialTheme.typography.titleSmall.copy(fontWeight = FontWeight.SemiBold)
                            }
                        Text(
                            text = parseInlineMarkdown(block.text, codeBg, codeFg),
                            style = style,
                            color = textColor,
                            modifier = Modifier.padding(top = 4.dp),
                        )
                    }
                    is MarkdownBlock.Paragraph -> {
                        Text(
                            text = parseInlineMarkdown(block.text, codeBg, codeFg),
                            style = baseStyle,
                            color = textColor,
                        )
                    }
                    is MarkdownBlock.BulletItem -> {
                        Row(
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                            verticalAlignment = Alignment.Top,
                            modifier = Modifier.padding(start = 4.dp),
                        ) {
                            Text(
                                text = block.marker,
                                style = baseStyle.copy(fontWeight = FontWeight.SemiBold),
                                color = palette.accent,
                            )
                            Text(
                                text = parseInlineMarkdown(block.text, codeBg, codeFg),
                                style = baseStyle,
                                color = textColor,
                                modifier = Modifier.weight(1f),
                            )
                        }
                    }
                    is MarkdownBlock.Quote -> {
                        Row(
                            modifier =
                                Modifier.fillMaxWidth()
                                    .clip(RoundedCornerShape(8.dp))
                                    .background(palette.surfaceInput)
                                    .padding(horizontal = 10.dp, vertical = 8.dp),
                            horizontalArrangement = Arrangement.spacedBy(10.dp),
                        ) {
                            Box(
                                modifier =
                                    Modifier.width(3.dp)
                                        .heightIn(min = 18.dp)
                                        .clip(RoundedCornerShape(2.dp))
                                        .background(palette.accent)
                            )
                            Text(
                                text = parseInlineMarkdown(block.text, codeBg, codeFg),
                                style = MaterialTheme.typography.bodyMedium.copy(fontStyle = FontStyle.Italic),
                                color = palette.textSecondary,
                                modifier = Modifier.weight(1f),
                            )
                        }
                    }
                    is MarkdownBlock.CodeBlock -> {
                        CodeBlockCard(language = block.language, code = block.code)
                    }
                    MarkdownBlock.Divider -> {
                        HorizontalDivider(color = palette.border)
                    }
                }
            }
        }
    }

    if (isStreaming) {
        renderBlocks()
    } else {
        SelectionContainer { renderBlocks() }
    }
}

@Suppress("DEPRECATION")
@Composable
private fun CodeBlockCard(language: String, code: String) {
    val palette = LocalOmniPalette.current
    val clipboard = LocalClipboardManager.current
    var copied by remember(code) { mutableStateOf(false) }

    LaunchedEffect(copied) {
        if (copied) {
            delay(1600)
            copied = false
        }
    }

    Surface(
        modifier = Modifier.fillMaxWidth(),
        shape = RoundedCornerShape(12.dp),
        color = palette.codeSurface,
        border = BorderStroke(1.dp, palette.border),
    ) {
        Column {
            Row(
                modifier =
                    Modifier.fillMaxWidth()
                        .background(palette.surfaceElevated.copy(alpha = 0.7f))
                        .padding(horizontal = 12.dp, vertical = 6.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    text = language.ifBlank { "code" },
                    style = MaterialTheme.typography.labelSmall.mono(),
                    color = palette.textMuted,
                    modifier = Modifier.weight(1f),
                )
                TextButton(
                    onClick = {
                        clipboard.setText(AnnotatedString(code))
                        copied = true
                    },
                    contentPadding = PaddingValues(horizontal = 8.dp, vertical = 2.dp),
                    modifier = Modifier.height(28.dp),
                ) {
                    Icon(
                        imageVector = if (copied) Icons.Default.Check else Icons.Default.ContentCopy,
                        contentDescription = stringResource(R.string.copy_code),
                        tint = if (copied) palette.success else palette.textSecondary,
                        modifier = Modifier.size(14.dp),
                    )
                    Spacer(Modifier.width(4.dp))
                    Text(
                        text = stringResource(if (copied) R.string.copied else R.string.copy_code),
                        style = MaterialTheme.typography.labelSmall,
                        color = if (copied) palette.success else palette.textSecondary,
                    )
                }
            }
            HorizontalDivider(color = palette.border)
            Text(
                text = code,
                style = MaterialTheme.typography.bodySmall.mono().copy(lineHeight = 19.sp),
                color = palette.textPrimary,
                modifier =
                    Modifier.fillMaxWidth()
                        .horizontalScroll(rememberScrollState())
                        .padding(12.dp),
            )
        }
    }
}
