package org.zateya.mobile

import java.io.File
import java.io.RandomAccessFile

internal object Pcm {
  const val rate = 16_000
  const val limitSeconds = 600
  const val limitBytes = limitSeconds * rate * 2

  fun warning(seconds: Int) = seconds >= limitSeconds - 30

  // Zero means an explicit stop. Failed reads and failed writes must never enqueue.
  fun capture(file: File, read: (ByteArray) -> Int, tick: (Int) -> Unit): Boolean {
    return try {
      val bytes = ByteArray(4096)
      var total = 0
      file.outputStream().use { out ->
        while (total < limitBytes) {
          val count = read(bytes).coerceAtMost(limitBytes - total)
          if (count == 0) break
          check(count > 0 && count % 2 == 0)
          out.write(bytes, 0, count)
          val before = total / (rate * 2)
          total += count
          val seconds = total / (rate * 2)
          if (before != seconds) tick(seconds)
        }
        out.fd.sync()
      }
      total > 0
    } catch (_: Exception) {
      false
    }
  }

  fun repair(file: File): Boolean {
    val size = file.length()
    val aligned = size.coerceAtMost(limitBytes.toLong()) / 2 * 2
    if (aligned == 0L) {
      file.delete()
      return false
    }
    if (aligned != size) RandomAccessFile(file, "rw").use { it.setLength(aligned) }
    return true
  }
}
