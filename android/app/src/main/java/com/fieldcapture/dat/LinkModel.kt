package com.fieldcapture.dat

/** App-level view of the glasses link, derived from DAT session + stream state. */
enum class LinkPhase { IDLE, CONNECTING, STREAMING, PAUSED, RECONNECTING, STOPPED }

data class LinkStatus(
    val phase: LinkPhase = LinkPhase.IDLE,
    val detail: String = "",
    val sessionState: String = "-",
    val streamState: String = "-",
    val attempt: Int = 0,
    val lastError: String? = null,
    val fps: Float = 0f,
    val speechState: String = "-",
    val deviceName: String? = null,
)

/** Something the job log should record (and maybe say out loud). */
data class LinkEvent(val type: String, val detail: String = "")

/**
 * Reconnect backoff: 1, 2, 4, 8, 15, 30, 30 ... seconds. Never gives up while a job is open: a tech
 * in an attic would rather the app keep trying than make them dig out the phone.
 */
class ReconnectPolicy(private val stepsMs: List<Long> = listOf(1_000, 2_000, 4_000, 8_000, 15_000, 30_000)) {
  fun delayFor(attempt: Int): Long = stepsMs[(attempt - 1).coerceIn(0, stepsMs.size - 1)]
}

/**
 * Pure mapping from what the SDK reports + what the tech asked for -> what we show / do.
 * Kept separate from GlassesLink so the rules are unit-tested without the SDK.
 */
object LinkRules {
  enum class Session { IDLE, STARTING, STARTED, PAUSED, STOPPING, STOPPED }

  fun phase(
      session: Session?,
      streaming: Boolean,
      wantRunning: Boolean,
      reconnecting: Boolean,
      streamPaused: Boolean = false,
  ): LinkPhase = when {
    !wantRunning && (session == null || session == Session.STOPPED) -> LinkPhase.STOPPED
    reconnecting -> LinkPhase.RECONNECTING
    session == null || session == Session.IDLE || session == Session.STARTING -> LinkPhase.CONNECTING
    session == Session.PAUSED -> LinkPhase.PAUSED
    session == Session.STARTED && streamPaused -> LinkPhase.PAUSED   // cap-touch tap pauses the stream only
    session == Session.STARTED && streaming -> LinkPhase.STREAMING
    session == Session.STARTED -> LinkPhase.CONNECTING
    session == Session.STOPPING -> if (wantRunning) LinkPhase.RECONNECTING else LinkPhase.STOPPED
    else -> if (wantRunning) LinkPhase.RECONNECTING else LinkPhase.STOPPED
  }

  /** A STOPPED session the tech did not ask for is a drop-out, and we reconnect. */
  fun shouldReconnect(stoppedSession: Boolean, wantRunning: Boolean): Boolean = stoppedSession && wantRunning

  /** Capture is only allowed with fresh frames: a frozen last frame is worse than no frame. */
  fun canCapture(phase: LinkPhase, lastFrameAgeMs: Long?, maxAgeMs: Long = 1_500): Boolean =
      phase == LinkPhase.STREAMING && lastFrameAgeMs != null && lastFrameAgeMs <= maxAgeMs
}
