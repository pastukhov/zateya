package org.zateya.mobile

import android.content.Context
import androidx.room.Dao
import androidx.room.Database
import androidx.room.Entity
import androidx.room.Index
import androidx.room.Insert
import androidx.room.PrimaryKey
import androidx.room.Query
import androidx.room.Room
import androidx.room.RoomDatabase
import androidx.room.Update
import androidx.room.Upsert
import java.io.File
import java.util.UUID
import java.util.concurrent.Callable
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.flowOn
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

private fun uuid() = UUID.randomUUID().toString()

@Entity
data class Conversation(
  @PrimaryKey val id: String,
  val profileId: String?,
  val createdAt: Long = System.currentTimeMillis(),
  val visible: Boolean = true
)

@Entity(indices = [Index("conversationId"), Index(value = ["path"], unique = true)])
data class Turn(
  @PrimaryKey val id: String,
  val conversationId: String,
  val kind: String,
  val createdAt: Long = System.currentTimeMillis(),
  val state: String = "queued",
  val path: String? = null,
  val durationMs: Long = 0,
  val text: String = "",
  val reply: String = "",
  val processed: Boolean = false,
  val noteSaved: Boolean = false,
  val audioReady: Boolean = false,
  val error: String = "",
  val questionId: String? = null,
  val questionText: String = "",
  val expiresAt: Long = 0,
  val answerTo: String? = null,
  val resolvedQuestion: String? = null,
  val resolvedSource: String? = null,
  val sourceSaved: Boolean = false
) {
  internal fun afterAnswer(answer: Turn): Turn {
    if (questionId == null || answer.answerTo == null || answer.questionId == answer.answerTo) return this
    val receipt = answer.resolvedQuestion == answer.answerTo &&
      answer.resolvedSource == id && answer.sourceSaved
    if (state == "closed") {
      return if (receipt && answer.state == "ready") copy(noteSaved = true) else this
    }
    if (answer.answerTo != questionId) return this
    // An expired answer ends the question even if the device clock lags behind the gateway.
    val expired = answer.state == "error" && answer.resolvedQuestion == questionId
    if (!expired && answer.state !in listOf("ready", "question")) return this
    if (state == "draft") return copy(questionId = null, questionText = "", expiresAt = 0)
    if (expired) return copy(expiresAt = 0)
    return copy(state = "closed", noteSaved = noteSaved || receipt)
  }

  internal fun afterQuestion() = copy(state = "draft", answerTo = null)
}

data class Snapshot(
  val profile: Profile? = null,
  val conversations: List<Conversation> = emptyList(),
  val turns: List<Turn> = emptyList()
)

@Dao
internal interface History {
  @Query("SELECT * FROM Account WHERE active = 1")
  fun active(): Account?

  @Query("SELECT * FROM Account WHERE origin = :server AND deviceId = :device")
  fun account(server: String, device: String): Account?

  @Query("UPDATE Account SET active = 0 WHERE active = 1")
  fun deactivate()

  @Upsert fun save(profile: Account)

  @Query("UPDATE Account SET paused = 1 WHERE id = :id AND encrypted = :encrypted")
  fun pause(id: String, encrypted: ByteArray)

  @Query("SELECT * FROM Conversation WHERE profileId IS NULL OR profileId = :profileId ORDER BY rowid")
  fun conversations(profileId: String?): List<Conversation>

  @Query("""SELECT Turn.* FROM Turn JOIN Conversation ON conversationId = Conversation.id
    WHERE profileId IS NULL OR profileId = :profileId ORDER BY Turn.rowid""")
  fun turns(profileId: String?): List<Turn>

  @Query("SELECT * FROM Conversation WHERE id = :id")
  fun chat(id: String): Conversation

  @Insert fun insert(chat: Conversation)
  @Insert fun insert(turn: Turn)
  @Update fun update(turn: Turn)

  @Query("UPDATE Conversation SET visible = 1 WHERE id = :id")
  fun reveal(id: String)

