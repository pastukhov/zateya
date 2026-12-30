package org.zateya.mobile

import org.junit.Assert.*
import org.junit.Test

class LiveSessionTest {
  private val live = LiveProtocol()
  private val frame = ByteArray(960)

  @Test fun readyGatesDuplexAndDoneStopsBothDirections() {
    assertFalse(live.ready)
    assertThrows(IllegalStateException::class.java) { live.enqueue(frame) }
    live.control("ready")
    assertTrue(live.ready)
    live.control("speaking")
    assertTrue(live.ready)
    live.enqueue(frame)
    assertSame(frame, live.poll())
    live.control("listening")
    assertTrue(live.ready)
    live.control("done")
    assertFalse(live.ready)
    assertThrows(IllegalStateException::class.java) { live.control("ready") }
  }

  @Test fun playbackHeadCountsCompleteFramesAndClearDiscardsUnheardAudio() {
    live.control("ready")
    live.control("speaking")
    live.enqueue(frame)
    assertNull(live.report(479))
    assertEquals("played:20", live.report(480))
    assertNull(live.report(959))
    live.control("clear")
    assertNull(live.poll())
    assertEquals("played:20", live.report(959, force = true))
    live.control("listening")
    live.control("speaking")
    assertEquals("played:20", live.report(480))
    live.control("clear")
    live.control("speaking")
    assertEquals("played:0", live.report(0, force = true))
  }

  @Test fun invalidPacketsAndOverloadFailClosed() {
    live.control("ready")
    assertThrows(IllegalStateException::class.java) { live.enqueue(frame) }
    live.control("speaking")
    assertThrows(IllegalStateException::class.java) { live.enqueue(ByteArray(958)) }
    repeat(48) { live.enqueue(frame) }
    assertThrows(IllegalStateException::class.java) { live.enqueue(frame) }
    assertThrows(IllegalStateException::class.java) { live.control("error") }
    assertFalse(live.ready)
  }
}
