# Decisions, assumptions, cuts

Written for someone wearing gloves in an attic with no signal and no patience.

## Assumptions (the brief was silent; we chose)

| # | Assumption | Why |
|---|---|---|
| A1 | **DAT 1.1.0, not 1.0.** | The brief says "DAT 1.0", but session `pause()`/`resume()` was only added in 1.1.0 (CHANGELOG), and pause/resume is a core requirement. 1.1 is a superset; no 1.0 behaviour is relied on. |
| A2 | Android, not iOS. | Dev machine is Windows; iOS needs Xcode. |
| A3 | "On the device" checks = on the phone. | Third-party code cannot run on the glasses; the glasses stream to the phone over Bluetooth. |
| A4 | One job = one walk-through = one property visit. | Simplest unit the back office works with. |
| A5 | US conventions for sizes (sq ft, standard outlet plates) and English voice commands. | The line items are priced per sq ft / linear ft. |
| A6 | Line-item quantities are **drafts** for a human estimator, never final. | A wrong auto-estimate costs more than a slow one. Everything below 0.6 confidence is `needs_review`. |
| A7 | The back office is a laptop on the same LAN for the demo (plain HTTP). | Keeps setup under 10 minutes. Production would be HTTPS plus auth. |

## Product decisions

- **Never block the tech.** A failed frame gets one spoken instruction and an automatic retake. After 2 retakes, or if the tech says "keep it", the frame is saved and *flagged*. A dead end in a dark attic is worse than a flagged photo.
- **One instruction at a time.** "Too dark. Turn on your light.", not a list of problems. The priority order is dark > blur > framing > glare, because fixing the light usually fixes the blur too.
- **Retake prompts must be worth hearing.** Thresholds are tuned for **false-reject rate ≤ 5%** on usable frames first, and catch rate second. A prompt that fires on good frames gets switched off, and then it catches nothing.
- **Hold-still assist instead of "hold still" nagging.** After the shutter tone we wait 100–700 ms and keep the sharpest stream frame. Most motion blur comes from the head moving while speaking.
- **Implicit job start.** "capture nameplate" with no open job starts one. Forgetting "start job" shouldn't lose a capture.
- **Room carries over.** "capture damage, ceiling" after a kitchen capture is recorded as kitchen, with lower slot confidence and `room_source: previous capture`.
- **Notes never need the glasses.** They are saved even while the glasses are disconnected or reconnecting, and the disconnect announcement tells the tech so.
- **Rejected frames are kept,** flagged `rejected`, never extracted. They are evidence and the best source of real bad frames for tuning.
- **Commands are anchored.** "capture damage" only fires at the start of an utterance. Talking to a homeowner ("we'll capture the damage later") does nothing. A missed command gets repeated, while a false one pollutes the record.
- **"no" is not "note".** ASR sometimes hears "note" as "no", but accepting "no" would turn conversation into notes.
- **On-screen buttons exist** as a fallback for very loud rooms, but the flow never requires them.

## Engineering decisions

- **Session recovery:** DAT `STOPPED` is terminal. An unexpected stop, meaning the tech didn't ask for it, triggers backoff (1, 2, 4, 8, 15, 30 s, never giving up during a job), a wait for `linkState == CONNECTED`, and a **new** session. A session stuck in `STARTING` for 15 s is stopped and retried (observed in the wild: meta-wearables-dat-android#237). If the stream dies under a live session, the whole session is recycled rather than calling `removeCamera`.
- **Speech failover:** glasses Speech when it is listening or being attached, the phone's on-device recognizer otherwise, never both (they'd fight over the mic and double-fire). The phone recognizer lets go of the mic *before* glasses Speech starts. On the mock the default is **voice: phone** (the mock has no microphone of its own; see README). **No echo muting:** every prompt is worded so it never parses as a command (enforced by a unit test), so the mic hearing our own voice can't trigger anything. Muting would drop the tech's reply to a prompt ("Say resume job." followed by "resume job").
- **No microphone in the background without a job:** when the app is hidden and no job is open, listening and the foreground service stop. They come back when the app is visible again. During a job, they keep running.
- **Durability:** a capture exists once `meta.json` exists. The image is fsync'd first, then meta is written to a temp file, fsync'd and renamed. After a crash the open job is restored on relaunch.
- **Idempotent upload:** client-generated IDs, `PUT`, content hash on the server. A retry after a lost response returns `duplicate`. The image has a sha256 in its metadata, so a truncated upload gets `409` and is retried, not stored.
  - Metadata the server can never accept gets `422`. It is parked on the phone with a visible error, so it doesn't block the rest of the queue.
  - A wrong token or URL (`401`/`403`/`404`) is retried, never dropped.
  - Drains are serialized and loop until the queue is empty.
  - Retries come from two places: a network callback while the app is alive, and WorkManager with linear 30 s backoff when it isn't.
