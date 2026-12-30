package org.zateya.mobile

import android.Manifest
import android.app.*
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import android.os.PowerManager
import androidx.core.app.ServiceCompat
import java.io.File
import java.util.UUID
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock

// Encode both owners before the first byte. Recovery never uses today's active profile.
internal object CaptureFiles {
  val lock = Mutex()

  fun create(context: Context, profile: String?, chat: String?): File {
    val directory = File(context.filesDir, "pcm")
    check(directory.isDirectory || directory.mkdirs())
    val name = "${profile.orEmpty()}.${chat.orEmpty()}.${UUID.randomUUID()}.pcm"
    return File(directory, name).also { check(it.createNewFile()) }
  }

  suspend fun recover(context: Context, store: Store) = withContext(Dispatchers.IO) {
    lock.withLock {
      for (file in File(context.filesDir, "pcm").listFiles().orEmpty()) {
        val fields = file.name.split('.')
        if (fields.size != 4 || fields.last() != "pcm" || store.registered(file.path)) continue
        if (Pcm.repair(file)) {
          store.saveAudio(file, fields[1].ifEmpty { null }, true, fields[0].ifEmpty { null })
        }
      }
    }
  }
}

internal data class Capture(val id: String, val chat: String?, val seconds: Int = 0, val saving: Boolean = false)

class RecorderService : Service() {
  companion object {
    private const val channel = "microphone"
    private const val notificationId = 100
    internal val current = MutableStateFlow<Capture?>(null)
    internal val message = MutableStateFlow<String?>(null)

    fun start(context: Context, profile: String?, chat: String?) {
      if (current.value != null) return
      val intent = Intent(context, RecorderService::class.java)
        .setAction("record").putExtra("profile", profile).putExtra("chat", chat)
      context.startForegroundService(intent)
    }

    private fun stopIntent(context: Context, id: String) =
      Intent(context, RecorderService::class.java).setAction("stop").putExtra("id", id)

    fun stop(context: Context) {
      current.value?.let { context.startService(stopIntent(context, it.id)) }
    }
  }

  @Volatile private var stopRequested = false
  @Volatile private var interrupted = false
  private val manager get() = getSystemService(NotificationManager::class.java)

  override fun onBind(intent: Intent?) = null

  override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
    val active = current.value
    if (active != null) {
      if (intent?.action == "stop" && active.id == intent.getStringExtra("id")) stopRequested = true
      return START_NOT_STICKY
    }
    if (intent?.action != "record") {
      stopSelf()
      return START_NOT_STICKY
    }
    val session = Capture(UUID.randomUUID().toString(), intent.getStringExtra("chat"))
    val profile = intent.getStringExtra("profile")
    stopRequested = false
    interrupted = false
    try {
      manager.createNotificationChannel(NotificationChannel(channel, "Запись", NotificationManager.IMPORTANCE_LOW))
      val type = if (android.os.Build.VERSION.SDK_INT >= 30) ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE else 0
      ServiceCompat.startForeground(this, notificationId, notification(session), type)
    } catch (_: Exception) {
      message.value = "Не удалось запустить микрофон. Проверьте разрешения."
      stopSelf()
      return START_NOT_STICKY
    }
    current.value = session
    CoroutineScope(Dispatchers.Main).launch {
      try {
        withContext(Dispatchers.IO) { record(session, profile) }
      } catch (_: Exception) {
        message.value = "Ошибка записи. Проверьте доступ к микрофону и свободное место."
      } finally {
        current.value = null
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf()
      }
    }
    return START_NOT_STICKY
  }

  override fun onDestroy() {
    interrupted = true
    super.onDestroy()
  }

  private fun notification(session: Capture): Notification {
    val flags = PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
    val stop = PendingIntent.getService(this, session.id.hashCode(), stopIntent(this, session.id), flags)
    val open = PendingIntent.getActivity(this, 1, Intent(this, MainActivity::class.java)
      .addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP), flags)
    return Notification.Builder(this, channel)
      .setSmallIcon(android.R.drawable.ic_btn_speak_now)
      .setContentTitle("Затея · Идёт запись")
      .setContentText(if (Pcm.warning(session.seconds)) "Осталось 30 секунд или меньше" else "Микрофон включён")
      .setWhen(System.currentTimeMillis() - session.seconds * 1000L)
      .setUsesChronometer(true).setOnlyAlertOnce(true).setOngoing(true)
      .setContentIntent(open)
      .addAction(Notification.Action.Builder(null, "Остановить", stop).build())
      .build()
  }

  private suspend fun record(session: Capture, profile: String?) = CaptureFiles.lock.withLock {
    val wake = getSystemService(PowerManager::class.java)
      .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "zateya:record")
    wake.acquire(630_000)
    try {
      val file = CaptureFiles.create(this, profile, session.chat)
      val completed = try { capture(file, session) } catch (_: Exception) { false }
      current.value = current.value?.copy(saving = true)
      if (!Pcm.repair(file)) {
        message.value = "Нет звука. Проверьте микрофон и свободное место."
        return@withLock
      }
      val failed = !completed || interrupted
      Store.get(this).saveAudio(file, session.chat, failed || session.chat != null, profile)
      if (failed) message.value = "Запись прервалась. Доступная часть сохранена в черновиках."
    } finally {
      if (wake.isHeld) wake.release()
    }
  }

  private fun capture(file: File, session: Capture): Boolean {
    if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) return false
    val channels = AudioFormat.CHANNEL_IN_MONO
    val format = AudioFormat.ENCODING_PCM_16BIT
    val bytes = AudioRecord.getMinBufferSize(Pcm.rate, channels, format)
    check(bytes > 0)
    val mic = AudioRecord(MediaRecorder.AudioSource.MIC, Pcm.rate, channels, format, maxOf(bytes, 16384))
    try {
      mic.startRecording()
      check(mic.recordingState == AudioRecord.RECORDSTATE_RECORDING)
      return Pcm.capture(file, { buffer ->
        if (stopRequested || interrupted) 0
        else mic.read(buffer, 0, buffer.size).also { check(it > 0) }
      }) { seconds ->
        val progress = session.copy(seconds = seconds)
        current.value = progress
        if (seconds == Pcm.limitSeconds - 30) {
          startForeground(notificationId, notification(progress))
        }
      }
    } finally {
      mic.release()
    }
  }
}
