package com.fieldcapture.settings

import android.content.Context
import com.fieldcapture.BuildConfig

/** Small set of user/debug settings, persisted in SharedPreferences. */
class AppSettings(context: Context) {
  private val p = context.getSharedPreferences("fieldcapture", Context.MODE_PRIVATE)

  var backendUrl: String
    get() = p.getString("backend_url", BuildConfig.DEFAULT_BACKEND_URL)!!
    set(v) = p.edit().putString("backend_url", v.trim()).apply()

  var apiToken: String
    get() = p.getString("api_token", BuildConfig.DEFAULT_API_TOKEN)!!
    set(v) = p.edit().putString("api_token", v.trim()).apply()

  var techId: String
    get() = p.getString("tech_id", "tech-01")!!
    set(v) = p.edit().putString("tech_id", v.trim()).apply()

  /** Use Mock Device Kit instead of real glasses. */
  var useMock: Boolean
    get() = p.getBoolean("use_mock", true)
    set(v) = p.edit().putBoolean("use_mock", v).apply()

  /**
   * auto = glasses speech when it is listening, phone recognizer otherwise; or force one.
   * Default: "phone" on the mock (it has no microphone of its own - see README), "auto" on glasses.
   */
  var voiceMode: String
    get() = p.getString("voice_mode", if (useMock) "phone" else "auto")!!
    set(v) = p.edit().putString("voice_mode", v).apply()

  /** auto | photo | stream. auto = in-stream photo on real glasses, best stream frame on the mock. */
  var frameSource: String
    get() = p.getString("frame_source", "auto")!!
    set(v) = p.edit().putString("frame_source", v).apply()

  /** measure_only records metrics but never asks for a retake (used to collect tuning data). */
  var gateMode: String
    get() = p.getString("gate_mode", "enforce")!!
    set(v) = p.edit().putString("gate_mode", v).apply()

  /** Swap U/V if the stream's undocumented YUV layout turns out to be NV21 (colours look wrong). */
  var swapUv: Boolean
    get() = p.getBoolean("swap_uv", false)
    set(v) = p.edit().putBoolean("swap_uv", v).apply()
}
