package org.zateya.mobile

import android.content.Intent
import androidx.core.net.toUri
import android.provider.Settings
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch

@Composable
internal fun ConnectionBanner(profile: Profile?, denied: Boolean, settings: () -> Unit) {
  val context = LocalContext.current
  val text = when {
    denied -> "Микрофон недоступен · Разрешить в настройках"
    profile == null -> "Только на телефоне · Подключить сервер"
    else -> "Отправка приостановлена · Войти снова"
  }
  Surface(onClick = {
    if (denied) {
      context.startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
        "package:${context.packageName}".toUri()))
    } else settings()
  }, color = MaterialTheme.colorScheme.secondaryContainer) {
    Text(text, Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 10.dp),
      style = MaterialTheme.typography.labelLarge)
  }
}

@Composable
internal fun SettingsScreen(state: Snapshot, store: Store, canConnect: Boolean, done: () -> Unit) {
  val context = LocalContext.current
  val versionName = remember(context) {
    @Suppress("DEPRECATION")
    context.packageManager.getPackageInfo(context.packageName, 0).versionName
  }
  val profile = state.profile
  val scope = rememberCoroutineScope()
  var origin by remember { mutableStateOf(profile?.origin ?: "https://zateya.nayg.ru") }
  var device by remember { mutableStateOf(profile?.deviceId.orEmpty()) }
  var byPassword by remember { mutableStateOf(true) }
  var username by remember { mutableStateOf("") }
  var secret by remember { mutableStateOf("") }
  var loading by remember { mutableStateOf(false) }
  var error by remember { mutableStateOf(false) }
  var confirm by remember { mutableStateOf<Profile?>(null) }
  var connected by remember { mutableStateOf(false) }
  val local = state.conversations.count { it.profileId == null }
  val ready = !loading && !connected && canConnect
  LaunchedEffect(connected, profile) {
    if (connected && profile != null && !profile.paused &&
      profile.origin == org.zateya.mobile.origin(origin) && profile.deviceId == device.trim()) {
      if (local == 0) done() else confirm = profile
      connected = false
    }
  }

  Column(
    Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(16.dp),
    verticalArrangement = Arrangement.spacedBy(14.dp)
  ) {
    Text("Подключение к Затее", style = MaterialTheme.typography.titleLarge)
    if (profile != null) {
      Text(if (profile.paused) "Отправка приостановлена. Войдите снова."
        else "Подключено · ${profile.deviceId}\n${profile.origin}")
      if (local > 0) {
        OutlinedButton({ confirm = profile }, enabled = ready && !profile.paused) {
          Text("Привязать диалоги с телефона ($local)")
        }
      }
    }
    Text("При смене сервера или ID устройства история и очередь останутся в прежнем профиле.")
    TextButton({
      byPassword = !byPassword
      secret = ""
      error = false
    }, enabled = ready) { Text(if (byPassword) "Войти по токену" else "Войти по паролю") }
    OutlinedTextField(origin, { origin = it; secret = "" }, Modifier.fillMaxWidth(), enabled = ready,
      label = { Text("Адрес Gateway") }, placeholder = { Text("https://example.org") },
      keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri), singleLine = true)
    if (byPassword) {
      OutlinedTextField(username, { username = it; secret = "" }, Modifier.fillMaxWidth(), enabled = ready,
        label = { Text("Логин") }, singleLine = true)
    } else {
      OutlinedTextField(device, { device = it; secret = "" }, Modifier.fillMaxWidth(), enabled = ready,
        label = { Text("ID устройства") }, singleLine = true)
    }
    OutlinedTextField(secret, { secret = it }, Modifier.fillMaxWidth(), enabled = ready,
      label = { Text(if (byPassword) "Пароль" else "Токен телефона") }, visualTransformation = PasswordVisualTransformation(),
      keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password), singleLine = true)
    if (!canConnect) Text("Завершите запись перед подключением.")
    if (error) Text("Не удалось подключиться. Проверьте сеть, HTTPS-адрес и данные для входа.",
      color = MaterialTheme.colorScheme.error)
    Button(
      enabled = ready && origin.isNotBlank() && (if (byPassword)
        username.isNotBlank() && secret.isNotEmpty() else device.isNotBlank() && secret.isNotBlank()),
      onClick = {
        loading = true
        error = false
        scope.launch {
          try {
            if (byPassword) {
              device = store.signIn(origin.trim(), username, secret)
            } else {
              store.connect(origin.trim(), device.trim(), secret.trim())
            }
            secret = ""
            connected = true
          } catch (e: CancellationException) {
            throw e
          } catch (_: Exception) {
            error = true
          } finally {
            loading = false
          }
        }
      },
      modifier = Modifier.fillMaxWidth()
    ) { Text(if (loading) "Проверка…" else "Войти") }
    Text("Записи и переписка хранятся на телефоне. Без подключения они останутся здесь.",
      style = MaterialTheme.typography.bodyMedium)
    if (versionName != null) {
      Text("Версия $versionName", style = MaterialTheme.typography.bodyMedium)
    }
  }
  confirm?.let { target ->
    AlertDialog(
      onDismissRequest = { confirm = null; done() },
      title = { Text("Привязать диалоги?") },
      text = { Text("Все диалоги без профиля ($local) будут привязаны к ${target.deviceId} на ${target.origin}. Сохранённые сообщения отправятся автоматически. Черновики останутся черновиками.") },
      confirmButton = {
        TextButton({
          confirm = null
          loading = true
          scope.launch {
            try {
              store.bindUnassigned(target.id)
              done()
            } catch (e: CancellationException) {
              throw e
            } catch (_: Exception) {
              error = true
            } finally {
              loading = false
            }
          }
        }, enabled = ready) { Text("Привязать и отправить") }
      },
      dismissButton = { TextButton({ confirm = null; done() }) { Text("Оставить на телефоне") } }
    )
  }
}
