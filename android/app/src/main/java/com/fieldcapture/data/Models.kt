package com.fieldcapture.data

import kotlinx.serialization.ExperimentalSerializationApi
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonNamingStrategy

/** Wire + disk format. Field names become snake_case JSON (matches the backend). */
@OptIn(ExperimentalSerializationApi::class)
val FcJson = Json {
  namingStrategy = JsonNamingStrategy.SnakeCase
  ignoreUnknownKeys = true
  explicitNulls = false
  encodeDefaults = true
  prettyPrint = false
}

@Serializable
data class CommandInfo(
    val transcript: String,
    val voiceSource: String,
    val asrConfidence: Float? = null,
    val slots: Map<String, String?> = emptyMap(),
    val slotConfidence: Map<String, Float> = emptyMap(),
)

@Serializable
data class DeviceInfo(
    val frameSource: String,          // photo | stream_frame
    val glasses: String,              // mock_rayban_meta | rayban_meta | ...
    val linkPhase: String,
    val streamFps: Float? = null,
    val yuvLayout: String? = null,
)

@Serializable
data class ImageInfo(val width: Int, val height: Int, val sha256: String, val bytes: Int)

@Serializable
data class QualityInfo(
    val verdict: String,                    // pass | fail
    val reasons: List<String>,
    val flaggedReasons: List<String> = emptyList(), // failed but accepted after max retakes / "keep it"
    val metrics: Map<String, Double>,
    val thresholdsVersion: String,
    val gateMode: String = "enforce",       // enforce | measure_only
    val captureMs: Long? = null,
)

@Serializable
data class OcrBlockInfo(val text: String, val box: List<Int>)

@Serializable
data class OcrInfo(val text: String, val blocks: List<OcrBlockInfo>, val ms: Long)

@Serializable
data class ContextInfo(val currentRoom: String? = null)

@Serializable
data class CaptureMeta(
    val jobId: String,
    val captureId: String,
    val seq: Int,
    val type: String,                 // nameplate | damage | note
    val status: String,               // accepted | rejected
    val attempt: Int = 1,
    val retakeOf: String? = null,
    val capturedAt: String,
    val command: CommandInfo,
    val device: DeviceInfo? = null,
    val image: ImageInfo? = null,
    val quality: QualityInfo? = null,
    val ocr: OcrInfo? = null,
    val noteText: String? = null,
    val context: ContextInfo? = null,
    val appVersion: String,
)

@Serializable
data class SessionEvent(val t: String, val type: String, val detail: String = "")

@Serializable
data class JobState(
    val jobId: String,
    val startedAt: String,
    val endedAt: String? = null,
    val techId: String,
    val label: String? = null,
    val nextSeq: Int = 1,
    val events: List<SessionEvent> = emptyList(),
    val voiceSource: String? = null,
)

@Serializable
data class JobManifest(
    val jobId: String,
    val startedAt: String,
    val endedAt: String?,
    val techId: String,
    val label: String?,
    val appVersion: String,
    val device: Map<String, String>,
    val voiceSource: String?,
    val captureIds: List<String>,
    val sessionEvents: List<SessionEvent>,
)

@Serializable
data class UploadMarker(val uploadedAt: String, val serverStatus: String)
