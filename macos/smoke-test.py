import argparse
import base64
import http.cookiejar
import json
import os
import plistlib
import re
import secrets
import selectors
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import wave
from pathlib import Path


def check_backend(base: str, token: str, folder: Path, audio: Path | None, archive_name: str) -> None:
    client = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
    )

    def request(path, *, method="GET", headers=None, body=None):
        headers = {"Origin": base, **(headers or {})}
        with client.open(urllib.request.Request(base + path, data=body, headers=headers, method=method), timeout=10) as response:
            return response.read()

    try:
        request("/api/state")
    except urllib.error.HTTPError as error:
        assert error.code == 403
    else:
        raise AssertionError("The desktop backend accepted an unauthenticated request.")

    page = request("/", headers={"X-Transcribo-Token": token})
    assert b"<title>Transcribo</title>" in page and b'id="startRecording"' in page
    assert b'id="lectureHistoryDialog"' in page and b'id="trashLectureDialog"' in page
    assert b'id="guideDialog"' in page and b'id="welcomeDialog"' in page and b'id="modelManager"' in page
    assert b'id="recordingLanguage"' in page and b'id="preprocessSampleRate"' not in page
    assert b'id="lectureProgressBar"' in page and b'id="queuePlayback"' in page
    assert b'id="lectureDownloadMenu"' in page and b"Follow playback" not in page
    assert b'topbar-rounded' in page
    assert page.count(b'role="tabpanel"') == 5
    for control in ("tab-general", "tab-appearance", "tab-archive", "tab-advanced", "tab-about",
                    "automaticUpdates", "checkForUpdates", "showReleaseNotes", "releaseHighlights"):
        assert page.count(f'id="{control}"'.encode()) == 1, control
    assert request("/static/app-icon.png").startswith(b"\x89PNG")
    for control in ("guideQuery", "guideTopics", "guideVideo", "guideAction"):
        assert page.count(f'id="{control}"'.encode()) == 1, control
    for language in ("it", "en"):
        for topic in ("record", "files", "voices", "history", "edit", "parts", "retry", "archive", "models", "settings", "updates"):
            asset = f"/static/guide/{language}/{topic}"
            assert request(asset + ".png").startswith(b"\x89PNG"), asset
            if topic in ("record", "files", "voices", "edit", "settings"):
                # WebKit loads local videos using byte ranges.
                header = request(asset + ".mp4", headers={"Range": "bytes=0-15"})
                assert len(header) == 16 and header[4:8] == b"ftyp", asset
    for control in ("toggleLectureHistorySidebar", "lecturePartNavigator", "lectureSpeakerButton",
                    "previewSpeakers", "liveSpeakers", "fileSpeakers", "quickLive"):
        assert f'id="{control}"'.encode() in page, control
    for control in ("historySearch", "toggleLectureSearch", "toggleLectureEdit", "markRecording"):
        assert f'id="{control}"'.encode() in page
    for path in ("/static/app.js", "/static/desktop.js", "/static/desktop.css", "/static/lectures.js",
                 "/static/guide.js", "/static/guide.css", "/static/archive.js",
                 "/static/i18n.js", "/static/models.js", "/static/settings.css", "/static/updates.js", "/static/media.js", "/static/lecture-tools.js"):
        assert request(path)
    assert json.loads(request("/api/library")) == {"entries": []}
    assert json.loads(request("/api/library/search?q=lecture")) == {"matches": [], "truncated": False}
    assert json.loads(request("/health"))["native_mlx"]
    initial = json.loads(request("/api/desktop/settings"))
    assert initial["theme"] == "system" and not initial["folder_available"] and not initial["setup_complete"]
    assert set(json.loads(request("/api/desktop/models"))) == {"Large", "Turbo"}
    changes = {"output_folder": str(folder), "theme": "dark", "language": "en", "interface_language": "it", "setup_complete": True}
    saved = json.loads(request("/api/desktop/settings", method="PATCH",
                               headers={"Content-Type": "application/json"}, body=json.dumps(changes).encode()))
    archive = folder.resolve() / archive_name
    assert saved == {**changes, "output_folder": str(archive), "folder_available": True, "enabled_models": None}
    assert json.loads(request("/api/desktop/settings")) == saved
    page = request("/")
    assert b'<html lang="it">' in page and b'>Come usare Transcribo<' in page
    def sync(action, **params):
        status = json.loads(request("/api/archive", method="POST", headers={"Content-Type": "application/json"},
                                    body=json.dumps(dict(action=action, **params)).encode()))
        deadline = time.monotonic() + 10
        while status["running"] and time.monotonic() < deadline:
            time.sleep(.05)
            status = json.loads(request("/api/archive"))
        assert not status["running"] and not status.get("error") and not status["issues"], status

    lesson = archive / "Sample"
    lesson.mkdir()
    (lesson / "original.wav").write_bytes((folder.parent / "probe.wav").read_bytes())
    (lesson / "lesson.txt").write_text("Local transcript")
    sync("scan")
    entry, = json.loads(request("/api/library"))["entries"]
    endpoint = "/api/library/" + entry["id"]
    assert request(endpoint + "/media/0", headers={"Range": "bytes=0-3"}) == b"RIFF"
    renamed = json.loads(request(endpoint, method="PATCH", headers={"Content-Type": "application/json"},
                                 body=b'{"title":"Test lesson"}'))
    assert renamed["title"] == "Test lesson" and not lesson.exists()
    assert (archive / "Test lesson" / "Test lesson.txt").read_text() == "Local transcript"
    destination = folder.parent / "Safe copy"
    destination.mkdir()
    sync("transfer", path=str(destination))
    copy, = json.loads(request("/api/library"))["entries"]
    assert copy["title"] == renamed["title"] and copy["id"] != entry["id"]
    assert request("/api/library/" + copy["id"] + "/media/0") == (folder.parent / "probe.wav").read_bytes()
    sync("open", path=str(folder))
    assert json.loads(request("/api/library"))["entries"][0]["id"] == entry["id"]
    if audio is None:
        return

    boundary = secrets.token_hex()
    for preprocessing in ("false", "true"):
        parts = [
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
            for name, value in (("model", "Turbo"), ("use_preprocessing", preprocessing),
                                ("preprocessing_mode", "aggressive"), ("keep_media", "true"))
        ]
        parts.extend([
            f'--{boundary}\r\nContent-Disposition: form-data; name="files"; filename="smoke.wav"\r\n'
            'Content-Type: audio/wav\r\n\r\n'.encode(),
            audio.read_bytes(), f"\r\n--{boundary}--\r\n".encode(),
        ])
        created = json.loads(request("/api/jobs", method="POST",
                                     headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
                                     body=b"".join(parts)))
        job_id = created["jobs"][0]["id"]
        end = time.monotonic() + 180
        while time.monotonic() < end:
            state = json.loads(request("/api/state"))
            job = next(item for item in state["jobs"] if item["id"] == job_id)
            if job["status"] in {"completed", "failed"}:
                break
            time.sleep(0.5)
        assert job["status"] == "completed", job.get("error") or job
        finder = Path(json.loads(request(f"/api/library/{job_id}/finder"))["path"])
        assert finder.parent == archive and (finder / (finder.name + ".wav")).is_file()
        transcript = (finder / (finder.name + ".txt")).read_text(encoding="utf-8")
        assert "test" in transcript.lower() and "audio" in transcript.lower(), transcript
        for extension in ("txt", "md", "html"):
            assert b"audio" in request(f'/download/{job["output_file"]}?format={extension}').lower()
        print(f'{job["output_file"]} ({job["compute_device"]}): {transcript.strip()}')


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("app", type=Path)
    parser.add_argument("--audio", type=Path, help="Local WAV saying the words 'test' and 'audio'")
    args = parser.parse_args()
    contents = args.app.resolve() / "Contents"
    helpers = contents / "Helpers"
    with (contents / "Info.plist").open("rb") as info:
        bundle = plistlib.load(info)
    icon_name = bundle["CFBundleIconFile"]
    beta = bundle.get("TranscriboChannel") == "beta"
    archive_name = "Transcribo Beta" if beta else "Transcribo"
    if beta:
        version = re.fullmatch(r"(\d+\.\d+\.\d+)-beta\.(\d+)", bundle["TranscriboVersion"])
        assert version and version[1] == bundle["CFBundleShortVersionString"]
        assert bundle["CFBundleVersion"] == f"{version[1]}b{version[2]}"
        assert bundle["CFBundleIdentifier"].endswith(".beta")
        assert "/beta-updates/" in bundle["SUFeedURL"]
    else:
        assert bundle["CFBundleVersion"] == bundle["CFBundleShortVersionString"]
        assert bundle["CFBundleIdentifier"] == "io.github.lori-in-the-clouds.transcribo"
        assert "/releases/latest/download/appcast.xml" in bundle["SUFeedURL"]
    assert bundle["SUFeedURL"].startswith("https://") and bundle["SUFeedURL"].endswith("/appcast.xml")
    assert len(base64.b64decode(bundle["SUPublicEDKey"], validate=True)) == 32
    assert bundle["SUEnableAutomaticChecks"] and not bundle["SUAllowsAutomaticUpdates"]
    assert bundle["SUVerifyUpdateBeforeExtraction"] and bundle["SURequireSignedFeed"]
    assert (contents / "Frameworks" / "Sparkle.framework" / "Sparkle").is_file()
    with (contents / "Resources" / icon_name).open("rb") as icon:
        assert icon.read(4) == b"icns"
    catalog = json.loads((contents / "Resources" / "i18n.it.json").read_text(encoding="utf-8"))
    assert catalog["Quit Transcribo"] == "Esci da Transcribo"

    with tempfile.TemporaryDirectory(prefix="transcribo-smoke-") as directory:
        root = Path(directory).resolve()
        folder = root / "Saved Transcripts"
        folder.mkdir()
        sample = root / "probe.wav"
        with wave.open(str(sample), "wb") as file:
            file.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            file.writeframes(bytes(32000))
        subprocess.run([helpers / "ffprobe", "-v", "error", str(sample)], check=True)
        subprocess.run([helpers / "ffmpeg", "-v", "error", "-i", str(sample),
                        "-c:a", "flac", root / "probe.flac"], check=True)
        token = secrets.token_hex()
        env = {
            **os.environ,
            "PATH": f"{helpers}:/usr/bin:/bin:/usr/sbin:/sbin",
            "TRANSCRIBER_DESKTOP_TOKEN": token,
            "TRANSCRIBER_DATA_DIR": str(root / "support"),
            "TRANSCRIPTION_ENGINE": "mlx",
            "HF_HUB_OFFLINE": "1",
            "TRANSCRIBO_CHANNEL": "beta" if beta else "stable",
            "TRANSCRIBER_DESKTOP_EXECUTABLE": str(contents / "MacOS" / "Transcribo"),
            "TRANSCRIBO_CAN_DIARIZE": "1",
        }
        with (root / "backend.log").open("w+") as log, subprocess.Popen(
            [contents / "MacOS" / "transcribo-backend"], cwd=root, env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log,
        ) as service:
            try:
                with selectors.DefaultSelector() as selector:
                    selector.register(service.stdout, selectors.EVENT_READ)
                    if not selector.select(timeout=45):
                        raise TimeoutError("The packaged backend did not start.")
                    announcement = service.stdout.readline().decode().strip()
                assert announcement.startswith("TRANSCRIBO_PORT="), announcement
                check_backend("http://127.0.0.1:" + announcement.split("=")[1], token, folder, args.audio, archive_name)
            except Exception:
                log.seek(0)
                print(log.read())
                raise
            finally:
                service.stdin.close()
                try:
                    service.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    service.kill()
                    service.wait()
        assert json.loads((root / "support" / "settings.json").read_text())["output_folder"] == str(folder.resolve() / archive_name)
    print("Packaged FFmpeg, web UI, authentication, preferences, and recording history passed.")


if __name__ == "__main__":
    main()
