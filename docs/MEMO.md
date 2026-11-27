# Research memo: Meta glasses for field estimation (draft)

> Draft. Sections marked **[measure]** get their numbers from `eval/` once the test set exists. Until then the recommendation is a hypothesis, not a finding.

## What today's glasses can and can't do for this job

**Can:** hands-free first-person photos with zero friction (voice → frame in under 1 s on the phone); continuous 720p stream at 15 fps over Bluetooth, enough to pick a sharp frame after the head stops moving; on-glasses speech recognition (DAT Speech, experimental) that sends text instead of audio over the link; open-ear audio for one-line prompts.

**Can't (or not well):**
- **Read small print reliably at stream resolution.** Stream tops out at 720×1280 and the SDK *lowers resolution first* when bandwidth drops. A water-heater serial at arm's length is ~10–15 px tall. **[measure]** nameplate serial accuracy, normal vs low light, stream frame vs in-stream photo.
- **Light the scene.** No illuminator. Attics, crawlspaces and under-sink cabinets are exactly where the evidence is. **[measure]** accuracy drop in low light; share of retake prompts that were "too dark".
- **Measure.** No depth sensor. Scale has to come from a reference object in the same plane. **[measure]** size error vs tape measure, with and without a reference object.
- **Show the tech what was captured.** Ray-Ban Meta has no display, so all feedback is audio. That makes the *quality* of each spoken prompt (one instruction, specific fix) a product requirement, not polish.

## What we found that the docs leave out

1. **`VideoFrame.buffer` YUV layout isn't documented** ("holds YUV pixel data"). Only the Y plane is safe to rely on without probing. We auto-detect planar vs semi-planar and ship a U/V swap toggle.
2. **There's no disconnect event.** A drop only shows up as session `STOPPED`, which is terminal, so recovery means a brand-new session. You infer *why* from `devicesMetadata[id].linkState`. **Session pause/resume only exists from 1.1.0**, though the brief targets 1.0.
3. **Speech transcripts arrive on a `StateFlow`,** so an identical final said twice in a row ("capture nameplate", "capture nameplate") can be delivered once. Meta's own BirdSpotter sample calls this out in a comment. Recognition can also stop silently after about a minute (known issue), so the app must watch speech state and restart it.
4. **Mock Device Kit only takes H.265 video,** with no transcoding. H.264 fails at stream start. Its speech can relay the phone's recognizer (`LIVE_DEVICE_ASR`) or injected text. It has no real audio frames and no link degradation. "Power off" is the only way to simulate a drop, and it's a clean cut, unlike a real fade.
5. **Field of view:** developers report the stream FOV is ~53° versus ~88° for the native camera (GitHub #140). That affects how much wall fits in a damage shot and any FOV-based size estimate. Other open issues worth testing in week one: 5–15 s stream lag (#162), FPS drop while the SCO mic is active (#159), and new-firmware session refusals (#227, #233).
6. **A raw stream stops when the app is hidden.** DAT pauses the decoded (raw YUV) stream the moment the app leaves the foreground, and keeps a compressed HEVC stream flowing. Meta's BirdSpotter sample says so in a comment; the guides don't. For a tech with the phone in a pocket, that means you either keep the screen on or decode HEVC yourself.
7. **Audio contention:** HFP (mic) and A2DP (speaker) can't run together, so using the glasses mic for voice while also playing prompts degrades one of them. On-glasses Speech avoids sending mic audio over the link.

## First hardware change I'd make

**Hypothesis: a forward work light co-aligned with the camera** (with auto-on below a luma threshold, triggered by the same check the app already runs). It goes straight at the two biggest failure sources we expect, "too dark" retakes and low-light misreads, and it's cheaper and lower-power than depth. Runner-up: a short-range ToF sensor for size, which the reference-object method only partly replaces.

**Evidence needed before committing [measure]:** (a) the low-light vs normal-light accuracy gap for serial/model; (b) the share of rejected frames by reason; (c) size MAPE with vs without a reference object. If (c) is much worse than (a), ToF wins and the recommendation flips.

## Week one with five techs

Measure per tech: retake prompts heard, how many were obeyed, overridden ("keep it") or ignored; commands misheard; disconnects per hour; time from walk-out to complete record. **What breaks first on real glasses:** I'd bet on Bluetooth bandwidth in a real house (resolution drops, serial accuracy falls) and battery/thermal pauses during long continuous streaming. Neither can be simulated on the mock.

**Questions for Meta:** the YUV layout contract; whether in-stream `capturePhoto()` resolution is above stream resolution; any path to Wi-Fi Direct / higher-bandwidth capture (#174); Speech dedupe semantics; and whether thermal/battery state can be read before a pause hits.
