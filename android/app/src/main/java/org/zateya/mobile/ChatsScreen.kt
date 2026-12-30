package org.zateya.mobile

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
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.launch

internal fun List<Turn>.chatTitle() = firstOrNull()?.let { turn ->
  turn.text.take(72).ifBlank {
    if (turn.kind == "recording") "Запись от ${turn.createdAt.stamp()}" else "Голосовое сообщение"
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
  canRecord: Boolean, record: () -> Unit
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
      if (turns.isEmpty()) item { Text("Напишите сообщение или запишите голосовое.") }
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
              else if (turn.kind == "voice" && turn.path != null) DeleteAudio(turn, actions)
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
          IconButton(onClick = record, enabled = canRecord && !sending) {
            Icon(Icons.Rounded.Mic, "Записать сообщение")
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
