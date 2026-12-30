package org.zateya.mobile

import android.Manifest
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.*
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.layout.*
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.rounded.ArrowBack
import androidx.compose.material.icons.rounded.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.style.TextOverflow
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.compose.LifecycleEventEffect
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.lifecycleScope
import kotlinx.coroutines.*

class MainActivity : ComponentActivity() {
  override fun onCreate(savedInstanceState: Bundle?) {
    super.onCreate(savedInstanceState)
    enableEdgeToEdge()
    val store = Store.get(this)
    store.resume()
    lifecycleScope.launch {
      try {
        CaptureFiles.recover(applicationContext, store)
      } catch (e: CancellationException) {
        throw e
      } catch (_: Exception) {
        RecorderService.message.value = "Не удалось восстановить запись. Освободите место и откройте приложение снова."
      }
    }
    setContent {
      val state by store.state.collectAsStateWithLifecycle(null)
      val colors = if (isSystemInDarkTheme()) darkColorScheme(
        primary = Color(0xFFA8E5D4), primaryContainer = Color(0xFF17493F),
        onPrimaryContainer = Color(0xFFCCF9E8), onPrimary = Color(0xFF07362C),
        secondaryContainer = Color(0xFF2C493F), onSecondaryContainer = Color(0xFFD8F6E9),
        surface = Color(0xFF171E1C), background = Color(0xFF101614)
      ) else lightColorScheme(
        primary = Color(0xFF126656), primaryContainer = Color(0xFFD6F3E9),
        onPrimaryContainer = Color(0xFF073F34), secondaryContainer = Color(0xFFCAEBDF),
        onSecondaryContainer = Color(0xFF124C40), background = Color(0xFFF4F6F2),
        surface = Color.White, onSurface = Color(0xFF152A25)
      )
      MaterialTheme(colorScheme = colors) {
        val scope = rememberCoroutineScope()
        state?.let { Zateya(it, store, scope) }
      }
    }
  }
}

internal class Actions(val store: Store, private val scope: CoroutineScope) {
  val playback = Playback(scope, store)

