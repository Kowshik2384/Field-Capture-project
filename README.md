# FieldCapture

Hands-free field capture on Meta AI glasses. A tech walks a water-damage job and talks:

> "start job" · "capture nameplate" · "capture damage, kitchen, north wall" · "note: subfloor soft by the cabinet" · "end job"

The phone checks every frame on the spot (dark / blurry / badly framed → one spoken fix, automatic retake), queues everything locally, uploads when there is signal, and the back office gets one JSON job record with extracted fields, a confidence on every field, and draft estimate line items traced back to the captures they came from.

Built on Meta Wearables Device Access Toolkit (DAT) **1.1.0** for Android, prototyped on **Mock Device Kit**.

> **Status (keep this honest):** backend, eval harness and tests run and pass on this machine (`pytest`: 57 passed, including regression tests for every defect found in four review rounds).
> The Android app is written against the DAT 1.1.0 API. Every SDK call was checked against the published 1.1.0 library signatures and Meta's own samples, but the app has **not yet been compiled or run on a phone**.
> Every accuracy, threshold, cost and latency number in this repo comes from `eval/` and is **TBD until the test set is captured**. No numbers have been typed in by hand.
> [samples/synthetic/](samples/synthetic/) holds three **synthetic** example records (real pipeline, generated images, scripted model replies) that show the output format. They are labeled as such and are not measurements.

---

## Architecture

```mermaid
flowchart LR
  subgraph Glasses["Glasses (Mock Device Kit)"]
    CAM[Camera stream 720p@15]
    SPK[Speech capability]
  end
  subgraph Phone["Android phone - works fully offline"]
    LINK[GlassesLink<br/>session state machine<br/>reconnect + backoff]
    VOICE[VoiceRouter<br/>glasses speech / phone ASR failover]
    PARSE[CommandParser<br/>CommandRegistry]
    CAP[CaptureCoordinator<br/>best frame → JPEG → metrics<br/>+ ML Kit OCR → verdict]
    TTS[Speaker<br/>retake prompts]
    STORE[(JobStore outbox<br/>atomic files)]
    UP[UploadWorker<br/>WorkManager, idempotent PUT]
  end
  subgraph Back["Back office (FastAPI)"]
    API[/v1/jobs/.../captures<br/>/manifest/]
    EX[Extractors<br/>nameplate · damage · note]
    LLM[[Vision LLM<br/>OpenAI-compatible: Gemini / Grok]]
    CONF[Validators + confidence]
    SIZE[Size from reference object]
    LI[Line-item rules<br/>15 codes]
    REC[Job record<br/>JSON Schema validated]
  end
  EVAL[eval/ harness<br/>same Python code]
  CAM --> LINK --> CAP
  SPK --> LINK --> VOICE
  VOICE --> PARSE --> CAP
  CAP --> TTS
  CAP --> STORE --> UP -->|when signal| API --> EX --> LLM
  EX --> CONF --> REC
  EX --> SIZE --> REC
  REC --> LI
  EVAL -.imports.-> EX
  EVAL -.same thresholds file.-> CAP
```

Key decisions (full list in [docs/DECISIONS.md](docs/DECISIONS.md)):

- **Everything the tech depends on in the room runs on the phone, offline:** voice, quality gate, OCR framing check, storage. Extraction runs in the back office because nothing the tech does next depends on it.
- **One quality algorithm, two implementations, proven identical:** [quality.py](backend/app/quality.py) ↔ [QualityMetrics.kt](android/app/src/main/java/com/fieldcapture/capture/QualityMetrics.kt), checked by parity tests on shared golden images. Thresholds live in one file ([shared/config/quality_thresholds.json](shared/config/quality_thresholds.json)) that the eval tunes and the APK bundles.
- **The model never picks line items.** It reports what it sees. Deterministic rules in [line_items.py](backend/app/line_items.py) turn that into quantities, and every item lists the capture IDs it came from.
- **Confidence isn't the model's word for it.** The model's score is adjusted by checks it can't influence: on-device OCR agreement, format validators, serial-number date decoders and frame quality ([confidence.py](backend/app/confidence.py)). The eval reports AUROC/ECE for raw vs adjusted.

