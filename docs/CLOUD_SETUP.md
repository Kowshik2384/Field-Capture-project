# Running FieldCapture with no local toolchain

Everything here runs in a web browser plus an Android phone. Nothing is installed on the computer.

| What | Where it runs |
|---|---|
| APK build + all tests | GitHub Actions (`.github/workflows/build.yml`), on every push |
| Back office, eval, git commits | a GitHub Codespace (Linux machine in a browser tab) |
| The app, data capture, demo video | the Android 12+ phone |
| App logs and crashes | the app itself: **Diagnostics > Send logs** (no USB cable or adb) |

You need: a GitHub account, an Android 12+ phone with internet, a Gemini API key from
https://aistudio.google.com/apikey. GitHub's free monthly allowance for Codespaces and Actions
covers this project; see https://github.com/settings/billing.

## 1. Put the code on GitHub

1. github.com > **New repository** > name `fieldcapture`, **Private**, tick **Add a README file**
   (a Codespace needs at least one commit) > Create.
2. On the repo page: **Code > Codespaces > Create codespace on main**. VS Code opens in the browser.
3. Drag the project zip into the Explorer panel on the left, then in the **Terminal**:

   ```bash
   unzip -o FieldCapture_upload.zip && rm FieldCapture_upload.zip
   bash tools/cloud_setup.sh          # Python env + backend tests: expect "57 passed"
   ```

4. Make the Codespace live longer: https://github.com/settings/codespaces > **Default idle timeout**
   > 240 minutes. If it stops anyway, the phone keeps every capture queued and uploads later.

## 2. Configure Gemini and check it

Open `backend/.env` in the editor and fill in:

- `FC_API_KEY`: your Gemini key.
- `FC_MODEL`: the exact id of a current Flash model from AI Studio.
- `FC_PRICE_*`: the **paid** list prices, so cost-per-job numbers mean something.
- `FC_API_TOKEN`: any long random string, e.g. the output of
  `python3 -c "import secrets; print(secrets.token_urlsafe(16))"`. The URL will be public, so this
  token keeps strangers out.

```bash
.venv/bin/python tools/smoke_provider.py           # expect "OK: the provider settings work."
```

## 3. First commits, then the APK

Codespaces already knows your GitHub name and email. Commit by area (real timestamps, no backdating):

```bash
git add .gitattributes .gitignore .github shared tools && git commit -m "Shared config, golden images, tools, CI"
git add backend && git commit -m "Back office: FastAPI, extractors, confidence, line items, tests"
git add eval && git commit -m "Eval harness: threshold tuning, accuracy, calibration, cost/latency"
git add android && git commit -m "Android app on DAT 1.1.0 + Mock Device Kit"
git add -A && git commit -m "Docs: README, decisions, memo draft, eval method"
git status        # must be clean; backend/.env must NOT appear in any commit
git push
```

The push starts the **build** workflow: repo > **Actions**. It takes about 5 to 10 minutes.

- **Green:** repo > **Releases** > **latest-apk** > `FieldCapture.apk`.
- **Red:** this is the app's first compile ever, so expect it at least once. Every run writes its
  result and errors to `build-result.txt` on the `ci-logs` branch
  (`git fetch origin ci-logs && git show origin/ci-logs:build-result.txt`), or use
  `gh run view --log-failed | tail -80`. Give it to Claude Code, then commit the fix
  (`git commit -am "Fix ..."`) and push again. To run Claude Code inside the Codespace:
  `npm install -g @anthropic-ai/claude-code && claude`.

## 4. Install on the phone

On the phone's browser, sign in to github.com > the repo > **Releases** > **latest-apk** >
`FieldCapture.apk`. Allow "Install unknown apps" for the browser. If Play Protect warns about an
unknown developer, choose "Install anyway" (it's your own debug build). Later builds install over
the old one: CI always signs with the same debug key, so queued captures are kept.

## 5. Connect the phone to the back office

```bash
bash tools/cloud_backend.sh
```

It prints the URL, e.g. `https://<codespace>-8000.app.github.dev`, and makes port 8000 Public.
If that fails it tells you to do it by hand: **PORTS** tab > right-click 8000 > Port Visibility >
Public. In the app: **Setup** > Back-office URL = that URL, API token = your `FC_API_TOKEN`.

- Job list in the phone's browser: `<url>/v1/jobs?token=<token>`
- One job record: `<url>/v1/jobs/<job id>/record?token=<token>`

## 6. When something goes wrong on the phone

- **App crashed:** the next launch shows the crash first. Tap **Send logs to back office**.
- **Anything else:** scroll to the **Diagnostics** card and tap **Send logs to back office**.
- The logs land in `backend/data/diagnostics/` in the Codespace. Open the newest file and give it
  to Claude Code.
- If the back office can't be reached, **Share logs** sends the same text by email or chat.

## 7. Data, eval, deliverables

Captures upload to the Codespace, so no phone tools are needed:

```bash
.venv/bin/python eval/import_captures.py --jobs backend/data/jobs
# fill in the TODOs in eval/labels.jsonl; click a file in eval/dataset/ to see the photo
.venv/bin/python eval/tune_thresholds.py
.venv/bin/python eval/run_eval.py
.venv/bin/python eval/cost_latency.py --records samples
cp backend/data/jobs/<job id>/record.json samples/job_record_1.json   # x3, from real walk-throughs
git add -A && git commit -m "Eval on N labeled frames, tuned thresholds, sample records" && git push
```

Shot list and labeling rules: [DATA_CAPTURE.md](DATA_CAPTURE.md) and [eval/README.md](../eval/README.md).

**Demo video:** use the phone's own screen recorder (Quick Settings > Screen record, with
microphone audio), following the demo script in the README. To show the record at the end, open
the job record URL in the phone's browser. Airplane mode really cuts the phone off from the
Codespace, so the offline queue shows naturally.

**When you're done for the day:** github.com/codespaces > `...` > Stop codespace (saves free hours;
your files stay).