  @Query("UPDATE Conversation SET profileId = :id WHERE profileId IS NULL")
  fun bind(id: String)

  @Query("SELECT * FROM Turn WHERE id = :id")
  fun turn(id: String): Turn

  @Query("SELECT id FROM Turn WHERE path = :path")
  fun registered(path: String): String?

  @Query("DELETE FROM Turn WHERE id = :id")
  fun remove(id: String)

  @Query("""SELECT DISTINCT conversationId FROM Turn JOIN Conversation ON conversationId = Conversation.id
    WHERE profileId = :profileId AND state IN ('queued','sending','processing')""")
  fun pending(profileId: String): List<String>

  @Query("""SELECT * FROM Turn WHERE conversationId = :id AND state IN ('queued','sending','processing')
    ORDER BY rowid LIMIT 1""")
  fun head(id: String): Turn?

  @Query("SELECT * FROM Turn WHERE conversationId = :id AND state = 'queued'")
  fun queued(id: String): List<Turn>

  @Query("""SELECT * FROM Turn WHERE conversationId = :id AND questionId IS NOT NULL
    AND state IN ('question','draft') ORDER BY rowid DESC LIMIT 1""")
  fun question(id: String): Turn?

  @Query("""SELECT * FROM Turn WHERE conversationId = :id AND
    ((questionId = :questionId AND state IN ('question','draft'))
      OR (id = :resolvedSource AND state = 'closed'))""")
  fun sources(id: String, questionId: String, resolvedSource: String?): List<Turn>
}

@Database(entities = [Account::class, Conversation::class, Turn::class], version = 1, exportSchema = false)
internal abstract class MobileDb : RoomDatabase() {
  abstract fun history(): History
}

class Store private constructor(private val context: Context) {
  private val db = Room.databaseBuilder(context, MobileDb::class.java, "history.db").build()
  private val dao = db.history()
  private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

  internal fun <T> transaction(action: History.() -> T): T =
    db.runInTransaction(Callable { dao.action() })

  val state = db.invalidationTracker.createFlow("Account", "Conversation", "Turn").map {
    transaction {
      val profile = active()?.profile()
      Snapshot(profile, conversations(profile?.id), turns(profile?.id))
    }
  }.flowOn(Dispatchers.IO)

  fun resume() {
    scope.launch {
      val account = dao.active() ?: return@launch
      if (!account.paused) dao.pending(account.id).forEach { schedule(it, account.id) }
    }
  }

  private fun schedule(id: String, profileId: String?) {
    if (profileId != null) DeliveryWorker.schedule(context, id, profileId)
  }

  suspend fun signIn(server: String, username: String, password: String) = withContext(Dispatchers.IO) {
    val session = login(server, username, password)
    connect(server, session.deviceId, session.token)
    session.deviceId
  }

  suspend fun connect(origin: String, deviceId: String, token: String) = withContext(Dispatchers.IO) {
    val server = org.zateya.mobile.origin(origin)
    require(deviceId.isNotBlank() && token.isNotBlank())
    Gateway(server, deviceId, token).verify()
    currentCoroutineContext().ensureActive()
    transaction {
      val id = account(server, deviceId)?.id ?: uuid()
      deactivate()
      save(Account.verified(id, server, deviceId, token))
    }
    resume()
  }

  suspend fun bindUnassigned(profileId: String) = withContext(Dispatchers.IO) {
    transaction {
      require(active()?.id == profileId)
      bind(profileId)
    }
    resume()
  }

  suspend fun newChat(): String = withContext(Dispatchers.IO) {
    transaction {
      val id = uuid()
      insert(Conversation(id, active()?.id))
      id
    }
  }

  suspend fun discuss(conversationId: String) = withContext(Dispatchers.IO) {
    dao.reveal(conversationId)
  }

  internal suspend fun liveGateway(conversationId: String): Gateway = withContext(Dispatchers.IO) {
    val account = transaction {
      val profile = requireNotNull(active())
      require(!profile.paused && chat(conversationId).profileId == profile.id)
      profile
    }
    account.gateway { scope.launch { dao.pause(account.id, account.encrypted) } }
  }

