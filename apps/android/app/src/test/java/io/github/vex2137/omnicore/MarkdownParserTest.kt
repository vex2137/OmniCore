package io.github.vex2137.omnicore

import androidx.compose.ui.graphics.Color
import io.github.vex2137.omnicore.ui.components.MarkdownBlock
import io.github.vex2137.omnicore.ui.components.parseInlineMarkdown
import io.github.vex2137.omnicore.ui.components.parseMarkdownBlocks
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class MarkdownParserTest {
    @Test
    fun parsesHeadingsListsQuotesAndCodeBlocksIncludingStreamingFence() {
        val sample =
            """
            # Title
            Hello **world** with `code`.

            - First item
            1. Numbered item
            > Quoted note

            ```kotlin
            fun greet() = println("hi")
            ```

            ```python
            def streaming_partial():
            """.trimIndent()

        val blocks = parseMarkdownBlocks(sample)
        assertTrue(blocks[0] is MarkdownBlock.Heading)
        assertEquals("Title", (blocks[0] as MarkdownBlock.Heading).text)
        assertTrue(blocks[1] is MarkdownBlock.Paragraph)
        assertTrue(blocks[2] is MarkdownBlock.BulletItem)
        assertEquals("•", (blocks[2] as MarkdownBlock.BulletItem).marker)
        assertTrue(blocks[3] is MarkdownBlock.BulletItem)
        assertEquals("1.", (blocks[3] as MarkdownBlock.BulletItem).marker)
        assertTrue(blocks[4] is MarkdownBlock.Quote)
        val kotlinCode = blocks[5] as MarkdownBlock.CodeBlock
        assertEquals("kotlin", kotlinCode.language)
        assertEquals("fun greet() = println(\"hi\")", kotlinCode.code)
        val streamingCode = blocks[6] as MarkdownBlock.CodeBlock
        assertEquals("python", streamingCode.language)
        assertEquals("def streaming_partial():", streamingCode.code)
    }

    @Test
    fun inlineMarkdownFormatsBoldItalicCodeWithoutDroppingText() {
        val styled = parseInlineMarkdown("Use **bold**, *italic*, and `val x = 1`.", Color.Gray, Color.Blue)
        assertEquals("Use bold, italic, and  val x = 1 .", styled.text)
        assertTrue(styled.spanStyles.size >= 3)
    }

    @Test
    fun downloadByteFormatterProducesCleanHumanReadableUnits() {
        assertEquals("0 B", formatDownloadBytes(0L))
        assertEquals("512 B", formatDownloadBytes(512L))
        assertTrue(formatDownloadBytes(2048L).endsWith("KB"))
        assertTrue(formatDownloadBytes(5L * 1024 * 1024).endsWith("MB"))
        assertTrue(formatDownloadBytes(5_629_111_584L).endsWith("GB"))
    }
}
