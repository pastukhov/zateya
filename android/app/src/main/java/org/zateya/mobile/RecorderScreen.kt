package org.zateya.mobile

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.Locale

internal fun Long.stamp(pattern: String = "d MMM · HH:mm"): String =
  Instant.ofEpochMilli(this).atZone(ZoneId.systemDefault())
    .format(DateTimeFormatter.ofPattern(pattern, Locale.forLanguageTag("ru")))

private fun timer(seconds: Int) = "%02d:%02d".format(Locale.ROOT, seconds / 60, seconds % 60)
internal fun Turn.duration() = timer((durationMs / 1000).toInt())
internal fun Turn.hasQuestion() = questionId != null && state in setOf("question", "draft")

internal fun Turn.status(now: Long): String = when {
  noteSaved -> "В заметках"
  hasQuestion() && expiresAt <= now -> "Срок вопроса истёк"
  state == "question" -> "Ждёт ответа"
  state == "draft" -> "Черновик"
  state == "closed" -> "Уточнение закрыто"
  state == "error" -> error.ifBlank { "Ошибка отправки" }
  state == "cancelled" -> "Отправка отменена"
  processed -> "Обработано"
  state == "queued" -> "Ожидает сети"
  state == "sending" -> "Отправляется"
  state == "processing" -> "Обрабатывается"
  state == "ready" -> "Ответ получен"
  else -> "На телефоне"
}

@Composable
internal fun CaptureBar(active: Capture, stop: () -> Unit) {
  Surface(color = MaterialTheme.colorScheme.errorContainer) {
    Row(Modifier.fillMaxWidth().padding(horizontal = 16.dp), verticalAlignment = Alignment.CenterVertically) {
      Text(if (active.saving) "Сохранение…" else "Запись · ${timer(active.seconds)}",
        Modifier.weight(1f))
      TextButton(stop, enabled = !active.saving) { Text("Остановить") }
    }
  }
}

@Composable
private fun RecorderPanel(active: Capture?, record: () -> Unit, stop: () -> Unit) {
  val seconds = active?.seconds ?: 0
  val colors = MaterialTheme.colorScheme
  val alert = Pcm.warning(seconds)
  Surface(
    color = if (alert) colors.errorContainer else colors.primaryContainer,
    shape = RoundedCornerShape(28.dp),
    modifier = Modifier.fillMaxWidth()
  ) {
    Column(Modifier.padding(20.dp), horizontalAlignment = Alignment.CenterHorizontally) {
      Text(timer(seconds), style = MaterialTheme.typography.displayMedium, fontWeight = FontWeight.Medium)
      if (active == null) {
        Text("До 10 минут · Можно без сети", style = MaterialTheme.typography.bodyMedium)
      } else {
        Text("Осталось ${timer(Pcm.limitSeconds - seconds)}",
          fontWeight = if (alert) FontWeight.Bold else FontWeight.Normal)
        LinearProgressIndicator(
          progress = { seconds.toFloat() / Pcm.limitSeconds },
          modifier = Modifier.padding(top = 12.dp).fillMaxWidth(),
          color = if (alert) colors.error else colors.primary
        )
      }
      Spacer(Modifier.height(16.dp))
      Button(
        onClick = if (active == null) record else stop,
        enabled = active?.saving != true,
        modifier = Modifier.heightIn(min = 52.dp),
        colors = ButtonDefaults.buttonColors(
          containerColor = if (active == null) colors.primary else colors.error,
          contentColor = if (active == null) colors.onPrimary else colors.onError
        )
      ) {
        Icon(if (active == null) Icons.Rounded.Mic else Icons.Rounded.Stop, null)
        Spacer(Modifier.width(8.dp))
        Text(when {
          active == null -> "Начать запись"
          active.saving -> "Сохранение…"
          else -> "Остановить"
        })
      }
    }
  }
}

