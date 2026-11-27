package com.fieldcapture

import com.fieldcapture.capture.OcrBlock
import com.fieldcapture.capture.OcrSummary
import com.fieldcapture.capture.QualityGate
import com.fieldcapture.capture.QualityMetrics
import com.fieldcapture.capture.QualityThresholds
import com.fieldcapture.dat.LinkPhase
import com.fieldcapture.dat.LinkRules
import com.fieldcapture.dat.LinkRules.Session
import com.fieldcapture.dat.ReconnectPolicy
import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class QualityGateAndLinkTest {
  private val t = QualityThresholds.parse(File("../../shared/config/quality_thresholds.json").readText())
  private val gate = QualityGate(t)

  private fun metrics(luma: IntArray, w: Int, h: Int) = QualityMetrics.fromLuma(luma, w, h, t.downscaleLongSide)

  @Test fun darkFlatFrameFailsDarkFirst() {
    val v = gate.judge(metrics(IntArray(640 * 480) { 10 }, 640, 480), "damage", null)
    assertFalse(v.passed)
    assertEquals("dark", v.reasons.first())
    assertEquals("Too dark. Turn on your light.", v.prompt)
  }

  @Test fun sharpNoisePasses() {
    val rnd = java.util.Random(3)
    val v = gate.judge(metrics(IntArray(640 * 480) { 60 + rnd.nextInt(160) }, 640, 480), "damage", null)
    assertTrue(v.reasons.toString(), v.passed)
  }

  @Test fun nameplateFraming() {
    val rnd = java.util.Random(4)
    val m = metrics(IntArray(640 * 480) { 60 + rnd.nextInt(160) }, 640, 480)
    val cut = OcrSummary.from(listOf(OcrBlock("MODEL ABC123 SERIAL 99887766", 0, 100, 300, 200)), 640, 480, t.nameplateEdgeMarginFrac)
    assertEquals(listOf("cut_off"), gate.judge(m, "nameplate", cut).reasons)
    assertEquals(listOf("no_text"), gate.judge(m, "nameplate", OcrSummary.from(emptyList(), 640, 480, 0.02)).reasons)
  }

  @Test fun linkPhases() {
    assertEquals(LinkPhase.STREAMING, LinkRules.phase(Session.STARTED, streaming = true, wantRunning = true, reconnecting = false))
    assertEquals(LinkPhase.PAUSED, LinkRules.phase(Session.PAUSED, streaming = false, wantRunning = true, reconnecting = false))
    // a cap-touch tap pauses the STREAM while the session stays STARTED: still "paused", not "connecting"
    assertEquals(LinkPhase.PAUSED, LinkRules.phase(Session.STARTED, streaming = false, wantRunning = true, reconnecting = false, streamPaused = true))
    assertEquals(LinkPhase.CONNECTING, LinkRules.phase(Session.STARTED, streaming = false, wantRunning = true, reconnecting = false))
    assertEquals(LinkPhase.RECONNECTING, LinkRules.phase(Session.STOPPED, streaming = false, wantRunning = true, reconnecting = true))
    assertEquals(LinkPhase.STOPPED, LinkRules.phase(Session.STOPPED, streaming = false, wantRunning = false, reconnecting = false))
    assertTrue(LinkRules.shouldReconnect(stoppedSession = true, wantRunning = true))
    assertFalse(LinkRules.shouldReconnect(stoppedSession = true, wantRunning = false))
    assertFalse(LinkRules.canCapture(LinkPhase.STREAMING, lastFrameAgeMs = 4_000))
    assertTrue(LinkRules.canCapture(LinkPhase.STREAMING, lastFrameAgeMs = 200))
  }

  @Test fun backoffCaps() {
    val p = ReconnectPolicy()
    assertEquals(1_000, p.delayFor(1))
    assertEquals(30_000, p.delayFor(50))
  }
}
