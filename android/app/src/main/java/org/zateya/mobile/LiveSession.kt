package org.zateya.mobile

import android.Manifest
import android.annotation.SuppressLint
import android.content.Context
import android.content.pm.PackageManager
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.AudioTrack
import android.media.MediaRecorder
import android.media.audiofx.AcousticEchoCanceler
import android.os.Handler
import android.os.Looper
import android.os.Process
import kotlin.concurrent.thread
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString
import okio.ByteString.Companion.toByteString

private const val RATE = 24_000
private const val FRAME = 960
private const val LOST = "Связь с Затеей прервалась"

// Accessed under the session lock, including writes to the playback device.
internal class LiveProtocol {
  private val frames = ArrayDeque<ByteArray>()
  private var played = 0
  private var ended = false
  var ready = false
    private set
  var speaking = false
    private set

  fun control(text: String) {
    check(!ended)
    when (text) {
      "ready" -> {
        check(!ready)
        ready = true
      }
      "done", "error" -> {
        ended = true
        ready = false
        speaking = false
        frames.clear()
        check(text == "done")
      }
      "speaking", "listening", "clear" -> {
        check(ready)
        speaking = text == "speaking"
        if (speaking) played = 0
        if (text != "listening") frames.clear()
      }
      else -> error("Unknown Live command")
    }
  }

  fun enqueue(frame: ByteArray) {
    check(speaking && frame.size == FRAME && frames.size < 48)
    frames.addLast(frame)
  }

  fun poll() = frames.removeFirstOrNull()

  fun report(head: Int, force: Boolean = false): String? {
    val ms = head / (FRAME / 2) * 20
    if (!force && ms <= played) return null
    played = ms
    return "played:$ms"
  }
}

