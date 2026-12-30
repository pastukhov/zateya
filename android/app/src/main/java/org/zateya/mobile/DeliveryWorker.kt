package org.zateya.mobile

import android.content.Context
import androidx.work.BackoffPolicy
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import androidx.work.workDataOf
import java.io.IOException
import java.security.GeneralSecurityException
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.withContext
import org.json.JSONException

class DeliveryWorker(context: Context, params: WorkerParameters) : CoroutineWorker(context, params) {
  override suspend fun doWork(): Result = withContext(Dispatchers.IO) {
    val store = Store.get(applicationContext)
    val profileId = requireNotNull(inputData.getString("profile"))
    val chatId = requireNotNull(inputData.getString("chat"))
    // Keep the worker bounded, even if a server never finishes processing.
    repeat(40) {
      currentCoroutineContext().ensureActive()
      val (profile, turn) = store.transaction {
        val account = active() ?: return@transaction null
        if (account.paused || account.id != profileId || chat(chatId).profileId != profileId) {
          return@transaction null
        }
        val head = head(chatId) ?: return@transaction null
        // Commit uncertainty before releasing the DB lock to perform the POST.
        if (head.state == "queued") update(head.copy(state = "sending"))
        account to head
      } ?: return@withContext Result.success()

      val result = try {
        profile.gateway().deliver(turn)
      } catch (_: Unauthorized) {
        store.transaction { pause(profileId, profile.encrypted) }
        return@withContext Result.success()
      } catch (_: GeneralSecurityException) {
        store.transaction { pause(profileId, profile.encrypted) }
        return@withContext Result.success()
      } catch (_: IOException) {
        return@withContext Result.retry()
      } catch (_: JSONException) {
        turn.failed("Не удалось прочитать ответ сервера")
      } catch (_: IllegalArgumentException) {
        turn.failed("Сервер вернул неожиданные данные")
      }
      currentCoroutineContext().ensureActive()
      store.transaction { accept(result) }
      if (result.state == "processing") delay(2_000)
    }
    Result.retry()
  }

  companion object {
    internal fun schedule(context: Context, chat: String, profile: String) {
      val work = OneTimeWorkRequestBuilder<DeliveryWorker>()
        .setInputData(workDataOf("profile" to profile, "chat" to chat))
        .setConstraints(Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build())
        .setBackoffCriteria(BackoffPolicy.EXPONENTIAL, 15, TimeUnit.SECONDS)
        .build()
      // KEEP could drop the last wakeup if a message arrives as the worker exits.
      WorkManager.getInstance(context).enqueueUniqueWork(
        "deliver-$chat", ExistingWorkPolicy.APPEND_OR_REPLACE, work
      )
    }
  }
}

internal fun History.accept(result: Turn) {
  val chat = result.conversationId
  val current = turn(result.id)
  // The user can delete the local file while the server is working.
  update(result.copy(path = current.path))
  result.answerTo?.let { question ->
    sources(chat, question, result.resolvedSource).forEach { source ->
      val changed = source.afterAnswer(result)
      if (source != changed) update(changed)
    }
  }
  if (result.questionId != null) {
    reveal(chat)
    queued(chat).forEach { update(it.afterQuestion()) }
  }
}
