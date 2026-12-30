package org.zateya.mobile

import androidx.activity.ComponentActivity
import androidx.compose.runtime.MutableState
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test

class FlowTest {
  @get:Rule val ui = createAndroidComposeRule<ComponentActivity>()

  @Test fun audioHeaderAndSeeking() {
    val file = java.io.File.createTempFile("test", ".pcm", ui.activity.cacheDir)
    try {
      file.writeBytes(byteArrayOf(1, 2, 3, 4))
      PcmSource(file).use { wav ->
        assertEquals(48L, wav.getSize())
        val data = ByteArray(64)
        assertEquals(48, wav.readAt(0, data, 0, 64))
        assertEquals("RIFF", data.decodeToString(0, 4))
        assertEquals("WAVE", data.decodeToString(8, 12))
        assertEquals(4, wav.readAt(42, data, 3, 4))
        assertArrayEquals(byteArrayOf(0, 0, 1, 2), data.copyOfRange(3, 7))
        assertEquals(1, wav.readAt(47, data, 0, 4))
        assertEquals(-1, wav.readAt(48, data, 0, 4))
      }
    } finally {
      file.delete()
    }
  }

  @Test fun pretypedTextDoesNotAnswerNewQuestion() {
    val store = Store.get(ui.activity)
    val chat = runBlocking { store.newChat() }
    val turns: MutableState<List<Turn>> = mutableStateOf(emptyList())
    ui.setContent {
      val actions = Actions(store, rememberCoroutineScope())
      ChatScreen(turns.value, chat, true, actions, System.currentTimeMillis(), true, {})
    }
    val send = ui.onNodeWithContentDescription("Отправить")
    ui.onNode(hasSetTextAction()).performTextInput("да")
    send.assertIsEnabled()
    val question = Turn("source", chat, "text", state = "question", text = "В поездку",
      questionId = "q", questionText = "Сохранить?", expiresAt = System.currentTimeMillis() + 60_000)
    ui.runOnIdle { turns.value = listOf(question) }
    send.assertIsNotEnabled()
    ui.onNodeWithText("Ответить на вопрос").performClick()
    send.assertIsEnabled()
    ui.runOnIdle { turns.value = listOf(question.copy(expiresAt = 0)) }
    send.assertIsNotEnabled()
    ui.onNodeWithText("Продолжить").performClick()
    send.assertIsEnabled()
  }

  @Test fun recoveryAndConversation() {
    val context = ui.activity
    val store = Store.get(context)
    val file = CaptureFiles.create(context, null, null)
    file.writeBytes(ByteArray(32001))
    runBlocking {
      CaptureFiles.recover(context, store)
      CaptureFiles.recover(context, store)
    }
    fun snapshot() = runBlocking { store.state.first() }
    val start = snapshot()
    val original = start.turns.single { it.path == file.path }
    assertEquals("draft", original.state)
    assertEquals(32000L, file.length())
    val conversation = original.conversationId
    ui.setContent {
      val state by store.state.collectAsStateWithLifecycle(start)
      // Simulate an existing result without configuring credentials or networking.
      val ready = state.copy(turns = state.turns.map {
        if (it.id == original.id) it.copy(state = "ready", text = "Алтай", reply = "Готово") else it
      })
      Zateya(ready, store, rememberCoroutineScope(), microphoneDenied = true)
    }
    fun click(text: String) = ui.onAllNodesWithText(text).onFirst().performScrollTo().performClick()
    ui.onNodeWithText("Микрофон недоступен", substring = true).assertExists()
    repeat(2) {
      click("Обсудить")
      ui.onNodeWithText("Готово").assertExists()
      ui.onNodeWithContentDescription("К записи").performClick()
    }
    assertEquals(start.conversations.size, snapshot().conversations.size)
    assertEquals(start.turns, snapshot().turns)
    click("Обсудить")
    ui.onNode(hasSetTextAction()).performTextInput("Куда поехать?")
    ui.onNodeWithContentDescription("Отправить").performClick()
    ui.waitUntil(5000) { snapshot().turns.any { it.text == "Куда поехать?" && it.conversationId == conversation } }
    ui.onNodeWithContentDescription("К диалогам").performClick()
    ui.onNodeWithContentDescription("Новый диалог").performClick()
    ui.waitUntil(5000) { snapshot().conversations.size == start.conversations.size + 1 }
  }
}
