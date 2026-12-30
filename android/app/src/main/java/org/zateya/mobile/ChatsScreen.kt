package org.zateya.mobile

import androidx.compose.animation.core.*
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import kotlinx.coroutines.CancellationException
import kotlin.math.sin
import kotlinx.coroutines.launch

internal fun List<Turn>.chatTitle() = firstOrNull()?.let { turn ->
  turn.text.take(72).ifBlank {
    if (turn.kind == "recording") "Запись от ${turn.createdAt.stamp()}" else "Новый диалог"
  }
} ?: "Новый диалог"

@Composable
internal fun ChatsScreen(state: Snapshot, now: Long, open: (String) -> Unit) {
  val turns = state.turns.groupBy { it.conversationId }
  val chats = state.conversations.filter { it.visible }.sortedByDescending {
    turns[it.id]?.lastOrNull()?.createdAt ?: it.createdAt
  }
  LazyColumn(
    contentPadding = PaddingValues(16.dp),
    verticalArrangement = Arrangement.spacedBy(10.dp)
  ) {
    if (chats.isEmpty()) item {
      Text("Нажмите «＋», чтобы начать диалог, или выберите «Обсудить» в записи.")
    }
    items(chats, key = { it.id }) { conversation ->
      val messages = turns[conversation.id].orEmpty()
      val first = messages.firstOrNull()
      val last = messages.lastOrNull()
      val recording = first?.kind == "recording"
      Surface(onClick = { open(conversation.id) }, shape = RoundedCornerShape(20.dp)) {
        Row(Modifier.fillMaxWidth().padding(16.dp), verticalAlignment = Alignment.CenterVertically) {
          Icon(if (recording) Icons.Rounded.GraphicEq else Icons.Rounded.Forum, null,
            tint = MaterialTheme.colorScheme.primary)
          Spacer(Modifier.width(14.dp))
          Column(Modifier.weight(1f)) {
            Text(messages.chatTitle(), style = MaterialTheme.typography.titleMedium,
              maxLines = 1, overflow = TextOverflow.Ellipsis)
            if (recording) Text("Из записи · ${first?.duration()}", style = MaterialTheme.typography.bodySmall)
            if (last != null) TurnStatus(last, now, conversation.profileId == null)
          }
          Text((last?.createdAt ?: conversation.createdAt).stamp(), style = MaterialTheme.typography.bodySmall)
        }
      }
    }
  }
}

@Composable
internal fun ChatScreen(
  turns: List<Turn>, conversationId: String, local: Boolean, actions: Actions, now: Long,
  canTalk: Boolean, startLive: () -> Unit
) {
  val question = turns.lastOrNull { it.hasQuestion() && it.expiresAt > now }
  val expired = turns.lastOrNull()?.let { it.hasQuestion() && it.expiresAt <= now } == true
  val list = rememberLazyListState()
  val scope = rememberCoroutineScope()
  var text by remember { mutableStateOf("") }
  var sending by remember { mutableStateOf(false) }
  var answering by remember { mutableStateOf<String?>(null) }
  val answer = question?.questionId?.takeIf { it == answering }
  val valid = text.isNotBlank() && text.codePointCount(0, text.length) <= 4000
  LaunchedEffect(turns.size) {
    if (turns.isNotEmpty()) list.scrollToItem(turns.lastIndex)
  }
  Column(Modifier.fillMaxSize()) {
    LazyColumn(
      state = list,
      modifier = Modifier.weight(1f).fillMaxWidth(),
      contentPadding = PaddingValues(16.dp),
      verticalArrangement = Arrangement.spacedBy(16.dp)
    ) {
      if (turns.isEmpty()) item { Text("Напишите сообщение или начните разговор в Live.") }
      items(turns, key = { it.id }) { turn ->
        Column(Modifier.fillMaxWidth()) {
          Surface(color = MaterialTheme.colorScheme.primaryContainer, shape = RoundedCornerShape(18.dp),
            modifier = Modifier.padding(start = 16.dp).align(Alignment.End)) {
            Column(Modifier.padding(horizontal = 16.dp, vertical = 10.dp)) {
              Text("Вы · ${turn.createdAt.stamp()}", style = MaterialTheme.typography.labelMedium)
              if (turn.path != null) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                  PlayButton(turn, actions)
                  Text(turn.duration(), style = MaterialTheme.typography.bodySmall)
                }
              }
              if (turn.text.isNotBlank()) {
                if (turn.kind == "text") Text(turn.text) else Section("Расшифровка", turn.text)
              }
              TurnStatus(turn, now, local)
              if (turn.state == "draft") DraftButtons(turn, actions, question)
            }
          }
          if (turn.reply.isNotBlank() || turn.hasQuestion()) {
            Spacer(Modifier.height(8.dp))
            Surface(shape = RoundedCornerShape(18.dp), modifier = Modifier.padding(end = 16.dp)) {
              Column(Modifier.padding(start = 16.dp, end = 16.dp, bottom = 12.dp)) {
                Section(if (turn.kind == "recording") "Затея · Ответ на запись" else "Затея", turn.reply)
                if (turn.hasQuestion() && turn.questionText != turn.reply) Text(turn.questionText)
                if (turn.audioReady) PlayButton(turn, actions, true)
              }
            }
          }
        }
      }
    }
    Surface {
      Column(Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 8.dp)) {
        if (question != null) {
          Text(question.questionText.ifBlank { question.reply }, maxLines = 2,
            overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.bodyMedium)
          TextButton({ answering = if (answer == null) question.questionId else null }) {
            Text(if (answer == null) "Ответить на вопрос" else "Отменить ответ")
          }
        } else if (answering != null || expired) {
          Text("Вопрос закрыт или истёк. Продолжите обычным сообщением.",
            style = MaterialTheme.typography.bodySmall)
          if (answering != null) TextButton({ answering = null }) { Text("Продолжить") }
        }
        Row(verticalAlignment = Alignment.CenterVertically) {
          OutlinedTextField(text, { text = it }, Modifier.weight(1f),
            enabled = !sending, placeholder = { Text(if (answer != null) "Ответ…" else "Сообщение…") },
            maxLines = 4, shape = RoundedCornerShape(22.dp), isError = text.isNotBlank() && !valid)
          Spacer(Modifier.width(6.dp))
          FilledTonalButton(onClick = startLive, enabled = canTalk && !sending,
            contentPadding = PaddingValues(horizontal = 10.dp)) {
            Icon(Icons.Rounded.GraphicEq, "Начать Live", Modifier.size(20.dp))
            Spacer(Modifier.width(4.dp))
            Text("Live")
          }
          FilledIconButton(
            enabled = valid && !sending && (answer != null || (question == null && answering == null)),
            onClick = {
              if (sending) return@FilledIconButton
              sending = true
              scope.launch {
                try {
                  actions.store.text(conversationId, text, answer)
                  text = ""
                  answering = null
                } catch (_: Exception) {
                  RecorderService.message.value = "Сообщение не отправлено. Проверьте состояние вопроса."
                } finally {
                  sending = false
                }
              }
            }
          ) { Icon(Icons.Rounded.ArrowUpward, "Отправить") }
        }
        if (text.isNotBlank() && !valid) Text("Не более 4000 символов", color = MaterialTheme.colorScheme.error)
      }
    }
  }
}

