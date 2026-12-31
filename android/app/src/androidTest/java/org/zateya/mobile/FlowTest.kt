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

  @Test fun recordingReceiptAfterTwoQuestions() {
    val store = Store.get(ui.activity)
    for (saved in listOf(false, true)) {
      val chat = runBlocking { store.newChat() }
      store.transaction {
        val recording = Turn("rec-$chat", chat, "recording", state = "question", questionId = "q1")
        val first = Turn("first-$chat", chat, "text", answerTo = "q1")
        val last = Turn("last-$chat", chat, "text", answerTo = "q2")
        insert(recording)
        insert(first)
        accept(first.copy(state = "question", questionId = "q2", resolvedQuestion = "q1",
          resolvedSource = recording.id))
        assertEquals("closed", turn(recording.id).state)
        assertFalse(turn(recording.id).noteSaved)
        insert(last)
        accept(last.copy(state = "ready", noteSaved = true, resolvedQuestion = "q2",
          resolvedSource = recording.id, sourceSaved = saved))
        assertEquals(saved, turn(recording.id).noteSaved)
        assertEquals("closed", turn(first.id).state)
        assertFalse(turn(first.id).noteSaved)
      }
    }
  }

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

  @Test fun settingsShowInstalledAppVersion() {
    val context = ui.activity
    val store = Store.get(context)
    @Suppress("DEPRECATION")
    val versionName = checkNotNull(context.packageManager.getPackageInfo(context.packageName, 0).versionName)

    ui.setContent { SettingsScreen(Snapshot(null, emptyList()), store, true) {} }

    ui.onNodeWithText("Версия $versionName").performScrollTo().assertIsDisplayed()
  }

  @Test fun passwordIsDefaultAndNeverReusedAsDeviceToken() {
    val store = Store.get(ui.activity)
    ui.setContent { SettingsScreen(Snapshot(null, emptyList()), store, true) {} }
    ui.onNodeWithText("https://zateya.nayg.ru").assertExists()
    ui.onNodeWithText("Логин").performTextInput("user")
    ui.onNodeWithText("Пароль").performTextInput("password")
    ui.onNodeWithText("Войти").assertIsEnabled()
    ui.onNodeWithText("Войти по токену").performScrollTo().performClick()
    ui.onNodeWithText("ID устройства").performTextInput("phone")
    ui.onNodeWithText("Войти").assertIsNotEnabled()
    ui.onNodeWithText("Токен телефона").performTextInput("token")
    ui.onNodeWithText("Войти").assertIsEnabled()
    ui.onNodeWithText("Войти по паролю").performScrollTo().performClick()
    ui.onNodeWithText("Войти").assertIsNotEnabled()
  }

  @Test fun emptyOfflineChatCanBeBoundAfterConnecting() {
    val profile = Profile("p", "https://a.example", "phone")
    val state = Snapshot(profile, listOf(Conversation("empty", null)))
    ui.setContent { SettingsScreen(state, Store.get(ui.activity), true) {} }
    ui.onNodeWithText("Привязать диалоги с телефона (1)").performClick()
    ui.onNodeWithText("Привязать диалоги?").assertIsDisplayed()
    ui.onNodeWithText("Оставить на телефоне").performClick()
  }

  @Test fun liveIsExplicitAndCanBeStoppedAndReopened() {
    val store = Store.get(ui.activity)
    val speaking = mutableStateOf(false)
    val active = mutableStateOf(false)
    ui.setContent {
      val actions = Actions(store, rememberCoroutineScope())
      ChatScreen(emptyList(), "chat", false, actions, 0, true) { active.value = true }
      if (active.value) LivePanel("Поездка", if (speaking.value) "Затея говорит" else "Слушаю") {
        active.value = false
      }
    }
    ui.onNodeWithContentDescription("Записать сообщение").assertDoesNotExist()
    ui.onNodeWithText("Слушаю").assertDoesNotExist()
    repeat(2) {
      ui.onNodeWithContentDescription("Начать Live").performClick()
      ui.onNodeWithText("Слушаю").assertIsDisplayed()
      ui.runOnIdle { speaking.value = true }
      ui.onNodeWithText("Затея говорит").assertIsDisplayed()
      ui.onNodeWithText("Завершить").performClick()
      ui.onNodeWithText("Затея говорит").assertDoesNotExist()
      ui.runOnIdle { speaking.value = false }
    }
  }

  @Test fun recoveryAndConversation() {
    val context = ui.activity
    val store = Store.get(context)
    val file = CaptureFiles.create(context, null)
    file.writeBytes(ByteArray(32001))
    runBlocking {
      CaptureFiles.recover(context, store)
      CaptureFiles.recover(context, store)
    }
    fun snapshot() = runBlocking { store.state.first() }
    val start = snapshot()
    val original = start.turns.single { it.path == file.path }
    assertEquals("draft", original.state)
    runBlocking { assertTrue(runCatching { store.liveGateway(original.conversationId) }.isFailure) }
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
    ui.onNodeWithContentDescription("Начать Live").performClick()
    ui.onNodeWithText("Для Live подключите диалог к серверу в настройках").assertExists()
    ui.onNodeWithText("Слушаю").assertDoesNotExist()
    ui.onNodeWithContentDescription("К диалогам").performClick()
    ui.onNodeWithContentDescription("Новый диалог").performClick()
    ui.waitUntil(5000) { snapshot().conversations.size == start.conversations.size + 1 }
  }
}
