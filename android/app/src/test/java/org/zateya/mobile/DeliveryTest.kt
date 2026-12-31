package org.zateya.mobile

import java.io.IOException
import okhttp3.OkHttpClient
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.Response
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.*
import org.junit.Test

class DeliveryTest {
  private val turn = Turn("r", "c", "text", text = "да")
  private val requests = mutableListOf<Request>()
  private val ready = """{"request_id":"r","conversation_id":"c","status":"ready",
    "processed":true,"note_saved":false,"transcript":"да","reply":"Готово"}"""

  private fun gateway(vararg responses: Pair<Int, String>): Gateway {
    val queue = responses.iterator()
    val client = OkHttpClient.Builder().addInterceptor { chain ->
      requests.add(chain.request())
      val (code, body) = queue.next()
      if (code == 0) throw IOException()
      Response.Builder().request(chain.request()).protocol(Protocol.HTTP_1_1)
        .code(code).message("").body(body.toResponseBody()).build()
    }.build()
    return Gateway("https://a.example", "phone", "first", client)
  }

  @Test fun passwordLoginExchangesOnlyCredentialsAndPreservesPasswordWhitespace() {
    val client = gateway(200 to """{"device_id":"android-artem","token":"session"}""").client
    val session = login("https://a.example/", " artem ", " a б ", client)
    assertEquals("android-artem", session.deviceId)
    assertEquals("session", session.token)
    val request = requests.single()
    assertEquals("POST", request.method)
    assertEquals("https://a.example/api/voice/mobile/login", request.url.toString())
    assertNull(request.header("Authorization"))
    assertNull(request.header("X-Device-Id"))
    val buffer = okio.Buffer()
    request.body!!.writeTo(buffer)
    val json = org.json.JSONObject(buffer.readUtf8())
    assertEquals("artem", json.getString("login"))
    assertEquals(" a б ", json.getString("password"))
  }

  @Test fun loginRejectsInsecureOriginsFailedResponsesAndMissingSession() {
    val client = gateway(401 to "", 200 to """{"device_id":"phone","token":null}""").client
    assertThrows(IllegalArgumentException::class.java) { login("http://a.example", "a", "b", client) }
    assertTrue(requests.isEmpty())
    repeat(2) {
      assertThrows(IllegalArgumentException::class.java) { login("https://a.example", "a", "b", client) }
    }
  }

  @Test fun closedRecordingRequiresItsOwnReceiptForTheAnsweredQuestion() {
    val source = turn.copy(id = "s", state = "closed", questionId = "q1")
    val answer = turn.copy(state = "ready", answerTo = "q2", resolvedQuestion = "q2",
      noteSaved = true, sourceSaved = true, resolvedSource = "s")
    assertTrue(source.afterAnswer(answer).noteSaved)
    assertEquals(source, source.afterAnswer(answer.copy(sourceSaved = false)))
    assertEquals(source, source.afterAnswer(answer.copy(resolvedSource = "other")))
    assertEquals(source, source.afterAnswer(answer.copy(resolvedQuestion = "q1")))
  }

  @Test fun realtimeUpgradeUsesTheSameSecureProfileAndOnlyThisChat() {
    val gw = gateway(401 to "")
    val failed = java.util.concurrent.CountDownLatch(1)
    gw.openLive("chat-A", object : okhttp3.WebSocketListener() {
      override fun onFailure(webSocket: okhttp3.WebSocket, t: Throwable, response: Response?) {
        if (response?.code == 401) failed.countDown()
      }
    })
    assertTrue(failed.await(5, java.util.concurrent.TimeUnit.SECONDS))
    val request = requests.single()
    assertEquals("https://a.example/api/voice/realtime", request.url.toString())
    assertEquals("websocket", request.header("Upgrade"))
    assertEquals("chat-A", request.header("X-Conversation-Id"))
    assertEquals("phone", request.header("X-Device-Id"))
    assertEquals("Bearer first", request.header("Authorization"))
    assertFalse(gw.client.followRedirects)
    assertFalse(gw.client.followSslRedirects)
  }

  @Test fun lostAcceptanceLooksUpBeforeRetry() {
    val gw = gateway(0 to "", 200 to ready)
    assertThrows(IOException::class.java) { gw.deliver(turn.copy(state = "queued")) }
    val result = gw.deliver(turn.copy(state = "sending"))
    assertEquals(listOf("POST", "GET"), requests.map { it.method })
    assertTrue(result.processed)
    assertFalse(result.noteSaved)
    assertEquals("ready", result.state)
  }

  @Test fun onlyConfirmedAbsencePermitsResubmission() {
    val gw = gateway(503 to "", 404 to """{"detail":{"error":"not_found"}}""", 202 to """{"status":"queued"}""")
    val pending = turn.copy(state = "sending")
    assertThrows(IOException::class.java) { gw.deliver(pending) }
    assertEquals("processing", gw.deliver(pending).state)
    assertEquals(listOf("GET", "GET", "POST"), requests.map { it.method })
    assertEquals("r", requests.last().header("X-Request-Id"))
  }