@Composable
internal fun RecorderScreen(
  state: Snapshot, actions: Actions, active: Capture?, focus: String?, now: Long,
  record: () -> Unit, stop: () -> Unit, open: (String) -> Unit, focused: () -> Unit
) {
  val list = rememberLazyListState()
  val entries = state.turns.filter { it.kind == "recording" }.asReversed()
  var expanded by rememberSaveable { mutableStateOf(focus) }
  val unbound = state.conversations.filter { it.profileId == null }.map { it.id }.toSet()
  LaunchedEffect(focus, active?.id) {
    if (active != null) list.scrollToItem(0)
    else if (focus != null) {
      val index = entries.indexOfFirst { it.id == focus }
      if (index >= 0) {
        expanded = focus
        list.scrollToItem(index + 2)
        focused()
      }
    }
  }
  val panelHidden by remember { derivedStateOf { list.firstVisibleItemIndex > 0 } }
  if (active != null && panelHidden) CaptureBar(active, stop)
  LazyColumn(
    state = list,
    contentPadding = PaddingValues(start = 16.dp, end = 16.dp, bottom = 24.dp),
    verticalArrangement = Arrangement.spacedBy(12.dp)
  ) {
    item { RecorderPanel(active, record, stop) }
    item {
      Text(if (entries.isEmpty()) "Здесь появятся ваши записи" else "Записи",
        Modifier.padding(top = 8.dp), style = MaterialTheme.typography.titleMedium)
    }
    items(entries, key = { it.id }) { turn ->
      val showing = turn.id == expanded
      Surface(shape = RoundedCornerShape(20.dp)) {
        Column(Modifier.fillMaxWidth().padding(16.dp)) {
          Row(Modifier.fillMaxWidth().clickable { expanded = if (showing) null else turn.id },
            verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
              Text(turn.text.take(96).ifBlank { "Запись от ${turn.createdAt.stamp()}" },
                style = MaterialTheme.typography.titleMedium, maxLines = 2, overflow = TextOverflow.Ellipsis)
              Text(turn.createdAt.stamp() + "  ·  " + turn.duration(),
                color = MaterialTheme.colorScheme.onSurfaceVariant, style = MaterialTheme.typography.bodySmall)
            }
            Icon(if (showing) Icons.Rounded.ExpandLess else Icons.Rounded.ExpandMore,
              if (showing) "Свернуть" else "Подробнее")
          }
          val local = turn.conversationId in unbound
          TurnStatus(turn, now, local)
          if (showing) {
            if (turn.text.isNotBlank()) Section("Расшифровка", turn.text)
            if (turn.reply.isNotBlank()) Section("Затея", turn.reply)
            if (turn.hasQuestion() && turn.questionText != turn.reply) Section("Вопрос", turn.questionText)
          }
          Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            if (turn.path != null) PlayButton(turn, actions)
            Spacer(Modifier.weight(1f))
            if (turn.text.isNotBlank() && (turn.reply.isNotBlank() || turn.hasQuestion())) {
              FilledTonalButton({ open(turn.conversationId) }) { Text("Обсудить") }
            }
          }
          if (showing && turn.audioReady) PlayButton(turn, actions, reply = true)
          if (turn.state == "draft") DraftButtons(turn, actions, null)
          else if (showing && turn.path != null) DeleteAudio(turn, actions)
        }
      }
    }
  }
}

@Composable
internal fun Section(label: String, text: String) {
  Text(label, Modifier.padding(top = 12.dp, bottom = 4.dp),
    color = MaterialTheme.colorScheme.primary, style = MaterialTheme.typography.labelLarge)
  SelectionContainer { Text(text) }
}

@Composable
internal fun TurnStatus(turn: Turn, now: Long, local: Boolean) {
  val text = if (local && turn.state == "queued") "На телефоне · Нет подключения к серверу"
    else turn.status(now)
  Text(text, Modifier.padding(top = 6.dp), style = MaterialTheme.typography.labelLarge,
    color = if (turn.state == "error") MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.primary)
  if (turn.state == "draft" && turn.error.isNotBlank()) Text(turn.error, style = MaterialTheme.typography.bodySmall)
}

@Composable
internal fun PlayButton(turn: Turn, actions: Actions, reply: Boolean = false) {
  val playing = actions.playback.selected == turn.id + reply
  TextButton({ actions.playback.toggle(turn, reply) }) {
    Icon(if (playing) Icons.Rounded.Stop else Icons.Rounded.PlayArrow, null)
    Text(when {
      playing -> "Стоп"
      reply -> "Озвучить"
      else -> "Слушать"
    })
  }
}

@Composable
internal fun DeleteAudio(turn: Turn, actions: Actions) {
  var confirm by remember { mutableStateOf(false) }
  val draft = turn.state == "draft"
  TextButton({ confirm = true }) { Text(if (draft) "Отменить" else "Удалить аудио") }
  if (confirm) AlertDialog(
    onDismissRequest = { confirm = false },
    title = { Text(if (draft) "Удалить черновик?" else "Удалить аудио с телефона?") },
    text = { Text(if (turn.path != null)
      "Это может быть единственная копия. Отправка, которая ещё не началась, будет отменена. Уже переданные данные останутся на сервере."
      else "Черновик будет удалён с телефона.") },
    confirmButton = {
      TextButton({
        confirm = false
        actions.playback.stop()
        actions.perform { if (draft) cancelDraft(turn.id) else deleteAudio(turn.id) }
      }) { Text("Удалить", color = MaterialTheme.colorScheme.error) }
    },
    dismissButton = { TextButton({ confirm = false }) { Text("Оставить") } }
  )
}

@Composable
internal fun DraftButtons(turn: Turn, actions: Actions, question: Turn?) {
  Column {
    if (question != null) Text("Ответом станет этот черновик", style = MaterialTheme.typography.bodySmall)
    Row(verticalAlignment = Alignment.CenterVertically) {
      Button({
        actions.playback.stop()
        actions.perform { sendDraft(turn.id, question?.questionId) }
      }) { Text(if (question == null) "Отправить" else "Ответить на вопрос") }
      DeleteAudio(turn, actions)
    }
  }
}
