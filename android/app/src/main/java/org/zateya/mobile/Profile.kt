package org.zateya.mobile

import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import androidx.room.Entity
import androidx.room.Index
import androidx.room.PrimaryKey
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

data class Profile(
  val id: String,
  val origin: String,
  val deviceId: String,
  val paused: Boolean = false
)

@Entity(indices = [Index(value = ["origin", "deviceId"], unique = true)])
internal class Account(
  @PrimaryKey val id: String,
  val origin: String,
  val deviceId: String,
  val encrypted: ByteArray,
  val active: Boolean,
  val paused: Boolean
) {
  fun profile() = Profile(id, origin, deviceId, paused)

  fun gateway(onUnauthorized: () -> Unit = {}): Gateway {
    val cipher = Cipher.getInstance("AES/GCM/NoPadding")
    cipher.init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, encrypted, 0, 12))
    cipher.updateAAD(identity(origin, deviceId))
    return Gateway(origin, deviceId, cipher.doFinal(encrypted, 12, encrypted.size - 12).decodeToString(),
      onUnauthorized = onUnauthorized)
  }

  companion object {
    private const val ALIAS = "zateya.mobile.credentials"

    @Synchronized
    private fun key(): SecretKey {
      val store = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
      (store.getKey(ALIAS, null) as? SecretKey)?.let { return it }
      val generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore")
      generator.init(
        KeyGenParameterSpec.Builder(ALIAS, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
          .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
          .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
          .build()
      )
      return generator.generateKey()
    }

    private fun identity(origin: String, deviceId: String) = "$origin\n$deviceId".encodeToByteArray()

    fun verified(id: String, server: String, deviceId: String, token: String): Account {
      val cipher = Cipher.getInstance("AES/GCM/NoPadding")
      cipher.init(Cipher.ENCRYPT_MODE, key())
      cipher.updateAAD(identity(server, deviceId))
      return Account(id, server, deviceId, cipher.iv + cipher.doFinal(token.encodeToByteArray()), true, false)
    }
  }
}