internal class LiveSession(
  private val context: Context,
  private val gateway: Gateway,
  private val conversationId: String,
  private val onStatus: (String) -> Unit,
  private val onUnauthorized: () -> Unit = {},
  private val onEnd: (String?) -> Unit
) : WebSocketListener() {
  private val main = Handler(Looper.getMainLooper())
  private val live = LiveProtocol()
  private var socket: WebSocket? = null
  private var stopped = false
  @Volatile private var dismissed = false
  private var output: AudioTrack? = null
  private var pending: ByteArray? = null
  private var offset = 0
  private val timeout = Runnable { finish("Затея не ответила") }

  @Synchronized fun start() {
    if (stopped || socket != null) return
    status("Подключение…")
    main.postDelayed(timeout, 45_000)
    try {
      socket = gateway.openLive(conversationId, this)
    } catch (_: Exception) {
      finish(LOST)
    }
  }

  private fun status(value: String) {
    main.post { if (!dismissed) onStatus(value) }
  }

  fun close() {
    dismissed = true
    finish(null)
  }

  @Synchronized private fun finish(message: String?, unauthorized: Boolean = false) {
    if (stopped) return
    stopped = true
    main.removeCallbacks(timeout)
    val ws = socket
    if (ws != null) {
      if (message == null && live.ready) {
        output?.let { track ->
          runCatching { live.report(track.playbackHeadPosition)?.let { ws.send(it) } }
        }
        ws.send("done")
      }
      if (message != null || !ws.close(1000, null)) ws.cancel()
    }
    resetOutput()
    main.post {
      if (!dismissed) {
        if (unauthorized) onUnauthorized()
        onEnd(message)
      }
    }
  }

  private fun resetOutput() {
    output?.let {
      runCatching { it.pause(); it.flush() }
      it.release()
    }
    output = null
    pending = null
    offset = 0
  }

  override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
    when (response?.code) {
      401 -> finish("Проверьте доступ к Затее", true)
      403 -> finish("Затея занята или доступ запрещён")
      else -> finish(LOST)
    }
  }

  override fun onClosing(webSocket: WebSocket, code: Int, reason: String) = finish(LOST)

  @Synchronized override fun onMessage(webSocket: WebSocket, bytes: ByteString) {
    if (stopped) return
    try {
      check(bytes.size == FRAME)
      live.enqueue(bytes.toByteArray())
    } catch (_: IllegalStateException) {
      finish("Ошибка потока Live")
    }
  }

  @Synchronized override fun onMessage(webSocket: WebSocket, text: String) {
    if (stopped) return
    try {
      live.control(text)
      when (text) {
        "ready" -> {
          main.removeCallbacks(timeout)
          status("Слушаю")
          thread(name = "Zateya Live") { duplex(webSocket) }
        }
        "speaking" -> {
          resetOutput()
          status("Затея говорит")
        }
        "listening" -> status("Слушаю")
        "clear" -> {
          val head = output?.playbackHeadPosition ?: 0
          resetOutput()
          check(webSocket.send(live.report(head, force = true)!!))
          status("Слушаю")
        }
        "done" -> finish(null)
      }
    } catch (_: Exception) {
      finish("Ошибка сеанса Live")
    }
  }

  // Nonblocking I/O keeps clear and close responsive even on stalled hardware.
  @SuppressLint("MissingPermission")
  private fun duplex(ws: WebSocket) {
    var mic: AudioRecord? = null
    var echo: AcousticEchoCanceler? = null
    try {
      Process.setThreadPriority(Process.THREAD_PRIORITY_AUDIO)
      check(context.checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED)
      val mono = AudioFormat.CHANNEL_IN_MONO
      val pcm = AudioFormat.ENCODING_PCM_16BIT
      val size = maxOf(4 * FRAME, AudioRecord.getMinBufferSize(RATE, mono, pcm))
      mic = AudioRecord(MediaRecorder.AudioSource.VOICE_COMMUNICATION, RATE, mono, pcm, size)
      check(mic.state == AudioRecord.STATE_INITIALIZED)
      val id = mic.audioSessionId
      echo = runCatching { AcousticEchoCanceler.create(id) }.getOrNull()
      runCatching { echo?.enabled = true }
      val input = ByteArray(FRAME)
      var count = 0
      synchronized(this) {
        if (stopped) return
        mic.startRecording()
        check(mic.recordingState == AudioRecord.RECORDSTATE_RECORDING)
      }
      while (true) {
        synchronized(this) {
          if (stopped) return
          val n = mic.read(input, count, FRAME - count, AudioRecord.READ_NON_BLOCKING)
          check(n >= 0)
          count += n
          if (count == FRAME) {
            check(ws.queueSize() < FRAME * 24 && ws.send(input.toByteString()))
            count = 0
          }
          play(ws)
        }
        Thread.sleep(5)
      }
    } catch (_: Exception) {
      finish("Не удалось продолжить аудиосеанс")
    } finally {
      runCatching { mic?.stop() }
      runCatching { echo?.release() }
      mic?.release()
    }
  }

  private fun play(ws: WebSocket) {
    if (pending == null) pending = live.poll()
    if (pending != null && output == null) {
      val mono = AudioFormat.CHANNEL_OUT_MONO
      val pcm = AudioFormat.ENCODING_PCM_16BIT
      output = AudioTrack.Builder()
        .setAudioAttributes(AudioAttributes.Builder()
          .setUsage(AudioAttributes.USAGE_VOICE_COMMUNICATION)
          .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build())
        .setAudioFormat(AudioFormat.Builder().setSampleRate(RATE)
          .setEncoding(pcm).setChannelMask(mono).build())
        .setBufferSizeInBytes(maxOf(4 * FRAME, AudioTrack.getMinBufferSize(RATE, mono, pcm)))
        .setTransferMode(AudioTrack.MODE_STREAM).build()
      output!!.play()
    }
    val track = output ?: return
    pending?.let {
      val n = track.write(it, offset, FRAME - offset, AudioTrack.WRITE_NON_BLOCKING)
      check(n >= 0)
      offset += n
      if (offset == FRAME) {
        offset = 0
        pending = null
      }
    }
    live.report(track.playbackHeadPosition)?.let { check(ws.send(it)) }
  }
}
