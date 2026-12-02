# Clinic Dictation

**A local, consent-gated scribe for German doctor–patient admission interviews.**

Clinic Dictation records a consultation only after everyone in the room has
agreed. It transcribes the recording on the doctor's own computer (macOS, Windows
or Linux) or on the hospital's own server, and tells the speakers apart. Local agents then draft the medical history, and every fact in
it is tied to the exact words it came from. The doctor checks the draft, corrects
it and approves it. Only then can it be exported, as a validated FHIR R4 document
for other systems and as a readable PDF/A document for people.

No audio, transcript or record ever leaves the machine, or, with a department
server, the hospital network. The app only structures
what was said. It never suggests a diagnosis, a code or a treatment.

Course project for **Frontier Systems 2026/27** (L3S Research Center, Leibniz
Universität Hannover), in the *AI for Good* track.

> [!IMPORTANT]
> This is a research prototype, not a certified medical device. Use only
> role-play or synthetic conversations with people who agreed to be recorded.
> Never use real patient data.

---

## Contents

- [Why](#why)
- [What it does](#what-it-does)
- [What it deliberately does not do](#what-it-deliberately-does-not-do)
- [How a consultation flows](#how-a-consultation-flows)
- [Architecture](#architecture)
- [What we tried and built around the models](#what-we-tried-and-built-around-the-models)
- [Platforms and deployment](#platforms-and-deployment)
- [Privacy and security](#privacy-and-security)
- [Legal and regulatory notes](#legal-and-regulatory-notes)
- [Requirements](#requirements)
- [Setup](#setup)
- [Running the app](#running-the-app)
- [Testing and quality checks](#testing-and-quality-checks)
- [Evaluation](#evaluation)
- [Results so far](#results-so-far)
- [Sidecar API](#sidecar-api)
- [Where data lives](#where-data-lives)
- [Repository layout](#repository-layout)
- [Configuration](#configuration)
- [Troubleshooting](#troubleshooting)
- [Known limitations](#known-limitations)
- [Roadmap](#roadmap)
- [License and credits](#license-and-credits)

---

## Why

Writing up an admission interview takes doctors a large share of their working
day, and much of it is retyping what the patient has just said. Cloud dictation
services can help, but they send sensitive health conversations to third-party
servers. Under § 203 StGB and Art. 9 GDPR that is a serious hurdle for a German
practice or hospital.

Clinic Dictation explores the opposite design: everything runs locally on an
ordinary laptop. The assistant does as little as possible on its own and leaves
every decision to the doctor:

- **Consent first.** Nothing is recorded until every person present has agreed
  (§ 201 StGB).
- **Evidence for every fact.** A fact without a supporting quote from the
  transcript is not kept.
- **The doctor decides.** The draft is a proposal. It becomes the record only
  when the doctor approves it, and every change the doctor makes is logged
  (§ 630f BGB).

## What it does

| Step | What happens |
|---|---|
| **Consent** | Everyone in the room, the doctor included, is added by role (no names) and answers *agrees*, *declines* or *cannot consent*. Recording is unlocked only when all have agreed. The consent log is append-only. |
| **Recording** | 16 kHz audio from the microphone is saved to disk in small chunks as you speak. Pausing stops recording completely. Consent is checked again on every chunk, and a recording that was cut off by a crash can still be transcribed. |
| **Live help** | While recording, a quick transcript is made every ~20 seconds. A checklist shows which admission topics (complaint, onset, medication, allergies, history, operations, smoking and alcohol, living situation) have not come up yet. |
| **Transcription** | Whisper large-v3 transcribes German, English or mixed-language speech: on the Apple GPU (MLX), an NVIDIA GPU or the CPU. Speakers are told apart (Sortformer on a Mac, sherpa-onnx elsewhere, never more voices than people who consented), and the doctor matches each voice to a person present. |
| **Drafting** | Local agents (LangGraph + Ollama, `qwen3:8b`) extract facts with quoted evidence. A deterministic check confirms each quote is really in the transcript, and a verifier agent checks each fact again. Contradictions ("takes Apixaban" … "stopped Apixaban") are flagged for the doctor. |
| **Review** | Facts are grouped by section, each marked *yes*, *no (denied)* or *previously*. Clicking a line reference highlights the exact words in the transcript. Statements by the patient or a companion that no fact uses are marked, so a missed medication or allergy is easy to spot. The doctor edits, removes or restores facts, then approves. Approving deletes the audio. |
| **Export** | A **FHIR R4 document Bundle**, checked by the official HL7 validator, with a Provenance resource quoting the transcript for every fact. Also a **German PDF/A-2b document**, checked by veraPDF, with the consents, all facts with their quotes, open questions and the log of the doctor's changes. |
| **Language** | The interface switches between English and German from the sidebar. The consent statement is always shown in both languages, and the exported document is always German. |

## What it deliberately does not do

- It does **not** suggest diagnoses, ICD-10-GM / ATC / SNOMED codes, or
  treatments. That would turn a scribe into a decision-support tool, and so into a
  medical device.
- It does **not** store patient identity. People are recorded by role
  ("Patient", "Companion 2", "Tochter"), never by name.
- It does **not** send anything over the network. The sidecar listens only on
  `127.0.0.1`, and the speech models run with Hugging Face offline mode once
  downloaded.
- It does **not** sign or send letters. For a KBV eArztbrief the doctor signs the
  PDF/A with the eHBA in the practice software, which adds the patient's identity
  and sends it via KIM.

## How a consultation flows

```mermaid
flowchart LR
    A[Consent<br/>everyone agrees] --> B[Session<br/>record · live checklist]
    B --> C[Transcribe<br/>Whisper + Sortformer]
    C --> D[Match voices<br/>to people present]
    D --> E[Draft record<br/>extract → evidence check → verify]
    E --> F[Review<br/>edit · remove · restore]
    F --> G{Approve}
    G -->|audio deleted| H[Export<br/>FHIR R4 + PDF/A-2b]
    A -. someone declines .-> M[Document manually<br/>nothing is recorded]
```

The four screens in the sidebar (Consent, Session, Review, Export) follow this
order. Each one stays locked until the step before it is done.

## Architecture

```mermaid
flowchart TB
    subgraph Electron app
        R[Renderer<br/>React 19 · shadcn/ui · Tailwind 4]
        P[Preload<br/>window.api, contextBridge]
        M[Main process<br/>SidecarManager · IPC validation · save dialogs · PDF printing]
        R <--> P <--> M
    end
    subgraph "Python sidecar (FastAPI on 127.0.0.1, per-launch token)"
        CS[Consent service]
        RS[Recording + live pass]
        TR[Transcriber<br/>Whisper large-v3: MLX, CUDA or CPU]
        DZ[Diarizer<br/>Sortformer on Mac, sherpa-onnx elsewhere]
        AG[Agents<br/>LangGraph]
        FH[FHIR mapper + HL7 validator]
        DOC[Document render + PDF/A + veraPDF]
        DB[(SQLite, WAL<br/>numbered migrations)]
    end
    O[Ollama<br/>qwen3:8b on 127.0.0.1:11434]
    M <-- HTTP + bearer token --> CS & RS & AG & FH & DOC
    AG --> O
    CS & RS & AG --> DB
    RS --> TR & DZ
```

**Electron app** (`app/`): Electron 44, electron-vite, React 19, TypeScript,
Tailwind CSS 4 and shadcn/ui in a black-and-white theme.

- The renderer never talks to the network. Every call goes through a small,
  typed `window.api` bridge, and the main process validates each IPC call before
  forwarding it to the sidecar.
- Audio is captured by an AudioWorklet at 16 kHz.

**Sidecar** (`sidecar/`): Python 3.13, FastAPI, uvicorn. Electron starts it
on a random free port with a fresh bearer token at every launch and stops it on
quit. If the app is killed, the sidecar notices within two seconds and exits on
its own.

- **Speech:** MLX work runs on a single dedicated thread. In *Several / detect*
  mode, Whisper detects the language of each line, so English answers in a German
  conversation are not translated. Speaker labels come from merging
  Sortformer's turns with Whisper's word timestamps.
- **Agents** (`agents/graph.py`): *extract* (facts plus quotes) →
  *evidence check* (deterministic; moves a miscounted line reference to the nearby
  line that really holds the quote) → *contradiction check* → *verify* (one call
  per fact; the verifier sees a plain sentence and writes its reason before its
  verdict) → *retry once* with the reason → *medication sweep* (one more pass that
  looks only for medications and allergies still missing; its findings face the
  same checks) → *finalize*. A one-prompt baseline
  (`agents/baseline.py`) is kept for comparison.
- **FHIR** (`fhir/`): a deterministic mapper builds an R4 document Bundle. It
  contains Condition, MedicationStatement, AllergyIntolerance, Procedure and
  social-history Observation resources. *Present / absent / past* are expressed
  in status fields, and each fact has one Provenance resource. Export is blocked
  unless the HL7 validator reports zero errors.
- **Readable document** (`document/`): the sidecar renders German HTML.
  Electron prints it in a hidden, sandboxed window with JavaScript disabled.
  Ghostscript converts it to PDF/A-2b, and veraPDF must accept it before it is
  saved.

## What we tried and built around the models

Every model runs locally. The work went into choosing them by measurement and
building the pipeline, prompts and checks around them, so that a small model on
a laptop gives output a doctor can trust and check.

**Models, chosen by measurement**

| Job | Model | Why this one |
|---|---|---|
| Speech to text | Whisper large-v3 (`mlx-community/whisper-large-v3-mlx`) | Strong German accuracy and fast on Apple MLX: 29 s of speech in 3 s |
| Who spoke when | Sortformer 4-speaker (`mlx-community/diar_sortformer_4spk-v1-fp32`) | Runs on MLX next to Whisper, handles up to four people |
| Extraction and verification | `qwen3:8b` via Ollama | Fits in 16 GB and follows the JSON schema reliably |
| Tried and dropped | `medgemma:4b` via Ollama | As the verifier it kept only 43% of the correct facts |

**Speech pipeline**

- **Per-line language detection.** With a fixed language, Whisper translates
  everything into it, so an English answer in a German consultation came out in
  German. In *Several / detect* mode, each line is re-checked and re-transcribed
  in its own language when Whisper is confident (`transcriber.py`).
- **Live pass cut at pauses.** Windows of about 20 s end at the quietest 100 ms of
  their last two seconds, so words are rarely cut in half (`live.py`). The live
  pass reached the same word error rate as the final pass on the test cases.
- **Speaker labels per word.** Whisper's word timestamps are matched with
  Sortformer's speaker turns, and a single word that flips speaker mid-sentence
  is smoothed back (`speaker_merge.py`).
- **One MLX thread.** All MLX work runs on one dedicated thread, because two
  threads using MLX at once crash it.

**Agent pipeline**

- **Split into checkable steps:** extract → evidence check → contradiction check →
  verify → retry once → medication sweep → finalize (`agents/graph.py`), so every
  error shows up at one step and can be measured there.
- **Focus on the admission medication history.** Studies of admission histories
  find errors for roughly a quarter to half of patients, and missed allergies and
  medications are the largest error group in a 2026 audit of commercial scribes.
  So a dedicated sweep looks for what the first pass missed (brand names, drugs
  known only by description, over-the-counter, as-needed, stopped, mentioned by a
  companion), and Review marks every patient statement no fact uses.
- **Code where code is enough.** The evidence check and the contradiction check
  are plain code, not model calls. The evidence check moves a miscounted line
  reference to the nearby line that really holds the quote, and only rejects a
  fact when no line does.
- **Structured output with hard limits.** Every answer must match a JSON schema
  with length limits (60 characters per name, 160 per quote, at most four
  quotes per fact), and a token cap ends any answer that runs on. This stopped
  the model from looping until timeout.
- **Bounded retries.** A rejected fact goes back to the extractor once, with the
  verifier's reason; the retry may return at most as many facts as were
  rejected.

**Prompt rules, each added for an error the evaluation caught**

| Error seen | Rule added |
|---|---|
| "Torasemid nehme ich nicht mehr" recorded as *absent* | "nicht mehr", "früher" mean *past*, not *absent* |
| Denials in a list lost or merged | Every denied symptom is its own fact with assertion *absent* |
| A relative's heart attack recorded as the patient's | Illnesses of relatives are not the patient's |
| Facts dropped when the diarizer gave a line to the wrong person | Speaker labels can be wrong: judge by the words, not the label |
| Verdicts that did not match their own reasoning | The verifier writes its reason first, then the verdict |
| The verifier read *absent* as "not mentioned" | It checks a plain sentence: "The patient does NOT take: Apixaban" |
| One side of a contradiction silently rejected | Contradictions are found before verification and shown to the doctor |

The first two rules took present/absent errors to zero for both the agents and
the one-prompt baseline.

**Measured against a baseline**

- A one-prompt baseline (`agents/baseline.py`) runs on the same model and the
  same transcripts, so the agents have to earn their extra time.
- The evaluation package (`eval/`) scores every stage: word error rate,
  medical-term and negation recall, speaker accuracy, live vs. final pass, fact
  precision and recall, present/absent flips, contradictions flagged, verifier
  precision and recall, time to a drafted record, and FHIR validity. Results are
  in [Results so far](#results-so-far).

## Platforms and deployment

The same app runs in three setups. The speech backend is chosen from the hardware
at start; the sidebar shows where the engine runs and on what (Apple GPU, NVIDIA
GPU, or CPU only).

| Setup | Speech | Typical use |
|---|---|---|
| **Mac with Apple silicon** | Whisper large-v3 on MLX (Metal GPU), Sortformer speakers | Development; a practice with one Mac |
| **Windows or Linux with an NVIDIA GPU** | faster-whisper large-v3 in float16 on CUDA, sherpa-onnx speakers on the CPU | A workstation with a GPU of 12 GB or more |
| **Windows or Linux, CPU only** | faster-whisper large-v3 in int8; the live preview uses large-v3-turbo so it keeps up | Fallback where no GPU is available: slower, see below |
| **Department server** | Any of the above on one Linux server; workstations only run the app | Hospitals, especially with thin clients or Citrix desktops |

All backends share the per-line language handling, the agents, the FHIR and PDF/A
checks, and the database. Ollama runs on all three operating systems.

**Measured on the MacBook Air M5** (`clinic-eval run`, the two synthetic cases,
133 words):

| Backend | WER | Medical terms | Negations | Live WER | Speed | Speakers |
|---|---|---|---|---|---|---|
| MLX on the Apple GPU | 0.8% | 96.4% | 100% | 0.8% | 7.3× real time | 65.4% (Sortformer) |
| faster-whisper int8 on the CPU | 0.8% | 96.4% | 100% | 1.5% (turbo) | 1.2× real time | 68.4% (sherpa-onnx) |

Same accuracy on the final transcript; the CPU path is about six times slower, and
an ordinary office PC will be slower than the M5's CPU. The language model is the
bigger cost without a GPU: `qwen3:8b` generates 12.8 tokens/s on the M5 and is
several times slower on a typical CPU, so on CPU-only machines expect drafting to
take several minutes per consultation. The NVIDIA path has not been measured yet
(no CUDA machine so far); it runs the same weights in float16, so accuracy should
match MLX. Synthetic voices make the speaker numbers unrepresentative for both.

### Department server

One Linux machine with an NVIDIA GPU runs the engine and Ollama for many
workstations on the hospital network. Audio, transcripts and records are stored on
that server, never on the workstations.

```bash
cd sidecar
uv sync --extra cuda          # skip --extra cuda if CUDA 12 and cuDNN 9 are installed system-wide
uv run python -m clinic_sidecar.serve keygen --keys /etc/clinic-dictation/keys.json --name station-04
uv run python -m clinic_sidecar.serve run --keys /etc/clinic-dictation/keys.json \
    --cert /etc/clinic-dictation/server.crt --key /etc/clinic-dictation/server.key \
    --host 0.0.0.0 --port 8443 --data-dir /var/lib/clinic-dictation
```

- **One key per workstation.** `keygen` prints the key once; the keys file stores
  only its SHA-256 hash.
- **TLS only on the network.** Without `--cert` the server refuses anything but
  this machine. Use a certificate from the hospital's own CA: the app checks it
  against the operating system's trusted certificates.
- **Access log.** Every request is written to `access.log` in the data folder:
  workstation, route, status, never content.
- **Development routes off.** The synthetic demo data is never available on a server.

On each workstation, choose *Department server* in the engine settings (the server
icon next to *Engine* in the sidebar), with the address and the key. IT can preset
this for all workstations with `CLINIC_ENGINE_URL` and `CLINIC_ENGINE_KEY_FILE`; the
app then shows the settings as managed and read-only.

**Before a hospital rollout:**
- **Citrix and other virtual desktops.** Microphone audio passes through the
  remote-desktop protocol and can arrive compressed. Set high-quality audio and
  measure accuracy on the real setup first.
- **Code signing.** Windows and hospital IT will warn about or block an unsigned app.
- **§ 393 SGB V.** Whether a hospital-run server counts as non-cloud should be confirmed.

## Privacy and security

- **Local only.** All processing happens on the machine. The only outbound
  network traffic is the one-time model and FHIR-package download during setup.
- **Loopback with a token.** The sidecar binds to `127.0.0.1` on a random port
  and rejects any request without the per-launch bearer token. If the app crashes,
  the sidecar notices its input pipe close and exits, on every platform.
- **Department server.** TLS only, one key per workstation (stored hashed), and an
  access log; see [Department server](#department-server).
- **No identities.** Participants are stored by role and an optional short
  description, never by name.
- **Data minimisation.** Approving a record deletes its audio file. The
  transcript and the approved record are kept, because the record must be
  traceable.
- **Tamper-evident consent.** `consent_events` is append-only, enforced by
  SQLite triggers. A change of mind is a new entry, never an edit.
- **Locked-down renderer.** Context isolation, a frozen `window.api`, microphone
  permission requested only for this app, and the document preview in a
  sandboxed iframe with no scripts.

## Legal and regulatory notes

These are the rules that shaped the design. This is not legal advice, and the
prototype is not certified for clinical use.

| Rule | How the app responds |
|---|---|
| **§ 201 StGB** (recording the spoken word) | Recording is impossible until every person present has agreed. Consent is checked on every audio chunk, and one refusal switches the consultation to manual documentation. |
| **Art. 9 GDPR / § 203 StGB** (health data, confidentiality) | No cloud services. Data stays on the doctor's device or the hospital's own server, with no names stored. |
| **§ 630f BGB** (patient records) | Every change the doctor makes keeps the original value and the time. Both are visible in the PDF's change log. |
| **EU AI Act** | The app keeps a human in the loop and labels the document as AI-assisted. Art. 50(4) disclosure mainly concerns text published to the public. |
| **MDR** (medical devices) | The app structures what was said and proposes no diagnoses or codes, which keeps it a documentation aid. A real deployment would still need a formal intended-purpose assessment. |
| **KBV eArztbrief** (§ 383 SGB V) | The PDF/A-2b output matches the required document format. The qualified electronic signature (eHBA), the CDA XML, KIM transport and certification belong to the practice software. |

## Requirements

| | Version | Notes |
|---|---|---|
| macOS on Apple silicon, Windows 10/11 (x64) or Linux (x64) | developed on a MacBook Air M5, 16 GB | an NVIDIA GPU (12 GB+) with driver for CUDA 12 is strongly recommended on Windows/Linux |
| Node.js | 22.12 or newer (pinned in `.nvmrc`) | for Electron 44 |
| [uv](https://docs.astral.sh/uv/) | recent | installs Python 3.13 and the sidecar's packages |
| [Ollama](https://ollama.com) | recent | runs the local language model |
| OpenJDK | 17 or newer (21 recommended) | for the HL7 FHIR validator |
| Ghostscript | 10.x | PDF/A conversion |
| veraPDF | 1.30 | PDF/A validation |

Disk space: about 3.5 GB (Mac) or 4.8 GB (Windows/Linux) for the speech models,
5.2 GB for `qwen3:8b`, and about 300 MB for the FHIR R4 definitions.

`scripts/setup.sh` (macOS, Linux) and `scripts/setup.ps1` (Windows) check all of
this, list what is missing with the command that installs it, and install the
Python and Node packages. Add `--cuda` / `-Cuda` for an NVIDIA GPU without a
system-wide CUDA, and `--tools` / `-Tools` to download the FHIR validator.

## Setup

### 1. Clone and install

```bash
git clone https://github.com/sumionochi/Clinic-Dictation.git
cd Clinic-Dictation
```

```bash
cd sidecar && uv sync && cd ..
```

```bash
cd app && nvm use && npm install && cd ..
```

### 2. Local language model

```bash
brew install ollama
```

```bash
ollama serve
```

In a second terminal:

```bash
ollama pull qwen3:8b
```

`medgemma:4b` (3.3 GB) also works for comparisons, but it is too weak as a
verifier, so `qwen3:8b` is the default.

### 3. Export tools

```bash
brew install openjdk@21 ghostscript
```

`openjdk@21` is keg-only, so the system Java stays untouched. Then place the two
validators in `~/Library/Application Support/clinic-dictation/tools/`:

- **HL7 FHIR validator:** `validator_cli.jar` from the
  [HL7 FHIR core releases](https://github.com/hapifhir/org.hl7.fhir.core/releases)
  (developed with 7.0.3). Its first run downloads the FHIR R4 definitions into
  `~/.fhir/packages`; after that it works offline.
- **veraPDF:** installed into the `verapdf/` subfolder using the installer from
  [verapdf.org](https://verapdf.org/software/), so that `tools/verapdf/verapdf`
  exists (developed with 1.30.3).

### 4. Speech models

Nothing to do by hand. The first transcription downloads the models into the
app's `models/` folder (see [Where data lives](#where-data-lives)):

- **Mac:** Whisper large-v3 for MLX (about 3 GB) and Sortformer (about 0.5 GB).
- **Windows/Linux:** faster-whisper large-v3 (3.1 GB), large-v3-turbo for the CPU
  live preview (1.6 GB), and the sherpa-onnx speaker models (37 MB).

Once they are present, the sidecar switches Hugging Face to offline mode and
makes no network requests. For machines without internet, copy a filled
`models/` folder from another machine.

## Running the app

```bash
ollama serve
```

```bash
cd app && npm run dev
```

The app starts the sidecar itself. The sidebar shows whether the engine is
running and whether microphone access is allowed; macOS asks for permission the
first time.

A typical run:

1. **Consent:** *New consultation* adds the doctor and the patient. Add anyone
   else present, read the statement aloud and record each answer.
2. **Session:** choose the spoken language (*Several / detect* for mixed
   conversations), then *Start recording*. Pause whenever needed, then *Stop and
   transcribe*.
3. **Session, after transcription:** match each detected voice to a person.
4. **Review:** *Draft record*, which takes about 1 to 5 minutes. Check each fact
   against the highlighted transcript, edit or remove as needed, then *Approve
   record* (this deletes the audio).
5. **Export:** save the PDF/A document, the FHIR JSON, or both.

To build a macOS app bundle:

```bash
cd app && npm run build:mac
```

## Testing and quality checks

```bash
cd sidecar && uv run pytest
```

```bash
cd eval && uv run pytest
```

```bash
cd app && npm run typecheck && npm run lint
```

The sidecar suite (92 tests) covers the consent gate, recording and crash
recovery, speaker merging, the live checklist, the agents (with a fake model),
the record workflow, FHIR mapping and validation, and PDF/A conversion. The eval
suite (32 tests) covers the metrics and the extraction scoring.

## Evaluation

`eval/` is a separate Python package (`clinic-eval`) that measures every stage of
the pipeline. Full details are in [`eval/README.md`](eval/README.md).

| Command | Measures |
|---|---|
| `uv run clinic-eval synth` | Renders synthetic smoke-test cases with macOS voices |
| `uv run clinic-eval add <name> --latest --script <tsv>` | Imports the latest recording from the app as a test case |
| `uv run clinic-eval run` | WER/CER, medical-term recall, negation recall, speaker accuracy, live-pass WER, speed |
| `uv run clinic-eval extract` | Agents vs. one-prompt baseline: precision, recall, assertion flips, contradictions, model calls; plus medications and allergies alone, with dose accuracy |
| `uv run clinic-eval fhir <results.json>` | Maps facts to FHIR bundles and validates every one |
| `uv run clinic-eval e2e` | Everything end to end, with a Markdown report |

Three admission cases test the medication history (`eval/extraction/med-*`): a
patient on eleven drugs whose wife remembers the eye drops and inhaler, a patient
whose medication plan lists a drug she stopped, and an English-speaking patient
whose son mentions his own sleeping pill. Their gold facts list the words a correct
dose and timing must contain.

A ready-made role-play script with gold facts is in
`eval/scripts/roleplay-01-atemnot.tsv`. It is an 8–10 minute shortness-of-breath
admission with a doctor, a patient and his wife.

## Results so far

All runs were local on a MacBook Air M5 (16 GB). Raw results are in
[`eval/results/`](eval/results).

**Extraction on perfect transcripts.** Four cases, 52 gold facts, `qwen3:8b` for
both systems:

| | Precision | Recall | Assertion flips | Contradictions flagged | Time |
|---|---|---|---|---|---|
| One prompt (baseline) | 86.3% | 84.6% | 0 | 0 / 2 | 127 s |
| Agents | **91.1%** | 78.8% | 0 | **1 / 2** | 537 s |

**Speech on synthetic cases** (computer voices, a pipeline check only): WER
0.0–1.4%, medical-term recall 92–100%, negation recall 100%, and about 115 s from
stopping the recording to a drafted record for 33 s of audio.

What this shows so far:

- The agents trade some recall for precision and for contradiction flagging,
  at about 4× the time.
- Both systems reached zero assertion flips (a denied symptom recorded as
  present) only after two general prompt rules: "nicht mehr" means *past*, and
  every denial is its own fact.
- Speaker errors hurt the agents more than the baseline.
- Synthetic voices make speaker separation look worse than it is, so the numbers
  that matter will come from role-plays recorded with real voices.
- Ollama runs are not bit-for-bit reproducible, so differences of a few points
  on a handful of cases are noise.

## Sidecar API

All routes need `Authorization: Bearer <token>` and are reachable only on
loopback. Session routes are under `/sessions`.

| Method | Route | Purpose |
|---|---|---|
| GET | `/health` | Liveness and version |
| POST | `/sessions` | New consultation |
| GET | `/sessions/{id}` | Participants, decisions, `recording_allowed`, blockers |
| POST | `/sessions/{id}/participants` | Add a person by role (+ optional description) |
| DELETE | `/sessions/{id}/participants/{pid}` | Remove someone who has not answered |
| POST | `/sessions/{id}/participants/{pid}/consent` | Record `granted` / `declined` / `unable` |
| POST | `/sessions/{id}/manual` | Switch to manual documentation |
| GET | `/sessions/{id}/consent-log` | The append-only consent log |
| GET | `/sessions/{id}/recording` | The latest recording and its transcript |
| GET | `/sessions/{id}/recording/live` | Live transcript and checklist |
| POST | `/sessions/{id}/recordings` | Start a recording |
| POST | `/sessions/{id}/recordings/{rid}/audio` | Append a PCM chunk (consent re-checked) |
| POST | `/sessions/{id}/recordings/{rid}/stop` | Stop and start transcription |
| POST | `/sessions/{id}/recordings/{rid}/transcribe` | Transcribe saved audio again |
| POST | `/sessions/{id}/recordings/{rid}/speakers/{speaker}` | Match a voice to a person |
| GET / POST | `/sessions/{id}/record` | Get or start the drafted record |
| POST | `/sessions/{id}/record/facts/{fid}` | Edit, remove or restore a fact |
| POST | `/sessions/{id}/record/approve` | Approve (validates FHIR, deletes audio) |
| GET | `/sessions/{id}/record/document` | The readable document as HTML |
| POST | `/sessions/{id}/record/document/pdf` | Convert a printed PDF to validated PDF/A-2b |
| GET | `/sessions/{id}/record/fhir` | The validated FHIR R4 Bundle |

## Where data lives

Everything is in the app's folder: `~/Library/Application Support/clinic-dictation/`
on macOS, `%APPDATA%\clinic-dictation\` on Windows, `~/.config/clinic-dictation/`
on Linux. With a department server, `data/` lives in the server's `--data-dir`.

| Path | Contents |
|---|---|
| `data/clinic.sqlite` | Sessions, participants, consent log, transcripts, speakers, records (SQLite with WAL, schema versions via `PRAGMA user_version`) |
| `data/audio/<id>.pcm` | Raw audio while a record is not yet approved |
| `models/` | Whisper and Sortformer weights (Hugging Face cache) |
| `tools/` | `validator_cli.jar` and `verapdf/` |
| `engine.json` | Local engine or department server; the workstation key is encrypted with the system keychain |

To start completely fresh, quit the app and delete the `data/` folder.

## Repository layout

```
app/                          Electron desktop app
  src/main/                   main process: sidecar lifecycle, IPC, microphone, export dialogs, PDF printing
  src/preload/                the typed window.api bridge
  src/renderer/src/
    screens/                  Consent, Session, Review, Export
    components/               SystemStatus, LanguageSelect, shadcn/ui primitives
    i18n/                     English and German text, typed so neither can miss a key
    lib/                      sidecar clients, recording controller, microphone capture
  src/shared/                 types shared by main, preload and renderer
sidecar/                      Python FastAPI service
  src/clinic_sidecar/
    consent.py                consent gate and append-only log
    recording.py, live.py     recording, crash recovery, live pass
    engines.py                picks the speech backend: MLX, CUDA or CPU
    transcriber.py            per-line language handling; Whisper on a single MLX thread
    diarizer.py               Sortformer speaker separation (Mac)
    speech_portable.py        faster-whisper and sherpa-onnx (Windows, Linux)
    platform_tools.py         finds Java, Ghostscript, veraPDF on each platform
    serve.py                  department server: TLS, workstation keys, access log
    speaker_merge.py          words → speakers
    checklist.py              admission topics for the live checklist
    agents/                   LangGraph pipeline, prompts, evidence check, baseline
    record.py                 review workflow, change history, approval
    fhir/                     R4 mapper and HL7 validator wrapper
    document/                 German HTML render, PDF/A conversion, veraPDF
    db.py                     SQLite and migrations
  tests/
eval/                         evaluation package (clinic-eval), cases, gold facts, results
scripts/                      setup.sh (macOS, Linux) and setup.ps1 (Windows)
.github/workflows/ci.yml      tests and builds on macOS, Windows and Linux
```

## Configuration

| Variable | Default | Effect |
|---|---|---|
| `CLINIC_LLM_MODEL` | `qwen3:8b` | Ollama model used by the agents |
| `OLLAMA_URL` | `http://127.0.0.1:11434` | Where Ollama listens |
| `CLINIC_EXPORT_DIR` | unset | Development only: save exports to this folder without a dialog (for automated checks) |
| `CLINIC_SPEECH_BACKEND` | `auto` | `mlx` or `faster-whisper` |
| `CLINIC_DEVICE` | `auto` | `cuda` or `cpu` for faster-whisper |
| `CLINIC_FINAL_MODEL`, `CLINIC_LIVE_MODEL` | by backend | Whisper model for the final transcript and the live preview |
| `CLINIC_COMPUTE_TYPE` | `float16` (GPU), `int8` (CPU) | CTranslate2 precision |
| `CLINIC_CPU_THREADS` | all cores | CPU threads for speech |
| `CLINIC_ENGINE_URL`, `CLINIC_ENGINE_KEY_FILE` | unset | Preset a department server for this workstation (read-only in the app) |
| `CLINIC_JAVA`, `CLINIC_GS`, `CLINIC_GS_ICC`, `CLINIC_VERAPDF`, `FHIR_VALIDATOR_JAR`, `CLINIC_TOOLS_DIR` | found automatically | Point at existing installs of the export tools |

For faster drafting on 16 GB machines, Ollama works well with
`OLLAMA_FLASH_ATTENTION=1 OLLAMA_KV_CACHE_TYPE=q8_0 ollama serve`.

## Troubleshooting

| Symptom | Fix |
|---|---|
| *Drafting failed* mentioning Ollama | Start `ollama serve` and make sure `qwen3:8b` is pulled. |
| Engine shows *Error* | Check that `uv sync` ran in `sidecar/`, then press *Retry* in the sidebar. |
| Microphone *Blocked* | macOS: System Settings → Privacy & Security → Microphone. Windows: Settings → Privacy & security → Microphone, including *Let desktop apps access your microphone*. |
| Speech is very slow on Windows/Linux | The sidebar says *CPU only*: install the NVIDIA driver, then run setup with `--cuda`, or use a department server. |
| *Could not reach the department server* | Check the address, the workstation key, and that the server certificate comes from a CA this computer trusts. |
| An English answer comes out in German | Choose *Several / detect* as the spoken language. A fixed language makes Whisper translate into it. |
| Approve fails with a validator message | Check that Java 17+ and `tools/validator_cli.jar` exist; the first run needs internet once for the FHIR definitions. |
| PDF export fails | Check that Ghostscript is installed and that `tools/verapdf/verapdf` (`verapdf.bat` on Windows) exists. |

## Known limitations

- **No real voices yet.** Speaker separation and end-to-end numbers so far come
  from synthetic voices; role-plays with real people are the next step.
- **Recall gap.** The agents miss more facts than the one-prompt baseline on long
  conversations.
- **Family history.** Both systems sometimes record a relative's illness as the
  patient's own.
- **Small, slow and nondeterministic.** An 8B local model needs minutes per
  consultation, and its results vary slightly between runs.
- **Windows, Linux and NVIDIA GPUs not yet tried on real hardware.** The CPU
  backend was measured on a Mac, CI runs the tests on all three systems, and
  server mode was tested on one machine. A Windows workstation with a microphone
  and a Linux GPU server are the next tests.
- **No installer yet.** It runs from source; a packaged app with its own Python
  and a signed Windows installer are still to do.
- **No German profiles yet.** FHIR is validated against R4 core, not against
  German base profiles or ISiK, and the record is not linked to a patient.

## Roadmap

- Record and evaluate role-plays with real voices (`eval/scripts/`).
- Close the agents' recall gap without losing precision.
- Validate against the German FHIR base profiles and ISiK.
- A clinician rating of a sample of drafted records.

## License and credits

GPL-3.0-or-later, see [LICENSE](LICENSE). Author: Aaditya Srivastava.

Parts of this project are adapted from
[TranscriptionSuite](https://github.com/homelab-00/TranscriptionSuite)
(GPL-3.0-or-later). Every adapted file names its source in a header comment:
`app/src/main/sidecarManager.ts`, `app/src/renderer/public/pcm-recorder-worklet.js`,
`sidecar/src/clinic_sidecar/transcriber.py`, `diarizer.py` and `speaker_merge.py`.

Built on [Whisper](https://github.com/openai/whisper) via
[mlx-whisper](https://github.com/ml-explore/mlx-examples),
[Sortformer](https://huggingface.co/nvidia/diar_sortformer_4spk-v1) via
[mlx-audio](https://github.com/Blaizzy/mlx-audio),
[LangGraph](https://github.com/langchain-ai/langgraph), [Ollama](https://ollama.com),
[Qwen3](https://github.com/QwenLM/Qwen3), the
[HL7 FHIR validator](https://github.com/hapifhir/org.hl7.fhir.core),
[Ghostscript](https://ghostscript.com), [veraPDF](https://verapdf.org),
[Electron](https://www.electronjs.org) and [shadcn/ui](https://ui.shadcn.com).
