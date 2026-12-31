package org.zateya.mobile

import java.io.File
import java.io.IOException
import java.net.URI
import java.util.concurrent.TimeUnit
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody
import okhttp3.RequestBody.Companion.asRequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.BufferedSink
import org.json.JSONObject

internal fun origin(input: String): String {
  val uri = URI(input.trim())
  require(uri.scheme.equals("https", true) && uri.rawAuthority != null &&
    uri.rawUserInfo == null && !uri.rawAuthority.contains('@') &&
    uri.rawPath in listOf("", "/") && uri.query == null && uri.fragment == null)
  return uri.toString().toHttpUrl().toString().removeSuffix("/")
}

internal class Unauthorized : IOException()

private val sharedClient = OkHttpClient()

private fun gatewayClient(base: OkHttpClient) = base.newBuilder()
    .followRedirects(false).followSslRedirects(false)
    .retryOnConnectionFailure(false)
    .callTimeout(90, TimeUnit.SECONDS).writeTimeout(80, TimeUnit.SECONDS)
    .build()

internal class MobileSession(val deviceId: String, val token: String)

internal fun login(server: String, login: String, password: String, base: OkHttpClient = sharedClient): MobileSession {
  require(login.isNotBlank() && password.isNotEmpty())
  val payload = JSONObject().put("login", login.trim()).put("password", password)
  val request = Request.Builder().url(origin(server) + "/api/voice/mobile/login")
    .post(payload.toString().toRequestBody("application/json".toMediaType())).build()
  return gatewayClient(base).newCall(request).execute().use {
    require(it.code == 200)
    val body = JSONObject(it.body!!.string())
    val device = body.opt("device_id")
    val token = body.opt("token")
    require(device is String && device.isNotBlank() && token is String && token.isNotBlank())
    MobileSession(device, token)
  }
}

internal class Gateway(
  server: String,
  private val deviceId: String,
  private val token: String,
  base: OkHttpClient = sharedClient,
  val onUnauthorized: () -> Unit = {}
) {
  private val root = origin(server) + "/api/voice/"
  internal val client = gatewayClient(base)

  private fun authenticated(url: String) = Request.Builder().url(url)
    .header("X-Device-Id", deviceId)
    .header("Authorization", "Bearer $token")

  private fun request(route: String) = authenticated(root + "mobile/" + route)

  fun openLive(conversationId: String, listener: WebSocketListener): WebSocket {
    val upgrade = authenticated(root + "realtime")
      .header("X-Conversation-Id", conversationId).build()
    return client.newBuilder().pingInterval(10, TimeUnit.SECONDS)
      .writeTimeout(10, TimeUnit.SECONDS).build().newWebSocket(upgrade, listener)
  }

  private fun execute(builder: Request.Builder): Response {
    val response = client.newCall(builder.build()).execute()
    val code = response.code
    if (code == 401 || code in listOf(408, 425, 429) || code >= 500) {
      response.close()
      if (code == 401) throw Unauthorized()
      throw IOException()
    }
    return response
  }

  fun verify() {
    execute(request("profile")).use {
      require(it.code == 200)
      val body = JSONObject(it.body!!.string())
      require(body.getInt("api_version") == 1 && body.getString("device_id") == deviceId &&
        body.getInt("max_audio_bytes") >= 19_200_000 && body.getInt("max_text_chars") >= 4000)
    }
  }

  fun audio(id: String, file: File) {
    execute(request("requests/$id/audio")).use {
      require(it.code == 200)
      file.outputStream().use { out -> it.body!!.byteStream().copyTo(out) }
    }
  }

  fun deliver(turn: Turn): Turn {
    if (turn.state != "queued") {
      lookup(turn)?.let { return it }
    }
    return send(turn)
  }

  private fun lookup(turn: Turn): Turn? =
    execute(request("requests/${turn.id}")).use {
      if (it.code != 404) return@use result(turn, it)
      val missing = try {
        JSONObject(it.body!!.string()).optJSONObject("detail")?.optString("error") == "not_found"
      } catch (_: org.json.JSONException) {
        false
      }
      if (!missing) throw IOException()
      null
    }

  private fun send(turn: Turn): Turn {
    val builder = request("turns")
      .header("X-Request-Id", turn.id)
      .header("X-Conversation-Id", turn.conversationId)
      .header("X-Kind", turn.kind)
    turn.answerTo?.let { builder.header("X-Answer-To", it) }
    val body = if (turn.kind == "text") {
      JSONObject().put("text", turn.text).toString().toRequestBody("application/json".toMediaType())
    } else {
      val file = turn.path?.let { File(it) }
      if (file == null || !file.isFile) return turn.failed("Аудио удалено")
      file.asRequestBody("application/octet-stream".toMediaType())
    }
    // A follow-up (e.g. 503 with Retry-After: 0) must go through lookup first.
    val once = object : RequestBody() {
      override fun isOneShot() = true
      override fun contentType() = body.contentType()
      override fun contentLength() = body.contentLength()
      override fun writeTo(sink: BufferedSink) = body.writeTo(sink)
    }
    execute(builder.post(once)).use {
      if (it.code == 202) return turn.copy(state = "processing")
      return result(turn, it)
    }
  }

  private fun result(turn: Turn, response: Response): Turn {
    if (response.code !in listOf(409, 200)) return turn.failed("Ошибка сервера (${response.code})")
    val json = JSONObject(response.body!!.string())
    if (response.code == 409) return turn.rejected(json.optJSONObject("detail") ?: json)
    require(json.getString("request_id") == turn.id &&
      json.getString("conversation_id") == turn.conversationId)
    val updated = turn.copy(text = json.string("transcript").ifBlank { turn.text })
    return when (json.getString("status")) {
      "queued", "processing" -> updated.copy(state = "processing")
      "failed" -> updated.rejected(json)
      "ready" -> {
        val resolution = json.optJSONObject("resolution")
        val question = json.optJSONObject("question")
        updated.copy(
          state = if (question != null) "question" else "ready",
          reply = json.getString("reply"),
          processed = json.getBoolean("processed"),
          noteSaved = json.getBoolean("note_saved"),
          audioReady = json.optBoolean("audio_ready"),
          resolvedQuestion = resolution?.getString("question_id"),
          resolvedSource = resolution?.string("source_request_id"),
          sourceSaved = resolution?.optBoolean("note_saved") == true
        ).withQuestion(question)
      }
      else -> turn.failed("Неизвестный ответ сервера")
    }
  }
}

private fun JSONObject.string(key: String) = if (isNull(key)) "" else getString(key)

private fun Turn.withQuestion(question: JSONObject?) = if (question == null) this else copy(
  questionId = question.getString("id"),
  questionText = question.getString("text"),
  expiresAt = question.getLong("expires_at") * 1000L
)

internal fun Turn.failed(reason: String) = copy(state = "error", error = reason)

private fun Turn.rejected(json: JSONObject): Turn = when (json.string("error")) {
  "question_pending" -> afterQuestion().withQuestion(json.getJSONObject("question"))
  "question_expired" -> failed("Срок уточнения истёк. Напишите новое сообщение")
    .copy(resolvedQuestion = answerTo)
  "idempotency_conflict" -> failed("Конфликт данных запроса")
  else -> failed("Не удалось обработать сообщение")
}