- **Extraction is never stale:** each result is stored with the hash of the upload it was computed from. If the phone re-sends a capture mid-extraction, the old result is discarded. `GET /record` always rebuilds from disk.
- **No job is lost to one bad value:** a malformed model reply becomes an extraction error, with the cost of its calls kept. A record that still fails the schema is stored as `partial` with `validation_error`, instead of not being stored at all.
- **File outbox instead of Room:** the plan said Room. Plain atomic files were simpler, have no annotation processor, and use the same layout as the server, so `adb pull` feeds the eval directly.
- **Metrics on the decoded JPEG:** the phone computes quality metrics on its own JPEG re-decoded, the same pixels the eval sees.
- **Undocumented YUV layout:** quality metrics only need the Y plane, which is first in every 4:2:0 layout. Colour conversion auto-detects planar vs semi-planar, with a U/V swap toggle.
- **Provider-agnostic extraction:** one OpenAI-compatible client covers xAI Grok, OpenAI, Gemini-compat and local servers. All responses are cached by content hash, so the eval is re-runnable for free and reviewers can replay it offline.
- **Size without depth:** scale comes from a known object on the same surface (outlet cover, switch plate, door height, letter paper). It falls back to the model's own estimate, at confidence ≤ 0.4. We report the bounding rectangle because repairs are cut and billed as rectangles.

## What we cut, and why

| Cut | Why |
|---|---|
| Full on-device damage-framing check | A real "is the damage cut off by the frame edge?" check needs a detector we couldn't train and validate in the time. On the device every capture gets a cheap **featureless** check (contrast too low: lens covered, nose against a blank wall); nameplates also get OCR framing (no text / cut off / too far). Damage cut-off is judged by the model after upload (`framing_ok`) and lowers confidence. |
| Moisture readings, drying logs | Out of scope for the 3 commands. Drying equipment days are a flagged 3-day default. |
| Real-time extraction feedback in the room | It needs signal, and nothing the tech does next depends on it. |
| Glasses-vs-phone stretch, sensor prototype | We picked size-without-depth + cost/latency. On the mock, "glasses" frames *are* phone frames, so a glasses-vs-phone comparison would mostly measure the mock. |
| Wake word | A wake word adds a failure mode, and anchored command grammar already ignores conversation. |
| Glasses capture-button shortcut | DAT `Inputs` supports it, so it's a strong week-2 item for gloved hands. |

## Known limitations

- **The Android app has not yet been compiled or run on a device** at the time of writing (see README status). Every DAT call was checked against the published 1.1.0 AAR signatures and Meta's samples, but not executed.
- **The phone must stay on screen during a walk-through.** We use DAT's raw (decoded) video stream, and the SDK pauses a raw stream as soon as the app leaves the foreground. The app keeps the screen on, shows over the lock screen, and tells the tech out loud if it gets hidden. The fix is to request the compressed HEVC stream, which keeps flowing in the background, and decode it with MediaCodec (as Meta's CameraAccess sample does). That's week-2 work, because it can't be verified without a device.
- Mock Device Kit cannot simulate a Bluetooth link that degrades rather than drops, thermal pauses, battery, real HFP/PCM audio, or stream/photo contention. "Power off" is our stand-in for a mid-walk drop.
- DAT Speech publishes on a `StateFlow`, so two identical final transcripts in a row ("capture nameplate" twice) can arrive once. The phone path doesn't have this problem.
- In-stream `capturePhoto()` on the mock may return the mock's configured still image, not the live feed. So `frame source: auto` uses the best stream frame on the mock and the photo on real glasses.
- The serial-date decoders cover a few water-heater brands (Bradford White, A.O. Smith family) and are used only as a cross-check.
- Phone and server clocks are reconciled with a per-request skew estimate. Latency numbers are accurate to network RTT, well under 1 s.
