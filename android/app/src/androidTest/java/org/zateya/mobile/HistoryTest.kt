package org.zateya.mobile

import androidx.room.Room
import androidx.test.platform.app.InstrumentationRegistry
import java.util.UUID
import org.junit.Assert.*
import org.junit.Test

class HistoryTest {
  @Test fun reopenPendingAndSwitchProfiles() {
    val context = InstrumentationRegistry.getInstrumentation().targetContext
    val name = "test-${UUID.randomUUID()}.db"
    fun opened(block: (MobileDb) -> Unit) {
      val db = Room.databaseBuilder(context, MobileDb::class.java, name).build()
      try {
        block(db)
      } finally {
        db.close()
      }
    }
    val a = Account.verified("a", "https://a.example", "phone", "test-token")
    val b = Account.verified("b", "https://b.example", "phone", "test-token")
    try {
      opened { db ->
        with(db.history()) {
          save(a)
          insert(Conversation("chat", "a", visible = false))
          insert(Turn("recording", "chat", "recording", state = "sending"))
          insert(Turn("yes", "chat", "text", text = "да"))
          deactivate()
          save(b)
        }
      }
      opened { db ->
        with(db.history()) {
          assertEquals("b", active()?.id)
          assertTrue(turns("b").isEmpty())
          assertTrue(pending("b").isEmpty())
          assertEquals(listOf("chat"), pending("a"))
          val before = requireNotNull(head("chat"))
          assertEquals("sending", before.state)
          deactivate()
          save(a)
          requireNotNull(active()).gateway()
          val question = before.copy(state = "question", questionId = "q")
          db.runInTransaction { accept(question) }
          assertEquals("draft", turn("yes").state)
          assertNull(head("chat"))
          assertTrue(chat("chat").visible)
          val answer = Turn("answer", "chat", "text", answerTo = "q")
          insert(answer)
          db.runInTransaction {
            accept(answer.copy(state = "ready", resolvedQuestion = "q",
              resolvedSource = before.id, sourceSaved = true))
          }
          assertTrue(turn(before.id).noteSaved)
          assertEquals("closed", turn(before.id).state)
          val fresh = Account.verified("a", a.origin, a.deviceId, "rotated")
          save(fresh)
          pause(a.id, a.encrypted)
          assertFalse(requireNotNull(active()).paused)
          pause(a.id, fresh.encrypted)
          assertTrue(requireNotNull(active()).paused)
        }
      }
    } finally {
      context.deleteDatabase(name)
    }
  }
}
