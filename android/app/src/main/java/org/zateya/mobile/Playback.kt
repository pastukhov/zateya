package org.zateya.mobile

import android.media.MediaDataSource
import android.media.MediaPlayer
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import java.io.File
import java.io.RandomAccessFile
import java.nio.ByteBuffer
import java.nio.ByteOrder
import kotlinx.coroutines.*

// Present private PCM to MediaPlayer as WAV without duplicating a ten-minute file.
internal class PcmSource(file: File) : MediaDataSource() {
  private val input = RandomAccessFile(file, "r")
  private val length = input.length().toInt()
  private val header = ByteBuffer.allocate(44).order(ByteOrder.LITTLE_ENDIAN)
    .put("RIFF".toByteArray()).putInt(length + 36).put("WAVEfmt ".toByteArray())
    .putInt(16).putShort(1).putShort(1).putInt(Pcm.rate).putInt(Pcm.rate * 2)
    .putShort(2).putShort(16).put("data".toByteArray()).putInt(length).array()

  override fun getSize() = length + 44L
  override fun close() = input.close()

  @Synchronized
  override fun readAt(position: Long, buffer: ByteArray, offset: Int, size: Int): Int {
    if (size == 0) return 0
    if (position < 0 || position >= getSize()) return -1
    val prefix = (44L - position).coerceIn(0L, size.toLong()).toInt()
    if (prefix > 0) header.copyInto(buffer, offset, position.toInt(), position.toInt() + prefix)
    if (prefix == size) return prefix
    input.seek(position + prefix - 44L)
    val read = input.read(buffer, offset + prefix, size - prefix)
    return if (read < 0 && prefix == 0) -1 else prefix + read.coerceAtLeast(0)
  }
}

internal class Playback(private val scope: CoroutineScope, private val store: Store) {
  var selected by mutableStateOf<String?>(null)
    private set
  private var job: Job? = null
  private var player: MediaPlayer? = null
  private var source: PcmSource? = null

  fun stop() {
    selected = null
    job?.cancel()
    player?.release()
    player = null
    source?.close()
    source = null
  }

  private fun failed() {
    stop()
    RecorderService.message.value = "Не удалось воспроизвести аудио"
  }

  fun toggle(turn: Turn, reply: Boolean) {
    val key = turn.id + reply
    val same = selected == key
    stop()
    if (same || RecorderService.current.value != null) return
    selected = key
    job = scope.launch {
      try {
        val file = withContext(Dispatchers.IO) {
          if (reply) store.audio(turn.id) else File(requireNotNull(turn.path))
        }
        val media = MediaPlayer()
        player = media
        if (reply) media.setDataSource(file.path)
        else media.setDataSource(PcmSource(file).also { source = it })
        media.setOnPreparedListener { if (it === player) it.start() }
        media.setOnCompletionListener { if (it === player) stop() }
        media.setOnErrorListener { item, _, _ ->
          if (item === player) failed()
          true
        }
        media.prepareAsync()
      } catch (e: CancellationException) {
        throw e
      } catch (_: Exception) {
        failed()
      }
    }
  }
}