## Setup (target: under 10 minutes)

**Back office** (Python 3.11+):

```powershell
python -m venv .venv
.venv\Scripts\pip install -r backend\requirements.txt
copy backend\.env.example backend\.env      # set FC_API_KEY, FC_MODEL, prices
.venv\Scripts\python tools\smoke_provider.py   # one real call per capture type: proves key + model work
cd backend; ..\.venv\Scripts\uvicorn app.main:app --host 0.0.0.0 --port 8000
```

No API key? Set `FC_CACHE_MODE=replay`. The eval and sample jobs replay from `eval/cache/` with no network.

**App, fastest path (no build tools):** every push is built and tested by GitHub Actions ([build.yml](.github/workflows/build.yml)). On the Android 12+ phone, open this repo's **Releases > latest-apk**, download `FieldCapture.apk`, allow "install unknown apps" for the browser, and install it. Then open **Setup** in the app and set the back-office URL (`http://<laptop-LAN-IP>:8000`) and the API token if the back office has one.

**No local toolchain at all:** run the back office in a GitHub Codespace and build in Actions. See [docs/CLOUD_SETUP.md](docs/CLOUD_SETUP.md). The app's **Diagnostics > Send logs** button uploads its own logs and last crash to the back office, so it can be debugged without a USB cable.

**App, from source** (Android 12+ phone; Meta AI app not needed with the mock):

1. Install Android Studio (bundles JDK 17 + SDK). Open the `android/` folder.
2. Create `android/local.properties` with `fc_backend_url=http://<your-laptop-LAN-IP>:8000`. The phone and the laptop must be on the same Wi-Fi.
3. Run ▶ on the phone. Grant mic/camera/Bluetooth. With "Use Mock Device Kit" on (the default), the app pairs mock Ray-Ban Meta glasses that use the phone's back camera as their camera.
4. Optional, real-video feed: `tools\transcode_h265.ps1 my_walk.mp4` (the mock only accepts H.265), then `adb push` it and pick it in the chaos panel.

**Tests:** `cd backend; ..\.venv\Scripts\python -m pytest -q` and `cd android; .\gradlew test`.

## Voice path and why the mock uses the phone mic

On real glasses there are two ways to get the tech's voice to the app: Bluetooth HFP (8/16 kHz mono mic audio) or DAT's experimental on-glasses **Speech** capability, which sends text instead of audio. We use Speech, because text costs no link bandwidth and the video stream already needs it.

**Mock Device Kit has no real microphone path.** It produces no PCM audio frames, and there's no HFP device to route to. Its Speech capability can only relay text that is injected or the **phone's** own recognizer (`LIVE_DEVICE_ASR`). So on the mock the voice is physically always captured by the phone mic. The app therefore defaults to **voice: phone** with the mock: Android's on-device recognizer, which works without signal. That is a single, predictable path, and the mock's speech relay and our recognizer never fight over the mic. **voice: auto** (the default on real glasses) uses glasses Speech while it is listening and fails over to the phone recognizer when it isn't. You can select it on the mock too, to exercise the DAT Speech code path. The chaos panel's "inject transcript" sends typed text through the same DAT Speech pipeline, for deterministic demos.

## Voice commands

| Say | Does |
|---|---|
| `start job` / `end job` | open / close the job (a capture with no job open starts one automatically) |
| `pause job` / `resume job` | pauses the DAT session (camera off), resumes it |
| `capture nameplate` | photo + on-device OCR framing check |
| `capture damage [room] [surface]` | e.g. "capture damage kitchen north wall"; the room carries over from the last capture if not said |
| `note: [free text]` | saved instantly, works even while the glasses are disconnected |
| `keep it` / `retake` | answer a retake prompt early |
| `status` | spoken count of photos, notes, and uploads waiting |