  @Test fun profileIsolationAndRedirects() {
    val gw = gateway(401 to "", 302 to "")
    Gateway("https://b.example", "tablet", "second")
    assertThrows(Unauthorized::class.java) { gw.deliver(turn) }
    assertEquals("error", gw.deliver(turn).state)
    assertTrue(requests.all {
      it.url.host == "a.example" && it.header("Authorization") == "Bearer first"
    })
    assertFalse(gw.client.followRedirects)
    assertFalse(gw.client.retryOnConnectionFailure)
    for (bad in listOf("http://x", "https://x/path", "https://u@x", "https://x?key")) {
      assertThrows(IllegalArgumentException::class.java) { origin(bad) }
    }
  }

  @Test fun conflictAndExpiredAnswerAreFinal() {
    for (error in listOf("question_expired", "idempotency_conflict")) {
      val gw = gateway(409 to """{"detail":{"error":"$error"}}""")
      val answer = gw.deliver(turn.copy(answerTo = "q"))
      assertEquals("error", answer.state)
      val source = turn.copy(id = "s", state = "question", questionId = "q", expiresAt = Long.MAX_VALUE)
      val changed = source.afterAnswer(answer)
      if (error == "question_expired") {
        assertEquals(0L, changed.expiresAt)
        assertFalse(changed.noteSaved)
        assertNull(source.copy(state = "draft").afterAnswer(answer).questionId)
        val newer = source.copy(questionId = "new")
        assertEquals(newer, newer.afterAnswer(answer))
      } else {
        assertEquals(source, changed)
      }
      assertEquals("q", requests.last().header("X-Answer-To"))
    }
  }

  @Test fun pollingExpiredAnswerOverridesPhoneClock() {
    val gw = gateway(200 to """{"request_id":"r","conversation_id":"c",
      "status":"failed","error":"question_expired"}""")
    val answer = gw.deliver(turn.copy(state = "processing", answerTo = "q"))
    val source = turn.copy(id = "s", state = "question", questionId = "q", expiresAt = Long.MAX_VALUE)
    assertEquals(0L, source.afterAnswer(answer).expiresAt)
    assertEquals(listOf("GET"), requests.map { it.method })
  }

  @Test fun pendingQuestionDoesNotConsumeQueuedYes() {
    val question = """{"id":"q","text":"Сохранить?","expires_at":3000}"""
    val gw = gateway(409 to """{"detail":{"error":"question_pending","question":$question}}""")
    val result = gw.deliver(turn)
    assertEquals("draft", result.state)
    assertEquals("q", result.questionId)
    assertEquals(3000000L, result.expiresAt)
    assertNull(result.answerTo)
    assertEquals("draft", turn.afterQuestion().state)
  }

  @Test fun generic404DoesNotResubmit() {
    val gw = gateway(404 to "<html>Not found</html>")
    assertThrows(IOException::class.java) { gw.deliver(turn.copy(state = "sending")) }
    assertEquals(listOf("GET"), requests.map { it.method })
  }

  @Test fun repeatedQuestionStaysOpenUntilMatchingResolution() {
    val source = turn.copy(id = "s", state = "question", questionId = "q")
    val answer = turn.copy(answerTo = "q", state = "question", questionId = "q")
    assertEquals(source, source.afterAnswer(answer))
    val ready = answer.copy(state = "ready", questionId = null, noteSaved = true)
    assertEquals("closed", source.afterAnswer(ready).state)
    assertFalse(source.afterAnswer(ready).noteSaved)
    val receipt = ready.copy(resolvedQuestion = "q", resolvedSource = "s", sourceSaved = true)
    assertTrue(source.afterAnswer(receipt).noteSaved)
    assertFalse(source.afterAnswer(receipt.copy(resolvedSource = "other")).noteSaved)
  }

  @Test fun connectionRequiresMatchingDeviceVersionAndLimits() {
    val profile = """{"api_version":1,"device_id":"phone","max_audio_bytes":19200000,"max_text_chars":4000}"""
    val gw = gateway(200 to profile, 200 to profile.replace("phone", "other"),
      200 to profile.replace("19200000", "200"), 200 to profile.replace(":1,", ":2,"))
    gw.verify()
    repeat(3) { assertThrows(IllegalArgumentException::class.java) { gw.verify() } }
    assertTrue(requests.all { it.url.encodedPath == "/api/voice/mobile/profile" })
  }

  @Test fun postBodyCannotBeAutomaticallyReplayed() {
    gateway(202 to "{}").deliver(turn)
    val post = requests.single()
    assertTrue(requireNotNull(post.body).isOneShot())
    assertEquals("text", post.header("X-Kind"))
    assertEquals("c", post.header("X-Conversation-Id"))
    assertNull(post.header("X-Answer-To"))
  }
}
