<p align="center">
  <img src="macos/Resources/Transcribo.png" alt="Transcribo app icon" width="112">
</p>

<h1 align="center">Transcribo</h1>

**Record a lecture, read the transcript live, and jump back to the part you want to hear again.**

Transcribo is a Mac app that turns microphone recordings, MP3 audio, and MP4 videos into text. Follow the transcript as you record or import a lecture you already have. Transcription runs on your Mac and works offline once your models are downloaded.

[**Download the latest DMG for Mac**](https://github.com/Lori-in-the-clouds/whisper-lecture-transcriber/releases/latest/download/Transcribo-macOS-arm64.dmg) · [All releases](https://github.com/Lori-in-the-clouds/whisper-lecture-transcriber/releases)

Requires a Mac with **Apple silicon (M1 or newer)** and **macOS 14 or later**.

![Transcribo showing a transcript in progress, an audio player, and the transcription queue](readme_images/transcribo.png)

## Getting started

1. **Install Transcribo.** Open the DMG, drag Transcribo into **Applications**, and launch it.
2. **Set up the app.** Choose where to save your lectures, grant microphone access if you plan to record, and download the models you want to use. You can add more under **Settings → Manage models**. Model menus show the downloads that are ready to use.
3. **Record or import.** In class, choose the spoken language and click **Record**. For a saved lecture, drag your files into the app, choose a model and language, and start transcription from the queue.

Click **?** in the top bar to open the illustrated guide. Under **Settings**, you can change the theme and choose English or Italian as the app language. The language your speakers use is a separate setting.

Transcribo checks for updates automatically. To check now, use **Transcribo → Check for Updates…** or the button in **Settings**. When an update is available, choose **Install Update** to download it and restart Transcribo from the app.

## Import MP3 audio and MP4 video

Drop an **MP3 recording** or an **MP4 video** into the transcription queue. For an MP4, Transcribo transcribes the audio track and lets you watch the video alongside the transcript. You can add MP3s and MP4s to the same queue.

Select **Keep the original audio and video** to replay the source files later in **History**.

## Choose a model

| Model | When to use it |
| --- | --- |
| **Whisper Large (Accurate)** | For audio or video files when accuracy is the priority. |
| **Whisper Turbo (Fast)** | For faster transcription of recorded audio and video. |
| **Nemotron (Real-time)** | For live transcription as you record and for transcribing saved files. It uses Core ML INT8 with FluidAudio. |

Nemotron supports live transcription in Italian, English, French, German, Spanish, and Portuguese. When importing files, you can choose a language for the whole queue or set it individually for each file.

## Follow a conversation

On **macOS 15 or later**, Transcribo can tell speakers apart and give each voice a color and a label such as **Speaker 1**. It automatically chooses between two speaker detection models. You can download them separately under **Settings → Manage models** before going offline.

- **Live recording model.** Turn on **Distinguish speakers** under **Live transcript** to see who is speaking as you record with the microphone. Words may appear before the label is ready.
- **File analysis model.** Turn on **Distinguish speakers** in the file settings before adding audio or video to the queue. This works with all three transcription models. Merged files share one set of speaker labels.
- **History.** Select a saved recording with a timed transcript. Choose **Distinguish speakers** to analyze it or **Rename speakers** to change a label and update your exports. **Reanalyze speakers** uses the file analysis model, even for recordings originally labeled live.

For shorter live transcription intervals, enable **Faster text** under **Settings → Manage models**. It checks for new words every 560 ms. The standard 1,120 ms mode uses less processing and is a good starting point on battery.

## Clean up noisy audio before transcribing

**Audio preprocessing** is an optional step that helps reduce background noise in MP3 recordings and MP4 audio tracks before transcription. Leave it off when speech is already clear. For a noisy classroom recording, start with **Gentle** and try **Balanced** or **Strong** if the noise still makes speech hard to hear. Stronger filters can also change how voices sound.

Enable **Audio preprocessing** in the queue, or open **Transcribe… → Advanced options** in **History** and turn on **Audio cleaning**. Select **Keep processed audio** to save a separate FLAC copy at the original sample rate.

## Review, organize, and export your lectures

- **Synchronized playback.** Play an audio file or MP4. When timestamps are available, the transcript highlights the current passage and scrolls along automatically. Click a passage to jump to that point.
- **History.** Open the clock icon to find lectures, rename them, play saved media, or transcribe a file again. Use the Trash icon to remove a lecture and its stored files from History.
- **Merge multiple parts.** If a lecture spans several files, reorder them in the queue and select **Merge transcripts**. The original files you keep are stored together and numbered in lecture order. In History, use the side navigator to switch parts and hide the recording list for more reading space.
- **Export your transcript.** Use **Download** to save the text as TXT, Markdown, or HTML.

### History

![Transcribo History with an audio lecture and its transcript on the left and saved recordings on the right](readme_images/history.png)

### Video playback with synchronized text

![An MP4 physics lesson playing in Transcribo with the current sentence highlighted and underlined in the transcript](readme_images/video-playback.png)

### Where your files are saved

Transcribo creates a `Transcribo` folder in the location you choose. Each lecture gets a subfolder named after its title, containing the TXT transcript and any original audio or video you chose to keep.

```text
Transcribo/
└── Physics lecture/
    ├── Physics lecture.txt
    ├── 01 - Introduction.mp3
    └── 02 - Exercises.mp4
```

In **History**, click **Show in Finder** to open a lecture’s folder. For an older entry, **Organize in Finder…** can copy it into the archive.

**Settings → History storage** shows where Transcribo keeps its own copies of saved lectures. Use **Run setup again…** to review the microphone permission, archive folder, and active models. Transcribo can reuse Nemotron from a previous installation and Whisper from the local Hugging Face cache.

### Search and edit lecture transcripts

- **Search History** finds text across saved lectures. **Find in transcript** searches the open lecture and highlights matching text. Select a timed result to jump to that point in the audio or video.
- **Add bookmark** marks the current point while you record. Open **Bookmarks** to rename a marker or jump back to it after recording.
- The **pencil next to the magnifying glass** lets you edit directly in the transcript. Save to update search results, exports, and the Finder archive while keeping text linked to playback.

## Development

<details>
<summary>Run from source</summary>

On an Apple silicon Mac, install Python and FFmpeg, then run `./start_app.sh`. The script sets up the Python environment and starts the web app at `http://localhost:7860`. Microphone recording, Nemotron, and History are available in the macOS app.

The web app stores transcripts in `data/transcriptions/` and cleaned audio copies in `data/processed_audio/`.

</details>

<details>
<summary>Build the macOS DMG</summary>

Use Swift 6.2 or later and a portable Python 3.13 distribution, such as the python.org build.

```sh
python3.13 -m venv build/macos-venv
build/macos-venv/bin/python -m pip download --only-binary=:all: \
  --platform macosx_14_0_arm64 --dest build/wheels -r macos/requirements.txt
build/macos-venv/bin/python -m pip install --no-index --find-links build/wheels -r macos/requirements.txt
PYTHON="$PWD/build/macos-venv/bin/python" bash macos/build-dmg.sh
```

The local build creates an ad hoc-signed DMG at `dist/Transcribo-macOS-arm64.dmg`. To publish a release, update both version fields in `macos/Info.plist` and use the matching tag, such as `v1.0.2`. With all signing secrets configured, the [macOS workflow](.github/workflows/macos.yml) signs and notarizes the DMG and publishes it to GitHub Releases. For a locally built release, use `macos/generate-appcast.sh` to sign the update feed and upload the DMG, `appcast.xml`, SHA-256 checksums, and matching FFmpeg source archive together.

Pass a version such as `1.1.0-beta.1` to `macos/build-dmg.sh` to build `Transcribo-Beta-macOS-arm64.dmg`. The beta has its own app bundle, History, preferences, and Finder archive. For a beta release, attach that DMG to the matching GitHub pre-release and publish its locally signed `appcast.xml` on the `beta-updates` branch. Use `macos/generate-appcast.sh` with the pre-release asset URL prefix and `Transcribo-Beta-macOS-arm64.dmg` as its third argument.

| GitHub Actions secret | Value |
| --- | --- |
| `MACOS_CERTIFICATE_BASE64` | Developer ID Application certificate and private key in a Base64-encoded P12 |
| `MACOS_CERTIFICATE_PASSWORD` | P12 password |
| `MACOS_SIGN_IDENTITY` | Full name of the Developer ID Application signing identity |
| `APPLE_NOTARY_KEY_BASE64` | Base64-encoded App Store Connect API key (`.p8`) |
| `APPLE_NOTARY_KEY_ID` | App Store Connect API key ID |
| `APPLE_NOTARY_ISSUER` | App Store Connect issuer ID |
| `SPARKLE_PRIVATE_ED_KEY` | Sparkle signing key matching the public key in `macos/Info.plist` |

The Sparkle key is stored in the macOS Keychain under the account `io.github.lori-in-the-clouds.transcribo`. To configure the GitHub Actions secret, export it with Sparkle’s `generate_keys --account io.github.lori-in-the-clouds.transcribo -x <private-key-file>`. Use a file outside the repository and keep the exported key private. Sparkle checks GitHub’s latest release asset `appcast.xml` for updates.

</details>