  suspend fun registered(path: String): Boolean = withContext(Dispatchers.IO) {
    dao.registered(path) != null
  }

  suspend fun saveAudio(
    file: File,
    draft: Boolean = false,
    profileId: String?
  ): String = withContext(Dispatchers.IO) {
    val chatId = uuid()
    val result = transaction {
      registered(file.absolutePath)?.let { return@transaction it }
      val size = file.length()
      require(size in 2L..19_200_000L && size % 2 == 0L)
      insert(Conversation(chatId, profileId, visible = false))
      val turn = Turn(
        uuid(), chatId, "recording",
        state = if (draft) "draft" else "queued",
        path = file.absolutePath, durationMs = size / 32
      )
      insert(turn)
      turn.id
    }
    if (!draft) schedule(chatId, profileId)
    result
  }

  private fun History.enqueue(turn: Turn, draftId: String? = null): String? {
    val chat = chat(turn.conversationId)
    val profile = active()?.id
    require(chat.profileId == null || chat.profileId == profile)
    val question = question(chat.id)?.takeIf { it.expiresAt > System.currentTimeMillis() }
    require(turn.answerTo == null || question?.questionId == turn.answerTo)
    if (draftId != null) remove(draftId)
    insert(if (question != null && turn.answerTo == null) turn.afterQuestion() else turn)
    return chat.profileId
  }

  suspend fun text(conversationId: String, text: String, answerTo: String? = null) =
    withContext(Dispatchers.IO) {
      require(text.isNotBlank() && text.codePointCount(0, text.length) <= 4000)
      val profile = transaction {
        enqueue(Turn(uuid(), conversationId, "text", text = text, answerTo = answerTo))
      }
      schedule(conversationId, profile)
    }

  suspend fun sendDraft(id: String, answerTo: String? = null) = withContext(Dispatchers.IO) {
    val (chatId, profile) = transaction {
      val draft = turn(id)
      require(draft.state == "draft")
      // Rejected requests may already be known by the server. Manual send is a new turn.
      val fresh = Turn(uuid(), draft.conversationId, draft.kind, path = draft.path,
        durationMs = draft.durationMs, text = draft.text, answerTo = answerTo)
      fresh.conversationId to enqueue(fresh, id)
    }
    schedule(chatId, profile)
  }

  suspend fun deleteAudio(id: String) = withContext(Dispatchers.IO) {
    transaction {
      val turn = turn(id)
      val file = File(requireNotNull(turn.path))
      check(!file.exists() || file.delete())
      val state = if (turn.state in listOf("queued", "draft")) "cancelled" else turn.state
      update(turn.copy(path = null, state = state))
    }
  }

  suspend fun cancelDraft(id: String) = withContext(Dispatchers.IO) {
    transaction {
      val draft = turn(id)
      require(draft.state == "draft")
      draft.path?.let { check(!File(it).exists() || File(it).delete()) }
      remove(id)
    }
  }

  suspend fun audio(id: String): File = withContext(Dispatchers.IO) {
    val account = transaction {
      val profile = requireNotNull(active())
      require(chat(turn(id).conversationId).profileId == profile.id)
      profile
    }
    val wav = File(context.cacheDir, "$id.wav")
    if (!wav.exists()) {
      require(!account.paused)
      val temp = File.createTempFile("reply", ".wav", context.cacheDir)
      try {
        account.gateway().audio(id, temp)
        check(temp.renameTo(wav))
      } catch (e: Unauthorized) {
        dao.pause(account.id, account.encrypted)
        throw e
      } finally {
        temp.delete()
      }
    }
    wav
  }

  companion object {
    @Volatile private var instance: Store? = null
    fun get(context: Context): Store = instance ?: synchronized(this) {
      instance ?: Store(context.applicationContext).also { instance = it }
    }
  }
}
