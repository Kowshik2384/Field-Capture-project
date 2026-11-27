package com.fieldcapture.ui

import android.content.Context
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.fieldcapture.diag.Diagnostics
import com.fieldcapture.settings.AppSettings
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/**
 * Shown instead of the app after a crash (once), or when the app could not start at all.
 * Needs nothing from the app graph, so it works even when that is what failed.
 */
@Composable
fun CrashScreen(context: Context, settings: AppSettings, startupFailed: Boolean, onContinue: () -> Unit) {
  val crash = remember { Diagnostics.lastCrash(context) ?: "(no crash text saved)" }
  var url by remember { mutableStateOf(settings.backendUrl) }
  var token by remember { mutableStateOf(settings.apiToken) }
  var status by remember { mutableStateOf("") }
  MaterialTheme(colorScheme = darkColorScheme()) {
    Surface(Modifier.fillMaxSize(), color = Color(0xFF101418), contentColor = Color.White) {
      Column(
          Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(12.dp),
          verticalArrangement = Arrangement.spacedBy(8.dp),
      ) {
        Text(if (startupFailed) "FieldCapture could not start" else "FieldCapture crashed last time",
            fontSize = 22.sp, fontWeight = FontWeight.Bold, color = Color(0xFFFF8A80))
        Text("Send or share the logs below so the bug can be fixed. No cable or laptop needed.", fontSize = 14.sp)
        OutlinedTextField(url, { url = it; settings.backendUrl = it }, Modifier.fillMaxWidth(),
            label = { Text("Back-office URL") }, singleLine = true)
        OutlinedTextField(token, { token = it; settings.apiToken = it }, Modifier.fillMaxWidth(),
            label = { Text("API token (if the back office has one)") }, singleLine = true)
        DiagnosticsButtons(context, settings) { status = it }
        if (status.isNotBlank()) Text(status, fontSize = 14.sp)
        if (!startupFailed) {
          Button(onClick = onContinue, modifier = Modifier.fillMaxWidth()) { Text("Continue to the app") }
        }
        Text(crash, fontSize = 11.sp, fontFamily = FontFamily.Monospace)
      }
    }
  }
}

/** Card at the bottom of the main screen. */
@Composable
fun DiagnosticsCard(settings: AppSettings) {
  val context = LocalContext.current
  var status by remember { mutableStateOf("") }
  val crash = remember { Diagnostics.lastCrash(context)?.lineSequence()?.take(3)?.joinToString("\n") }
  Card(Modifier.fillMaxWidth()) {
    Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
      Text("Diagnostics", fontWeight = FontWeight.Bold)
      Text("Something wrong? Send the app's logs to the back office (backend/data/diagnostics) or share them.",
          fontSize = 12.sp)
      if (crash != null) Text("last crash: $crash", fontSize = 11.sp, color = Color(0xFFFF8A80))
      DiagnosticsButtons(context, settings) { status = it }
      if (status.isNotBlank()) Text(status, fontSize = 12.sp)
    }
  }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun DiagnosticsButtons(context: Context, settings: AppSettings, onStatus: (String) -> Unit) {
  val scope = rememberCoroutineScope()
  var busy by remember { mutableStateOf(false) }
  FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
    Button(onClick = {
      if (!busy) {
        busy = true
        onStatus("Sending...")
        scope.launch {
          val msg = withContext(Dispatchers.IO) { Diagnostics.send(context, settings) }
          busy = false
          onStatus(msg)
        }
      }
    }) { Text("Send logs to back office") }
    OutlinedButton(onClick = {
      scope.launch {
        val text = withContext(Dispatchers.IO) { Diagnostics.report(context) }
        runCatching { context.startActivity(Diagnostics.shareIntent(text)) }
            .onFailure { onStatus("Could not open the share sheet: $it") }
      }
    }) { Text("Share logs") }
  }
}
