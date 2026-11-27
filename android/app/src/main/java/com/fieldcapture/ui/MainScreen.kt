package com.fieldcapture.ui

import android.net.Uri
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Card
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.fieldcapture.AppGraph
import com.fieldcapture.dat.LinkPhase
import com.fieldcapture.job.JobPhase
import com.fieldcapture.voice.Command
import com.fieldcapture.data.CaptureMeta
import com.meta.wearable.dat.core.Wearables
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

class ScreenActions(
    val register: () -> Unit,
    val unregister: () -> Unit,
    val requestCamera: () -> Unit,
    val requestMic: () -> Unit,
    val setUpMock: () -> Unit,
)

@Composable
fun MainScreen(g: AppGraph, datPermissions: StateFlow<String>, actions: ScreenActions) {
  MaterialTheme(colorScheme = darkColorScheme()) {
    Column(
        Modifier.fillMaxSize().background(Color(0xFF101418)).verticalScroll(rememberScrollState()).padding(12.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
      StatusCard(g)
      ControlsCard(g)
      RecentCard(g)
      ChaosCard(g)
      SetupCard(g, datPermissions, actions)
      LogCard(g)
      DiagnosticsCard(g.settings)
    }
  }
}

@Composable
private fun StatusCard(g: AppGraph) {
  val job by g.jobs.ui.collectAsState()
  val link by g.glasses.status.collectAsState()
  val voice by g.voice.activeSource.collectAsState()
  val pending by g.store.pendingCount.collectAsState()
  val sync by g.uploader.status.collectAsState()
  val preview by g.glasses.preview.collectAsState()
  val spoken by g.speaker.lastSpoken.collectAsState()
  val linkColor = when (link.phase) {
    LinkPhase.STREAMING -> Color(0xFF2E7D32)
    LinkPhase.PAUSED -> Color(0xFFF9A825)
    LinkPhase.RECONNECTING, LinkPhase.CONNECTING -> Color(0xFFEF6C00)
    else -> Color(0xFF616161)
  }
  Card(Modifier.fillMaxWidth()) {
    Column(Modifier.padding(12.dp)) {
      Row(verticalAlignment = Alignment.CenterVertically) {
        Column(Modifier.weight(1f)) {
          Text(when (job.phase) { JobPhase.NO_JOB -> "No job"; JobPhase.ACTIVE -> "Job running"; JobPhase.PAUSED -> "Job paused" },
              fontSize = 26.sp, fontWeight = FontWeight.Bold)
          Text("${job.accepted} photos · ${job.notes} notes · ${job.rejected} retakes", fontSize = 16.sp)
          Text("Room: ${job.lastRoom ?: "-"}", fontSize = 16.sp)
        }
        preview?.let { Image(it.asImageBitmap(), "glasses preview", Modifier.width(90.dp).height(160.dp)) }
      }
      Spacer(Modifier.height(8.dp))
      Text("Glasses: ${link.phase}${if (link.detail.isNotBlank()) " - ${link.detail}" else ""}",
          Modifier.background(linkColor).padding(6.dp).fillMaxWidth(), fontSize = 18.sp)
      Text("session ${link.sessionState} · stream ${link.streamState} · ${"%.0f".format(link.fps)} fps · speech ${link.speechState}", fontSize = 12.sp)
      link.lastError?.let { Text("last error: $it", fontSize = 12.sp, color = Color(0xFFFF8A80)) }
      Text("Voice: $voice", fontSize = 14.sp)
      Text("Upload queue: $pending waiting" + (sync.lastError?.let { " · $it" } ?: ""),
          fontSize = 14.sp, color = if (pending == 0) Color(0xFFA5D6A7) else Color(0xFFFFCC80))
      if (sync.parked > 0) Text("${sync.parked} item(s) refused by the back office - kept on phone, see log",
          fontSize = 13.sp, color = Color(0xFFFF8A80))
      Spacer(Modifier.height(6.dp))
      Text("Heard: ${job.lastHeard}", fontSize = 15.sp)
      Text("Said: $spoken", fontSize = 15.sp)
      Text(job.lastAction, fontSize = 18.sp, fontWeight = FontWeight.SemiBold)
    }
  }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun ControlsCard(g: AppGraph) {
  val job by g.jobs.ui.collectAsState()
  Card(Modifier.fillMaxWidth()) {
    Column(Modifier.padding(12.dp)) {
      Text("Voice first. Big buttons are the fallback.", fontSize = 12.sp)
      FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        val big = Modifier.height(64.dp)
        if (job.phase == JobPhase.NO_JOB) BigButton("Start job", big) { g.jobs.handle(Command.StartJob) }
        else BigButton("End job", big, Color(0xFFC62828)) { g.jobs.handle(Command.EndJob) }
        if (job.phase == JobPhase.ACTIVE) BigButton("Pause", big) { g.jobs.handle(Command.PauseJob) }
        if (job.phase == JobPhase.PAUSED) BigButton("Resume", big) { g.jobs.handle(Command.ResumeJob) }
        BigButton("Nameplate", big) { g.jobs.handle(Command.CaptureNameplate) }
        // room left empty on purpose: the controller carries it over from the last capture
        BigButton("Damage", big) { g.jobs.handle(Command.CaptureDamage(null, null, null, 0f, 0f, "")) }
        BigButton("Keep it", big) { g.jobs.handle(Command.Keep) }
      }
    }
  }
}

@Composable
private fun BigButton(label: String, modifier: Modifier, color: Color = Color(0xFF1565C0), onClick: () -> Unit) {
  Button(onClick, modifier, colors = ButtonDefaults.buttonColors(containerColor = color)) { Text(label, fontSize = 18.sp) }
}

@Composable
private fun RecentCard(g: AppGraph) {
  val pending by g.store.pendingCount.collectAsState()
  val job by g.jobs.ui.collectAsState()
  var recent by remember { mutableStateOf<List<Pair<CaptureMeta, Boolean>>>(emptyList()) }
  LaunchedEffect(pending, job.accepted, job.rejected, job.notes) {
    recent = withContext(Dispatchers.IO) { runCatching { g.store.recentCaptures(8) }.getOrDefault(emptyList()) }
  }
  Card(Modifier.fillMaxWidth()) {
    Column(Modifier.padding(12.dp)) {
      Text("Recent captures", fontWeight = FontWeight.Bold)
      if (recent.isEmpty()) Text("none yet", fontSize = 13.sp)
      for ((m, up) in recent) {
        val q = m.quality
        val what = when (m.type) {
          "note" -> "note: ${m.noteText?.take(40)}"
          "damage" -> "damage ${m.command.slots["room"] ?: "?"} / ${m.command.slots["surface"] ?: "?"}"
          else -> m.type
        }
        val qs = q?.let { " · ${it.verdict}${if (it.reasons.isNotEmpty()) " " + it.reasons.joinToString() else ""} · luma ${"%.0f".format(it.metrics["mean_luma"] ?: 0.0)} · sharp ${"%.0f".format(it.metrics["lap_tile_p90"] ?: 0.0)}" } ?: ""
        Text("${if (up) "✓" else "…"} #${m.seq}.${m.attempt} ${m.status} · $what$qs", fontSize = 12.sp,
            color = if (m.status == "rejected") Color(0xFFFFAB91) else Color.Unspecified)
      }
    }
  }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun ChaosCard(g: AppGraph) {
  val mock by g.mock.state.collectAsState()
  var inject by remember { mutableStateOf("capture damage kitchen north wall") }
  var frameSource by remember { mutableStateOf(g.settings.frameSource) }
  var gateMode by remember { mutableStateOf(g.settings.gateMode) }
  var swapUv by remember { mutableStateOf(g.settings.swapUv) }
  val ui = rememberCoroutineScope()
  val videoPicker = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri: Uri? -> uri?.let { g.mock.feedVideo(it) } }
  val imagePicker = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri: Uri? -> uri?.let { g.mock.capturedImage(it) } }
  if (!g.settings.useMock) return
  Card(Modifier.fillMaxWidth()) {
    Column(Modifier.padding(12.dp)) {
      Text("Mock Device Kit - chaos panel", fontWeight = FontWeight.Bold)
      Text("power ${on(mock.poweredOn)} · unfolded ${on(mock.unfolded)} · worn ${on(mock.donned)} · feed ${mock.feed}", fontSize = 12.sp)
      Text("speech: ${mock.speechSource} · ${mock.lastAction}", fontSize = 12.sp)
      FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
        Small("Power off (drop)") { g.mock.powerOff() }
        Small("Power on + wear") { g.mock.powerOnAndWear() }
        Small("Fold") { g.mock.fold() }
        Small("Unfold") { g.mock.unfold() }
        Small("Doff") { g.mock.doff() }
        Small("Don") { g.mock.don() }
        Small("Tap (pause)") { g.mock.tap() }
        Small("Tap+hold (stop)") { g.mock.tapAndHold() }
        Small("Feed: phone cam") { g.mock.feedPhoneCamera() }
        Small("Feed: H.265 video") { videoPicker.launch(arrayOf("video/*")) }
        Small("Photo image") { imagePicker.launch(arrayOf("image/*")) }
        Small("Live ASR") { g.mock.liveAsr() }
        Small("Deny glasses camera") { g.mock.setCameraPermission(false) }
        Small("Allow glasses camera") {
          g.mock.setCameraPermission(true)
          ui.launch { delay(500); g.glasses.retryCapabilities() }
        }
      }
      Row(verticalAlignment = Alignment.CenterVertically) {
        OutlinedTextField(inject, { inject = it }, Modifier.weight(1f), label = { Text("inject transcript") }, singleLine = true)
        Small("Say") { g.mock.inject(inject) }
      }
      Row(verticalAlignment = Alignment.CenterVertically) {
        Text("frame: ", fontSize = 13.sp)
        for (m in listOf("auto", "stream", "photo")) Small(if (frameSource == m) "[$m]" else m) { frameSource = m; g.settings.frameSource = m }
      }
      Row(verticalAlignment = Alignment.CenterVertically) {
        Text("gate: ", fontSize = 13.sp)
        for (m in listOf("enforce", "measure_only")) Small(if (gateMode == m) "[$m]" else m) { gateMode = m; g.settings.gateMode = m }
      }
      Row(verticalAlignment = Alignment.CenterVertically) {
        Text("swap U/V (colours wrong?)", fontSize = 13.sp, modifier = Modifier.weight(1f))
        Switch(swapUv, { swapUv = it; g.settings.swapUv = it })
      }
      Text("YUV layout detected: ${g.glasses.frames.layout}", fontSize = 12.sp)
    }
  }
}

