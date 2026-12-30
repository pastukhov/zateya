package org.zateya.mobile

import java.io.File
import java.io.IOException
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class PcmTest {
  @get:Rule val tmp = TemporaryFolder()

  @Test fun warningAndLimit() {
    assertEquals(19_200_000, Pcm.limitBytes)
    assertFalse(Pcm.warning(569))
    assertTrue(Pcm.warning(570))
    val file = tmp.newFile()
    var last = 0
    assertTrue(Pcm.capture(file, { bytes -> bytes.size }, { last = it }))
    assertEquals(600, last)
    assertEquals(19_200_000L, file.length())
  }

  @Test fun interruptedAndEmptyFiles() {
    val file = tmp.newFile()
    assertFalse(Pcm.repair(file))
    assertFalse(file.exists())
    file.writeBytes(byteArrayOf(1, 2, 3))
    assertTrue(Pcm.repair(file))
    assertArrayEquals(byteArrayOf(1, 2), file.readBytes())
  }

  @Test fun ioFailureKeepsPartialDraft() {
    val file = tmp.newFile()
    var count = 0
    assertFalse(Pcm.capture(file, { if (++count == 1) 1024 else throw IOException() }, {}))
    assertTrue(Pcm.repair(file))
    assertEquals(1024L, file.length())
  }

  @Test fun deniedMicProducesNoAudio() {
    val file = tmp.newFile()
    assertFalse(Pcm.capture(file, { throw SecurityException() }, {}))
    assertFalse(Pcm.repair(file))
  }
}