## Demo script (5 minutes, one take, own space)

1. Back office running on the laptop. App open, chaos panel visible, mock glasses streaming from the phone camera.
2. "start job". At the water heater (or any appliance): "capture nameplate". It says "Nameplate saved."
3. **Bad frame caught:** cover the lens or turn the light off, then "capture damage, kitchen, north wall". You hear "Too dark. Turn on your light. Retaking." Fix it, and the retake is accepted.
4. "note: subfloor soft by the cabinet". You hear "Noted."
5. **Disconnect caught:** chaos panel, then **Power off (drop)**. You hear "Glasses disconnected. Reconnecting. Notes still work." Say a note while it's disconnected. Then **Power on + wear**, and you hear "Glasses reconnected."
6. **No signal:** airplane mode on, take one more capture, and the upload queue shows it waiting. Airplane mode off, and the queue drains.
7. "end job". Show `GET /v1/jobs/<id>/record` on the laptop: fields with confidences, the rejected retake kept as evidence, line items with `derived_from`, and session events showing the disconnect.

## Evaluation

See [docs/EVAL_REPORT.md](docs/EVAL_REPORT.md) and [eval/README.md](eval/README.md). Pipeline: capture through the app → `tools/pull_captures.ps1` → `eval/import_captures.py` → label the TODOs → `eval/tune_thresholds.py` (tune split) → `eval/run_eval.py` (test split) → `eval/cost_latency.py --records samples` (stretch goal: cost per job, capture-to-record latency, and the effect of cutting image size and cropping).

## Deliverables map

| Brief asks for | Where |
|---|---|
| Code + history | this repo |
| Architecture diagram | above |
| Eval report | [docs/EVAL_REPORT.md](docs/EVAL_REPORT.md) |
| Research memo | [docs/MEMO.md](docs/MEMO.md) |
| 3 sample job records | [samples/](samples/): real ones TBD; three labeled synthetic format examples in [samples/synthetic/](samples/synthetic/) |
| Stretch goals | size without depth ([size.py](backend/app/size.py)) + cost/latency (fields in every job record's `processing`) |

## AI tools used

- **Claude Code** (Claude Opus) wrote most of the code in this repo, the plan and the docs, under my direction. I reviewed each component and ran the tests.
- Meta's DAT Android repository (skills, `CameraAccess` and `BirdSpotter` samples) was read by Claude Code to get exact API names. The Meta Claude Code plugin is `claude plugin marketplace add meta/meta-wearables-dat-android`.
- Vision model for extraction: Google Gemini (free tier) through its OpenAI-compatible endpoint. The provider is pluggable; xAI Grok works the same way (see `backend/.env.example`). Which model, why, and its cost per job at paid list prices will go in the eval report once measured.

## Known limitations

See [docs/DECISIONS.md](docs/DECISIONS.md#known-limitations). Headlines:
- The app hasn't been run on a device yet.
- The **app must stay on screen** during a walk-through, because DAT pauses the raw video stream in the background.
- The mock can't simulate a degrading Bluetooth link, thermal limits or real glasses audio.
- A damage shot that's cut off by the frame edge is only caught by the model after upload. The phone catches dark, blurry and blank frames.
- Line-item quantities are drafts for a human estimator.

## With two more weeks

1. Week-one field test with real glasses and 5 techs: log every retake prompt and whether the tech complied, overrode it, or ignored it. Tune for override rate, not only for accuracy.
2. On-device detector for damage framing (is the damage cut off by the frame edge?), so damage gets a retake check in the room like nameplates do.
3. Replace drying-day defaults with moisture readings (that's the 4th command the live session hints at), and add the drying log as a line-item driver.
4. Server-side re-transcription of notes from saved audio when online, to correct ASR errors from noisy rooms.
5. Per-brand serial decoders verified against manufacturer data, plus a model-model disagreement check (two cheap models) for serials, the field that matters most for warranty claims.