@Composable
internal fun LiveChat(store: Store, conversationId: String, title: String, close: () -> Unit) {
  val context = LocalContext.current
  val scope = rememberCoroutineScope()
  var status by remember { mutableStateOf("Подключение…") }
  val lifecycle = LocalLifecycleOwner.current.lifecycle
  DisposableEffect(conversationId, lifecycle) {
    var session: LiveSession? = null
    val job = scope.launch {
      try {
        if (!lifecycle.currentState.isAtLeast(Lifecycle.State.STARTED)) {
          close()
          return@launch
        }
        val gateway = store.liveGateway(conversationId)
        session = LiveSession(context, gateway, conversationId,
          onStatus = { status = it },
          onUnauthorized = gateway.onUnauthorized,
          onEnd = { error ->
            if (error != null) RecorderService.message.value = error
            close()
          })
        session?.start()
      } catch (e: CancellationException) {
        throw e
      } catch (_: Exception) {
        RecorderService.message.value = "Live недоступен. Проверьте подключение и профиль."
        close()
      }
    }
    fun release() {
      job.cancel()
      session?.close()
      session = null
    }
    val observer = LifecycleEventObserver { _, event ->
      if (event == Lifecycle.Event.ON_STOP) {
        release()
        close()
      }
    }
    lifecycle.addObserver(observer)
    onDispose {
      lifecycle.removeObserver(observer)
      release()
    }
  }
  LivePanel(title, status, close)
}

@Composable
internal fun LivePanel(title: String, status: String, close: () -> Unit) {
  Dialog(onDismissRequest = close, properties = DialogProperties(usePlatformDefaultWidth = false)) {
    val view = LocalView.current
    DisposableEffect(view) {
      val previous = view.keepScreenOn
      view.keepScreenOn = true
      onDispose { view.keepScreenOn = previous }
    }
    val colors = MaterialTheme.colorScheme
    val speaking = status == "Затея говорит"
    val connecting = status == "Подключение…"
    Surface(Modifier.fillMaxSize(), color = colors.background) {
      Column(Modifier.safeDrawingPadding().padding(24.dp), horizontalAlignment = Alignment.CenterHorizontally) {
        Text("Затея · Live", style = MaterialTheme.typography.titleMedium, color = colors.primary)
        Text(title, maxLines = 1, overflow = TextOverflow.Ellipsis)
        val phase by rememberInfiniteTransition(label = "live").animateFloat(
          initialValue = 0f, targetValue = 6.2831855f,
          animationSpec = infiniteRepeatable(tween(if (speaking) 850 else 1900, easing = LinearEasing)),
          label = "wave"
        )
        Canvas(Modifier.weight(1f).fillMaxWidth()) {
          val r = size.minDimension * 0.29f
          drawCircle(Brush.radialGradient(listOf(colors.primary.copy(alpha = 0.28f),
            colors.primary.copy(alpha = 0f)), radius = r * 1.65f), radius = r * 1.65f)
          drawCircle(colors.primary.copy(alpha = 0.1f), r * (1.15f + 0.07f * sin(phase)))
          drawCircle(colors.primary, r)
          for (i in -5..5) {
            val x = center.x + i * r * 0.135f
            val h = r * (0.1f + (if (connecting) 0.06f else if (speaking) 0.5f else 0.27f) *
              (1f - i * i / 30f) * (1f + sin(phase + i * 1.2f)) / 2f)
            drawLine(colors.onPrimary, Offset(x, center.y - h), Offset(x, center.y + h),
              strokeWidth = r * 0.075f, cap = StrokeCap.Round)
          }
        }
        Text(status, style = MaterialTheme.typography.headlineMedium)
        Spacer(Modifier.height(32.dp))
        Button(close, colors = ButtonDefaults.buttonColors(containerColor = colors.error, contentColor = colors.onError),
          modifier = Modifier.height(56.dp)) {
          Icon(Icons.Rounded.CallEnd, null)
          Spacer(Modifier.width(10.dp))
          Text("Завершить")
        }
      }
    }
  }
}
