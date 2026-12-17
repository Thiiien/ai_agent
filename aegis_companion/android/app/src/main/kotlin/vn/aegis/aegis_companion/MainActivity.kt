package vn.aegis.aegis_companion

import android.Manifest
import android.app.Activity
import android.app.KeyguardManager
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.hardware.biometrics.BiometricManager
import android.hardware.biometrics.BiometricPrompt
import android.os.Build
import android.os.Bundle
import android.os.CancellationSignal
import android.speech.RecognitionListener
import android.speech.RecognizerIntent
import android.speech.SpeechRecognizer
import android.speech.tts.TextToSpeech
import android.util.Base64
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat
import com.journeyapps.barcodescanner.ScanIntentResult
import com.journeyapps.barcodescanner.ScanOptions
import io.flutter.embedding.android.FlutterActivity
import io.flutter.embedding.engine.FlutterEngine
import io.flutter.plugin.common.EventChannel
import io.flutter.plugin.common.MethodChannel
import org.json.JSONObject
import java.security.KeyStore
import java.util.Locale
import java.util.concurrent.atomic.AtomicBoolean
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties

class MainActivity : FlutterActivity() {
    companion object {
        private const val VAULT_CHANNEL = "vn.aegis.companion/vault"
        private const val VOICE_CHANNEL = "vn.aegis.companion/voice"
        private const val QR_CHANNEL = "vn.aegis.companion/qr"
        private const val BIOMETRIC_CHANNEL = "vn.aegis.companion/biometric"
        private const val CAPABILITIES_CHANNEL = "vn.aegis.companion/capabilities"
        private const val DEEPLINK_CHANNEL = "vn.aegis.companion/deeplink"
        private const val PREFERENCES_CHANNEL = "vn.aegis.companion/preferences"
        private const val UI_PREFS_NAME = "aegis_companion_prefs"
        private const val PREF_FAVORITE_DEVICES = "favorite_device_ids"

        private const val KEYSTORE_ALIAS = "aegis_companion_vault_aes"
        private const val PREFS_NAME = "aegis_secure_vault"
        private const val PREF_CIPHERTEXT = "creds_ct"
        private const val PREF_IV = "creds_iv"
        private const val REQ_RECORD_AUDIO = 4101
        private const val REQ_CONFIRM_CREDENTIAL = 4102
        private const val REQ_SCAN_QR = 4103
        private const val REQ_CAMERA_QR = 4104

        @Volatile
        var isForegroundActive: Boolean = false
    }