private fun on(b: Boolean) = if (b) "yes" else "no"

@Composable
private fun Small(label: String, onClick: () -> Unit) {
  OutlinedButton(onClick, Modifier.padding(vertical = 2.dp)) { Text(label, fontSize = 12.sp) }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun SetupCard(g: AppGraph, datPermissions: StateFlow<String>, a: ScreenActions) {
  val ready by g.datReady.collectAsState()
  val perms by datPermissions.collectAsState()
  var url by remember { mutableStateOf(g.settings.backendUrl) }
  var token by remember { mutableStateOf(g.settings.apiToken) }
  var tech by remember { mutableStateOf(g.settings.techId) }
  var useMock by remember { mutableStateOf(g.settings.useMock) }
  var voiceMode by remember { mutableStateOf(g.settings.voiceMode) }
  Card(Modifier.fillMaxWidth()) {
    Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
      Text("Setup", fontWeight = FontWeight.Bold)
      if (ready) {
        val reg by Wearables.registrationState.collectAsState()
        Text("Registration: $reg", fontSize = 13.sp)
      } else {
        Text("Registration: waiting for Bluetooth permission / SDK init", fontSize = 13.sp)
      }
      Text("Glasses permissions: $perms", fontSize = 13.sp)
      FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
        Small("Register with Meta AI") { a.register() }
        Small("Unregister") { a.unregister() }
        Small("Grant glasses camera") { a.requestCamera() }
        Small("Grant glasses mic") { a.requestMic() }
        Small("Set up mock glasses") { a.setUpMock() }
      }
      Row(verticalAlignment = Alignment.CenterVertically) {
        Text("Use Mock Device Kit (restart app after change)", Modifier.weight(1f), fontSize = 13.sp)
        Switch(useMock, { useMock = it; g.settings.useMock = it })
      }
      Row(verticalAlignment = Alignment.CenterVertically) {
        Text("voice (restart app): ", fontSize = 13.sp)
        for (m in listOf("auto", "glasses", "phone")) Small(if (voiceMode == m) "[$m]" else m) { voiceMode = m; g.settings.voiceMode = m }
      }
      OutlinedTextField(url, { url = it; g.settings.backendUrl = it }, Modifier.fillMaxWidth(), label = { Text("Back-office URL") }, singleLine = true)
      OutlinedTextField(token, { token = it; g.settings.apiToken = it }, Modifier.fillMaxWidth(),
          label = { Text("API token (same as FC_API_TOKEN on the back office)") }, singleLine = true)
      OutlinedTextField(tech, { tech = it; g.settings.techId = it }, Modifier.fillMaxWidth(), label = { Text("Tech ID") }, singleLine = true)
      Text("Thresholds: ${g.thresholds.version}${if (g.thresholds.provisional) " (PROVISIONAL)" else ""}", fontSize = 12.sp)
    }
  }
}

@Composable
private fun LogCard(g: AppGraph) {
  val job by g.jobs.ui.collectAsState()
  Card(Modifier.fillMaxWidth()) {
    Column(Modifier.padding(12.dp)) {
      Text("Event log", fontWeight = FontWeight.Bold)
      for (l in job.log.take(15)) Text(l, fontSize = 11.sp)
    }
  }
}