  fun perform(block: suspend Store.() -> Unit) {
    scope.launch {
      try {
        block(store)
      } catch (e: CancellationException) {
        throw e
      } catch (_: Exception) {
        RecorderService.message.value = "Действие не выполнено. Проверьте подключение и состояние сообщения."
      }
    }
  }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun Zateya(state: Snapshot, store: Store, scope: CoroutineScope, microphoneDenied: Boolean = false) {
  val context = LocalContext.current
  val owner = LocalLifecycleOwner.current
  val actions = remember(store) { Actions(store, scope) }
  val capture by RecorderService.current.collectAsStateWithLifecycle()
  val message by RecorderService.message.collectAsStateWithLifecycle()
  val snackbar = remember { SnackbarHostState() }
  var settings by rememberSaveable { mutableStateOf(false) }
  var chats by rememberSaveable { mutableStateOf(false) }
  var chat by rememberSaveable { mutableStateOf<String?>(null) }
  var focus by rememberSaveable { mutableStateOf<String?>(null) }
  var denied by rememberSaveable { mutableStateOf(microphoneDenied) }
  var now by remember { mutableLongStateOf(System.currentTimeMillis()) }
  val conversation = state.conversations.find { it.id == chat }
  val turns = state.turns.filter { it.conversationId == chat }
  val profile = state.profile
  val active = capture
  val history = chat != null && conversation != null
  val source = turns.firstOrNull { it.kind == "recording" }

  LaunchedEffect(message) {
    message?.let {
      snackbar.showSnackbar(it)
      RecorderService.message.compareAndSet(it, null)
    }
  }
  LaunchedEffect(state.turns) {
    while (true) {
      now = System.currentTimeMillis()
      val expiry = state.turns.filter { it.hasQuestion() && it.expiresAt > now }.minOfOrNull { it.expiresAt }
      delay(if (expiry == null) 60_000L else (expiry - now).coerceIn(1L, 60_000L))
    }
  }
  DisposableEffect(actions) { onDispose { actions.playback.stop() } }
  LifecycleEventEffect(Lifecycle.Event.ON_STOP) { actions.playback.stop() }
  var lastProfile by rememberSaveable { mutableStateOf(profile?.id) }
  LaunchedEffect(profile?.id) {
    if (lastProfile != profile?.id) {
      chat = null
      focus = null
      chats = false
      lastProfile = profile?.id
    }
    actions.playback.stop()
  }

  fun back() {
    when {
      settings -> settings = false
      chat != null -> { chat = null; chats = true }
      else -> chats = false
    }
  }
  BackHandler(settings || chats || chat != null, ::back)
  var liveChat by remember { mutableStateOf<String?>(null) }
  var requestedChat by rememberSaveable { mutableStateOf<String?>(null) }
  var requestedProfile by rememberSaveable { mutableStateOf<String?>(null) }
  fun begin() {
    if (settings || chat != requestedChat || profile?.id != requestedProfile) return
    if (!owner.lifecycle.currentState.isAtLeast(Lifecycle.State.STARTED)) return
    if (chat != null && conversation == null || profile?.id != lastProfile || active != null) return
    denied = context.checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED
    if (denied) return
    actions.playback.stop()
    if (conversation != null) {
      liveChat = conversation.id
      return
    }
    try {
      RecorderService.start(context, profile?.id)
    } catch (_: Exception) {
      RecorderService.message.value = "Не удалось включить микрофон"
    }
  }
  LifecycleEventEffect(Lifecycle.Event.ON_RESUME) {
    if (!microphoneDenied && context.checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
      denied = false
    }
  }
  val permission = rememberLauncherForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) {
    begin()
  }
  fun record() {
    if (chat != null && (profile == null || profile.paused || conversation?.profileId != profile.id)) {
      RecorderService.message.value = "Для Live подключите диалог к серверу в настройках"
      return
    }
    requestedChat = chat
    requestedProfile = profile?.id
    val permissions = mutableListOf(Manifest.permission.RECORD_AUDIO)
    if (chat == null && Build.VERSION.SDK_INT >= 33) permissions.add(Manifest.permission.POST_NOTIFICATIONS)
    val missing = permissions.filter { context.checkSelfPermission(it) != PackageManager.PERMISSION_GRANTED }
    if (missing.isEmpty()) begin() else permission.launch(missing.toTypedArray())
  }
  fun open(id: String) {
    actions.perform {
      discuss(id)
      chat = id
      chats = true
    }
  }
  val title = when {
    settings -> "Настройки"
    history -> turns.chatTitle()
    chats -> "Диалоги"
    else -> "Диктофон"
  }
  Scaffold(
    modifier = Modifier.imePadding(),
    topBar = {
      TopAppBar(
        title = { Text(title, maxLines = 1, overflow = TextOverflow.Ellipsis) },
        navigationIcon = {
          if (settings || history) IconButton(onClick = ::back) {
            Icon(Icons.AutoMirrored.Rounded.ArrowBack, if (settings) "Назад" else "К диалогам")
          }
        },
        actions = {
          if (!settings) {
            if (source != null) IconButton(onClick = {
              focus = source.id
              chat = null
              chats = false
            }) { Icon(Icons.Rounded.GraphicEq, "К записи") }
            if (chats && !history) IconButton(onClick = {
              actions.perform { chat = newChat() }
            }) { Icon(Icons.Rounded.Add, "Новый диалог") }
            IconButton(onClick = { settings = true }) { Icon(Icons.Rounded.Settings, "Настройки") }
          }
        },
        colors = TopAppBarDefaults.topAppBarColors(containerColor = MaterialTheme.colorScheme.background)
      )
    },
    snackbarHost = { SnackbarHost(snackbar) },
    bottomBar = {
      if (!settings && !history) NavigationBar(containerColor = MaterialTheme.colorScheme.surface) {
        NavigationBarItem(!chats, { chat = null; chats = false },
          { Icon(Icons.Rounded.GraphicEq, null) }, label = { Text("Диктофон") })
        NavigationBarItem(chats, { chat = null; chats = true },
          { Icon(Icons.Rounded.Forum, null) }, label = { Text("Диалоги") })
      }
    }
  ) { insets ->
    Column(Modifier.padding(insets).consumeWindowInsets(insets).fillMaxSize()) {
      if (active != null && (settings || chats)) {
        CaptureBar(active) { RecorderService.stop(context) }
      }
      if (!settings) {
        if (profile == null || profile.paused || denied) {
          ConnectionBanner(profile, denied, { settings = true })
        }
      }
      when {
        settings -> SettingsScreen(state, store, active == null) {
          settings = false
          chat = null
          focus = null
          chats = false
        }
        history -> key(chat) { ChatScreen(turns, conversation!!.id, conversation.profileId == null, actions, now, active == null, ::record) }
        chats -> ChatsScreen(state, now, ::open)
        else -> RecorderScreen(state, actions, active, focus, now, ::record,
          { RecorderService.stop(context) }, ::open) { focus = null }
      }
    }
  }
  if (liveChat != null) {
    if (history && liveChat == chat && !settings && profile != null && !profile.paused &&
      conversation?.profileId == profile.id && active == null) {
      LiveChat(store, conversation.id, title) { liveChat = null }
    } else {
      SideEffect { liveChat = null }
    }
  }
}