    private var initialDeepLink: String? = null
    private var deepLinkChannel: MethodChannel? = null
    private var voiceChannel: MethodChannel? = null
    private var pendingMicPermissionResult: MethodChannel.Result? = null
    private var pendingBiometricResult: MethodChannel.Result? = null
    private var pendingQrScanResult: MethodChannel.Result? = null
    private var biometricCancelSignal: CancellationSignal? = null
    private var speechRecognizer: SpeechRecognizer? = null
    private var tts: TextToSpeech? = null
    private var ttsReady = false
    private lateinit var capabilityHandler: AndroidCapabilityHandler
    private lateinit var nearbyScanner: NearbyDeviceScanner
    private lateinit var locationProvider: DeviceLocationProvider

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        initialDeepLink = extractAegisLink(intent)
    }

    override fun onResume() {
        super.onResume()
        isForegroundActive = true
    }

    override fun onPause() {
        isForegroundActive = false
        super.onPause()
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        val link = extractAegisLink(intent)
        if (!link.isNullOrBlank()) {
            deepLinkChannel?.invokeMethod("onDeepLink", link)
        }
    }

    private fun extractAegisLink(intent: Intent?): String? {
        if (intent == null) return null
        if (intent.action == Intent.ACTION_ASSIST ||
            intent.action == Intent.ACTION_VOICE_COMMAND ||
            intent.action == Intent.ACTION_SEARCH_LONG_PRESS
        ) {
            return "aegis://assist?mode=voice"
        }
        return intent.dataString
    }

    override fun configureFlutterEngine(flutterEngine: FlutterEngine) {
        super.configureFlutterEngine(flutterEngine)
        val messenger = flutterEngine.dartExecutor.binaryMessenger

        // 1. Hardware-backed Android Keystore Vault (vn.aegis.companion/vault)
        MethodChannel(messenger, VAULT_CHANNEL).setMethodCallHandler { call, result ->
            try {
                when (call.method) {
                    "readCredentials" -> result.success(readEncryptedCredentials())
                    "writeCredentials" -> {
                        @Suppress("UNCHECKED_CAST")
                        val map = call.arguments as? Map<String, Any?>
                        if (map == null) {
                            result.error("INVALID_ARGS", "Expected credentials map", null)
                        } else {
                            writeEncryptedCredentials(JSONObject(map).toString())
                            result.success(null)
                        }
                    }
                    "clearCredentials" -> {
                        getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
                            .edit()
                            .clear()
                            .apply()
                        result.success(null)
                    }
                    else -> result.notImplemented()
                }
            } catch (e: Exception) {
                result.error("VAULT_ERROR", e.message, null)
            }
        }

        MethodChannel(messenger, PREFERENCES_CHANNEL).setMethodCallHandler { call, result ->
            val prefs = getSharedPreferences(UI_PREFS_NAME, Context.MODE_PRIVATE)
            when (call.method) {
                "readFavoriteDeviceIds" -> {
                    val saved = prefs.getStringSet(PREF_FAVORITE_DEVICES, emptySet()) ?: emptySet()
                    result.success(saved.toList())
                }
                "writeFavoriteDeviceIds" -> {
                    val list = (call.arguments as? List<*>)?.filterIsInstance<String>() ?: emptyList()
                    prefs.edit().putStringSet(PREF_FAVORITE_DEVICES, list.toSet()).apply()
                    result.success(null)
                }
                else -> result.notImplemented()
            }
        }

        // 2. Native On-Device STT & TTS (vn.aegis.companion/voice)
        tts = TextToSpeech(this) { status ->
            ttsReady = (status == TextToSpeech.SUCCESS)
        }
        voiceChannel = MethodChannel(messenger, VOICE_CHANNEL).also { channel ->
            channel.setMethodCallHandler { call, result ->
                when (call.method) {
                    "checkMicrophonePermission" -> {
                        val granted = ContextCompat.checkSelfPermission(
                            this,
                            Manifest.permission.RECORD_AUDIO
                        ) == PackageManager.PERMISSION_GRANTED
                        result.success(if (granted) "granted" else "denied")
                    }
                    "requestMicrophonePermission" -> {
                        val granted = ContextCompat.checkSelfPermission(
                            this,
                            Manifest.permission.RECORD_AUDIO
                        ) == PackageManager.PERMISSION_GRANTED
                        if (granted) {
                            completePendingMicPermission("granted")
                            result.success("granted")
                        } else {
                            completePendingMicPermission("denied")
                            pendingMicPermissionResult = result
                            try {
                                ActivityCompat.requestPermissions(
                                    this,
                                    arrayOf(Manifest.permission.RECORD_AUDIO),
                                    REQ_RECORD_AUDIO
                                )
                            } catch (e: Exception) {
                                pendingMicPermissionResult = null
                                result.error("MIC_PERMISSION_ERROR", e.message, null)
                            }
                        }
                    }
                    "startListening" -> {
                        @Suppress("UNCHECKED_CAST")
                        val args = call.arguments as? Map<String, Any?>
                        val localeId = (args?.get("localeId") as? String) ?: "vi-VN"
                        startNativeSpeechRecognition(localeId)
                        result.success(null)
                    }
                    "stopListening" -> {
                        speechRecognizer?.stopListening()
                        speechRecognizer?.destroy()
                        speechRecognizer = null
                        result.success(null)
                    }
                    "speak" -> {
                        @Suppress("UNCHECKED_CAST")
                        val args = call.arguments as? Map<String, Any?>
                        val text = (args?.get("text") as? String) ?: ""
                        val localeId = (args?.get("localeId") as? String) ?: "vi-VN"
                        if (ttsReady && text.isNotBlank()) {
                            tts?.language = Locale.forLanguageTag(localeId)
                            tts?.speak(text, TextToSpeech.QUEUE_FLUSH, null, "aegis_reply")
                        }
                        result.success(null)
                    }
                    "stopSpeaking" -> {
                        tts?.stop()
                        result.success(null)
                    }
                    else -> result.notImplemented()
                }
            }
        }

        // 3. Unified Deep-Link Channel (vn.aegis.companion/deeplink)
        deepLinkChannel = MethodChannel(messenger, DEEPLINK_CHANNEL).also { channel ->
            channel.setMethodCallHandler { call, result ->
                if (call.method == "getInitialLink") {
                    val link = initialDeepLink
                    initialDeepLink = null
                    result.success(link)
                } else {
                    result.notImplemented()
                }
            }
        }

        // 4. Camera QR Scanner Channel (vn.aegis.companion/qr)
        MethodChannel(messenger, QR_CHANNEL).setMethodCallHandler { call, result ->
            if (call.method == "scanQrCode") {
                launchQrCodeScanner(result)
            } else {
                result.notImplemented()
            }
        }

        // 5. Biometric & Device Capability channels
        capabilityHandler = AndroidCapabilityHandler(this)
        MethodChannel(messenger, BIOMETRIC_CHANNEL).setMethodCallHandler { call, result ->
            when (call.method) {
                "isAvailable" -> result.success(isBiometricOrDeviceCredentialAvailable())
                "authenticate" -> {
                    @Suppress("UNCHECKED_CAST")
                    val args = call.arguments as? Map<String, Any?>
                    val reason = (args?.get("reason") as? String)?.trim()
                        ?.takeIf { it.isNotEmpty() }
                        ?: "Xác thực chủ máy để phê duyệt hành động mức rủi ro cao."
                    authenticateDeviceOwner(reason, result)
                }
                else -> result.notImplemented()
            }
        }
        MethodChannel(messenger, CAPABILITIES_CHANNEL).setMethodCallHandler { call, result ->
            capabilityHandler.handleMethodCall(call, result)
        }

        // 6. On-Demand Wi-Fi (NSD/mDNS + SSDP) & BLE Nearby Scanner
        nearbyScanner = NearbyDeviceScanner(this)
        MethodChannel(messenger, NearbyDeviceScanner.METHOD_CHANNEL).setMethodCallHandler { call, result ->
            nearbyScanner.handleMethodCall(call, result)
        }
        EventChannel(messenger, NearbyDeviceScanner.EVENT_CHANNEL).setStreamHandler(nearbyScanner)

        // 7. On-Demand Coarse Location Provider (vn.aegis.companion/location)
        locationProvider = DeviceLocationProvider(this)
        MethodChannel(messenger, DeviceLocationProvider.METHOD_CHANNEL).setMethodCallHandler { call, result ->
            locationProvider.handleMethodCall(call, result)
        }
    }

    private fun isBiometricOrDeviceCredentialAvailable(): Boolean {
        val keyguard = getSystemService(Context.KEYGUARD_SERVICE) as? KeyguardManager
        val isDeviceSecure = keyguard?.isDeviceSecure == true
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            val bm = getSystemService(BiometricManager::class.java)
            if (bm != null) {
                val allowed = BiometricManager.Authenticators.BIOMETRIC_STRONG or
                    BiometricManager.Authenticators.DEVICE_CREDENTIAL
                if (bm.canAuthenticate(allowed) == BiometricManager.BIOMETRIC_SUCCESS) {
                    return true
                }
            }
        } else if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            val bm = getSystemService(BiometricManager::class.java)
            if (bm != null && bm.canAuthenticate() == BiometricManager.BIOMETRIC_SUCCESS) {
                return true
            }
        }
        return isDeviceSecure
    }

    private fun authenticateDeviceOwner(reason: String, result: MethodChannel.Result) {
        if (!isBiometricOrDeviceCredentialAvailable()) {
            result.success(false)
            return
        }
        biometricCancelSignal?.cancel()
        pendingBiometricResult?.success(false)
        pendingBiometricResult = null

        val keyguard = getSystemService(Context.KEYGUARD_SERVICE) as? KeyguardManager
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
            val replied = AtomicBoolean(false)
            fun complete(ok: Boolean) {
                if (replied.compareAndSet(false, true)) {
                    biometricCancelSignal = null
                    runOnUiThread { result.success(ok) }
                }
            }

            try {
                val builder = BiometricPrompt.Builder(this)
                    .setTitle("Xác thực chủ máy Aegis")
                    .setDescription(reason)
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                    builder.setAllowedAuthenticators(
                        BiometricManager.Authenticators.BIOMETRIC_STRONG or
                            BiometricManager.Authenticators.DEVICE_CREDENTIAL
                    )
                } else if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q &&
                    keyguard?.isDeviceSecure == true
                ) {
                    @Suppress("DEPRECATION")
                    builder.setDeviceCredentialAllowed(true)
                } else {
                    builder.setNegativeButton("Hủy", mainExecutor) { _, _ ->
                        complete(false)
                    }
                }
                val cancelSignal = CancellationSignal()
                biometricCancelSignal = cancelSignal
                builder.build().authenticate(
                    cancelSignal,
                    mainExecutor,
                    object : BiometricPrompt.AuthenticationCallback() {
                        override fun onAuthenticationSucceeded(
                            authResult: BiometricPrompt.AuthenticationResult?
                        ) {
                            complete(true)
                        }

                        override fun onAuthenticationError(
                            errorCode: Int,
                            errString: CharSequence?
                        ) {
                            complete(false)
                        }
                    }
                )
            } catch (_: Exception) {
                complete(false)
            }
            return
        }

        @Suppress("DEPRECATION")
        val confirmIntent = keyguard?.createConfirmDeviceCredentialIntent(
            "Xác thực chủ máy Aegis",
            reason
        )
        if (confirmIntent == null) {
            result.success(false)
            return
        }
        pendingBiometricResult = result
        @Suppress("DEPRECATION")
        startActivityForResult(confirmIntent, REQ_CONFIRM_CREDENTIAL)
    }

    private fun launchQrCodeScanner(result: MethodChannel.Result) {
        val previous = pendingQrScanResult
        pendingQrScanResult = null
        if (previous != null) {
            try {
                previous.success(null)
            } catch (_: Exception) {
                // Ignore detached reply channel from a prior scan request.
            }
        }
        pendingQrScanResult = result

        val granted = ContextCompat.checkSelfPermission(
            this,
            Manifest.permission.CAMERA
        ) == PackageManager.PERMISSION_GRANTED
        if (!granted) {
            try {
                ActivityCompat.requestPermissions(
                    this,
                    arrayOf(Manifest.permission.CAMERA),
                    REQ_CAMERA_QR
                )
            } catch (e: Exception) {
                val pending = pendingQrScanResult
                pendingQrScanResult = null
                try {
                    pending?.error(
                        "CAMERA_PERMISSION_ERROR",
                        "Không thể yêu cầu quyền Camera. Vui lòng dán mã thủ công.",
                        e.message
                    )
                } catch (_: Exception) {
                    // Ignore if reply channel detached.
                }
            }
            return
        }
        startEmbeddedQrCapture()
    }

    private fun startEmbeddedQrCapture() {
        try {
            val scanIntent = ScanOptions()
                .setCaptureActivity(AegisQrCaptureActivity::class.java)
                .setDesiredBarcodeFormats(ScanOptions.QR_CODE)
                .setPrompt("Đưa Mã QR Ghép nối vào khung hình")
                .setBeepEnabled(false)
                .setOrientationLocked(true)
                .createScanIntent(this)
            @Suppress("DEPRECATION")
            startActivityForResult(scanIntent, REQ_SCAN_QR)
        } catch (e: Exception) {
            val pending = pendingQrScanResult
            pendingQrScanResult = null
            try {
                pending?.error(
                    "CAMERA_SCANNER_ERROR",
                    "Không thể mở máy quét Mã QR. Vui lòng dán mã thủ công.",
                    e.message
                )
            } catch (_: Exception) {
                // Ignore if reply channel detached.
            }
        }
    }

    @Deprecated("Deprecated in Java")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode == REQ_SCAN_QR) {
            val pending = pendingQrScanResult
            pendingQrScanResult = null
            if (resultCode == Activity.RESULT_OK) {
                val contents = ScanIntentResult.parseActivityResult(resultCode, data)?.contents
                    ?: data?.getStringExtra("SCAN_RESULT")
                pending?.success(contents?.trim()?.takeIf { it.isNotEmpty() })
            } else {
                pending?.success(null)
            }
            return
        }
        if (requestCode == REQ_CONFIRM_CREDENTIAL) {
            val pending = pendingBiometricResult
            pendingBiometricResult = null
            pending?.success(resultCode == Activity.RESULT_OK)
        }
    }

    private fun startNativeSpeechRecognition(localeId: String) {
        speechRecognizer?.destroy()
        if (!SpeechRecognizer.isRecognitionAvailable(this)) {
            voiceChannel?.invokeMethod("onError", "Thiết bị không hỗ trợ SpeechRecognizer.")
            return
        }
        val recognizer = SpeechRecognizer.createSpeechRecognizer(this)
        speechRecognizer = recognizer
        recognizer.setRecognitionListener(object : RecognitionListener {
            override fun onReadyForSpeech(params: Bundle?) {}
            override fun onBeginningOfSpeech() {}
            override fun onRmsChanged(rmsdB: Float) {}
            override fun onBufferReceived(buffer: ByteArray?) {}
            override fun onEndOfSpeech() {}
            override fun onError(error: Int) {
                voiceChannel?.invokeMethod("onError", "Mã lỗi nhận diện giọng nói: $error")
            }

            override fun onResults(results: Bundle?) {
                val matches = results?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)
                val text = matches?.firstOrNull() ?: ""
                voiceChannel?.invokeMethod(
                    "onTranscript",
                    mapOf("text" to text, "isFinal" to true)
                )
            }

            override fun onPartialResults(partialResults: Bundle?) {
                val matches =
                    partialResults?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)
                val text = matches?.firstOrNull() ?: ""
                if (text.isNotBlank()) {
                    voiceChannel?.invokeMethod(
                        "onTranscript",
                        mapOf("text" to text, "isFinal" to false)
                    )
                }
            }

            override fun onEvent(eventType: Int, params: Bundle?) {}
        })
        val recognizeIntent = Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH).apply {
            putExtra(
                RecognizerIntent.EXTRA_LANGUAGE_MODEL,
                RecognizerIntent.LANGUAGE_MODEL_FREE_FORM
            )
            putExtra(RecognizerIntent.EXTRA_LANGUAGE, localeId)
            putExtra(RecognizerIntent.EXTRA_PARTIAL_RESULTS, true)
        }
        recognizer.startListening(recognizeIntent)
    }

    private fun completePendingMicPermission(status: String) {
        val pending = pendingMicPermissionResult
        pendingMicPermissionResult = null
        if (pending != null) {
            try {
                pending.success(status)
            } catch (_: Exception) {
                // Ignore if the Flutter reply channel already detached during activity teardown.
            }
        }
    }

    override fun onRequestPermissionsResult(
        requestCode: Int,
        permissions: Array<out String>,
        grantResults: IntArray
    ) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == REQ_RECORD_AUDIO) {
            val granted =
                grantResults.isNotEmpty() && grantResults[0] == PackageManager.PERMISSION_GRANTED
            completePendingMicPermission(if (granted) "granted" else "denied")
            return
        }
        if (requestCode == REQ_CAMERA_QR) {
            val granted =
                grantResults.isNotEmpty() && grantResults[0] == PackageManager.PERMISSION_GRANTED
            if (granted) {
                if (pendingQrScanResult != null) {
                    startEmbeddedQrCapture()
                }
            } else {
                val pending = pendingQrScanResult
                pendingQrScanResult = null
                try {
                    pending?.error(
                        "CAMERA_PERMISSION_DENIED",
                        "Chưa cấp quyền Camera — vui lòng cấp quyền để quét hoặc dán mã QR thủ công.",
                        null
                    )
                } catch (_: Exception) {
                    // Ignore if reply channel detached.
                }
            }
            return
        }
        if (::nearbyScanner.isInitialized && nearbyScanner.onRequestPermissionsResult(requestCode)) {
            return
        }
        if (::locationProvider.isInitialized && locationProvider.onRequestPermissionsResult(requestCode)) {
            return
        }
        if (::capabilityHandler.isInitialized) {
            capabilityHandler.onRequestPermissionsResult(requestCode)
        }
    }

    private fun getOrCreateVaultSecretKey(): SecretKey {
        val keyStore = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        val existing = keyStore.getEntry(KEYSTORE_ALIAS, null) as? KeyStore.SecretKeyEntry
        if (existing != null) {
            return existing.secretKey
        }
        val keyGenerator = KeyGenerator.getInstance(
            KeyProperties.KEY_ALGORITHM_AES,
            "AndroidKeyStore"
        )
        val spec = KeyGenParameterSpec.Builder(
            KEYSTORE_ALIAS,
            KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT
        )
            .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
            .setKeySize(256)
            .build()
        keyGenerator.init(spec)
        return keyGenerator.generateKey()
    }

    private fun writeEncryptedCredentials(plaintextJson: String) {
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, getOrCreateVaultSecretKey())
        val ciphertext = cipher.doFinal(plaintextJson.toByteArray(Charsets.UTF_8))
        getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .edit()
            .putString(PREF_CIPHERTEXT, Base64.encodeToString(ciphertext, Base64.NO_WRAP))
            .putString(PREF_IV, Base64.encodeToString(cipher.iv, Base64.NO_WRAP))
            .apply()
    }

    private fun readEncryptedCredentials(): String? {
        val prefs = getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        val ctB64 = prefs.getString(PREF_CIPHERTEXT, null) ?: return null
        val ivB64 = prefs.getString(PREF_IV, null) ?: return null
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        val iv = Base64.decode(ivB64, Base64.NO_WRAP)
        cipher.init(Cipher.DECRYPT_MODE, getOrCreateVaultSecretKey(), GCMParameterSpec(128, iv))
        val plaintext = cipher.doFinal(Base64.decode(ctB64, Base64.NO_WRAP))
        return String(plaintext, Charsets.UTF_8)
    }

    override fun onDestroy() {
        isForegroundActive = false
        biometricCancelSignal?.cancel()
        biometricCancelSignal = null
        val pendingBio = pendingBiometricResult
        pendingBiometricResult = null
        if (pendingBio != null) {
            try {
                pendingBio.success(false)
            } catch (_: Exception) {
                // Ignore if the Flutter reply channel already detached during activity teardown.
            }
        }
        val pendingQr = pendingQrScanResult
        pendingQrScanResult = null
        if (pendingQr != null) {
            try {
                pendingQr.success(null)
            } catch (_: Exception) {
                // Ignore if the Flutter reply channel already detached during activity teardown.
            }
        }
        completePendingMicPermission("denied")
        if (::nearbyScanner.isInitialized) {
            nearbyScanner.dispose()
        }
        if (::locationProvider.isInitialized) {
            locationProvider.dispose()
        }
        if (::capabilityHandler.isInitialized) {
            capabilityHandler.disposePendingPermissions()
        }
        speechRecognizer?.destroy()
        tts?.stop()
        tts?.shutdown()
        super.onDestroy()
    }
}
