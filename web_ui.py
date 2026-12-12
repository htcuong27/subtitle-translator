import argparse
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import urllib.parse
from http.server import HTTPServer, SimpleHTTPRequestHandler
import webbrowser
from dotenv import load_dotenv
from ai_settings import profile, public_settings, read_settings, requested_settings, save_settings
from recognition import detect_subtitle_region
from video_preview import VideoPreview
from translate import DEFAULT_INPUT, fingerprint
from subtitle_editor import edit_subtitles
from studio import StudioExport, available_voices, project, preview_voice
from waveform import waveform
from gemini import probe_connection, translate_batch
from web_media import (
    ROOT, runner, MediaHandlers, list_studio_projects, choose_local_folder,
    mark_subtitled as mark_subtitled, discover_videos as discover_videos,
)


WEB_DIR = ROOT / "web"

load_dotenv(ROOT / ".env")
video_preview = VideoPreview()
studio_export = StudioExport(ROOT)
whisper_translate_lock = threading.Lock()
whisper_state_lock = threading.Lock()
whisper_cancel = threading.Event()
whisper_process = None
whisper_job_id = None
WHISPER_TRANSLATION_MODELS = {'tiny', 'base', 'small', 'medium', 'large-v3'}


def translate_speech(video, output, language, source_output=None, model=None):
    global whisper_process
    if model is not None and model not in WHISPER_TRANSLATION_MODELS:
        raise ValueError('Model Whisper không hỗ trợ lựa chọn này.')
    with whisper_state_lock:
        if whisper_cancel.is_set():
            raise RuntimeError('Đã dừng dịch Whisper.')
        command = [sys.executable, str(ROOT / 'speech_worker.py'), str(video), str(output), language]
        if source_output is not None:
            command.append(str(source_output))
        options = {'env': {**os.environ, 'WHISPER_MODEL': model}} if model else {}
        process = subprocess.Popen(command,
                                   text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True, **options)
        whisper_process = process
    try:
        _, stderr = process.communicate()
    finally:
        with whisper_state_lock:
            if whisper_process is process:
                whisper_process = None
    if whisper_cancel.is_set():
        raise RuntimeError('Đã dừng dịch Whisper.')
    if process.returncode:
        detail = (stderr or '').strip().splitlines()
        raise RuntimeError(f"Whisper thất bại (mã {process.returncode}): {detail[-1][-500:] if detail else 'không có chi tiết'}")


def stop_speech(job_id):
    with whisper_state_lock:
        if not whisper_translate_lock.locked() or job_id != whisper_job_id:
            return False
        whisper_cancel.set()
        process = whisper_process
        if process is not None:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
    if process is not None:
        def force_stop():
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        threading.Thread(target=force_stop, daemon=True).start()
    return True


class AppRequestHandler(MediaHandlers, SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(WEB_DIR), **kwargs)

    def handle(self):
        try:
            super().handle()
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True

    def end_headers(self):
        if urllib.parse.urlparse(self.path).path.endswith(('.html', '.js', '.css')):
            self.send_header('Cache-Control', 'no-cache')
        super().end_headers()

    def local_request(self):
        host = self.headers.get("Host")
        return (host in (f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}")
                and self.headers.get("Origin") in (None, f"http://{host}"))

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)

        if path.startswith("/api/") and not self.local_request():
            self.send_error(403)
            return

        if path == "/":
            self.path = "/index.html"
            return super().do_GET()

        if path == "/api/videos":
            self.handle_get_videos(query)
            return

        if path == "/api/video_info":
            self.handle_get_video_info(query)
            return

        if path == "/api/frame":
            self.handle_get_frame(query)
            return

        if path == "/api/stream":
            try:
                self.handle_stream_video(query)
            except (BrokenPipeError, ConnectionResetError):
                # Browsers cancel video requests when seeking or changing sources.
                self.close_connection = True
            return

        if path == "/api/logs":
            self.handle_sse_logs()
            return

        if path == "/api/ai_settings":
            self.send_json(public_settings(read_settings()))
            return

        if path == "/api/studio/projects":
            folder = query.get("folder", [""])[0]
            output = query.get("output", ["outputs"])[0]
            self.send_json({'projects': list_studio_projects(folder or DEFAULT_INPUT, (ROOT / output).resolve())})
            return

        if path == "/api/studio/status":
            self.send_json(studio_export.snapshot())
            return

        if path == "/api/studio/voices":
            try:
                self.send_json({'voices': available_voices()})
            except (RuntimeError, OSError) as error:
                self.send_json({'error': str(error)}, status=400)
            return

        if path == "/api/live_ocr":
            try:
                self.send_json(runner.live_subtitles(query.get('video', [''])[0], query.get('target', ['Vietnamese'])[0],
                                                  query.get('output', ['outputs'])[0]))
            except (ValueError, OSError) as error:
                self.send_json({'error': str(error)}, status=400)
            return

        if path == "/api/status":
            self.send_json(runner.snapshot())
            return

        # Serve static assets
        return super().do_GET()

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if not self.local_request():
            self.send_error(403)
            return

        content_length = int(self.headers.get("Content-Length", 0))
        post_data = self.rfile.read(content_length) if content_length > 0 else b"{}"

        try:
            body = json.loads(post_data.decode("utf-8")) if post_data else {}
        except Exception:
            body = {}

        if path == "/api/live_ocr":
            try:
                if not isinstance(body, dict) or not isinstance(body.get('video'), str) or not isinstance(body.get('target'), str):
                    raise ValueError('Yêu cầu phụ đề không hợp lệ.')
                self.send_json(runner.live_subtitles(body['video'], body['target'], body.get('output', 'outputs'), body))
            except (ValueError, OSError, RuntimeError) as error:
                self.send_json({'error': str(error)}, status=400)
            return

        if path in ("/api/ai_settings", "/api/ai_settings/test"):
            if self.headers.get_content_type() != "application/json":
                self.send_json({"error": "Yêu cầu phải dùng JSON."}, status=415)
                return
            try:
                if path.endswith("/test"):
                    settings, provider, fields = requested_settings(body)
                    settings["profiles"][provider] = fields
                    probe_connection(provider, profile(settings, provider))
                    self.send_json({"message": "Kết nối thành công. API đã trả lời từ model đã chọn."})
                else:
                    with runner.lock:
                        if runner.status == "running":
                            raise ValueError("Hãy đợi hàng đợi hoàn tất trước khi đổi cấu hình AI.")
                        settings = save_settings(body)
                    self.send_json(settings)
            except ValueError as error:
                self.send_json({"error": str(error)}, status=400)
            except RuntimeError as error:
                self.send_json({"error": str(error)}, status=502)
            except OSError:
                self.send_json({"error": "Không thể đọc hoặc lưu cấu hình AI trên máy."}, status=500)
            return

        if path == "/api/choose_folder":
            if self.headers.get_content_type() != 'application/json':
                self.send_error(415, "Expected application/json")
                return
            try:
                self.send_json({"folder": choose_local_folder()})
            except (OSError, RuntimeError) as error:
                self.send_json({"error": str(error)}, status=400)
            return

        if path == "/api/detect_ocr":
            try:
                video = self.source_video(body.get("video"), body.get("folder"))
                self.send_json({"region": detect_subtitle_region(video)})
            except Exception as error:
                self.send_json({"error": str(error)}, status=400)
            return

        if path == "/api/studio/waveform":
            if self.headers.get_content_type() != 'application/json':
                self.send_error(415, "Expected application/json")
                return
            try:
                if not isinstance(body, dict):
                    raise ValueError('Yêu cầu không hợp lệ')
                video = self.source_video(body.get('video'), body.get('folder'))
                self.send_json(waveform(video))
            except (ValueError, RuntimeError, OSError) as error:
                self.send_json({'error': str(error)}, status=400)
            return

        if path == "/api/studio/voice-preview":
            if self.headers.get_content_type() != 'application/json':
                self.send_error(415, "Expected application/json")
                return
            try:
                self.send_json(preview_voice(body))
            except (ValueError, RuntimeError, OSError) as error:
                self.send_json({'error': str(error)}, status=400)
            return

        if path == "/api/studio/translate-speech":
            if self.headers.get_content_type() != 'application/json':
                self.send_error(415, 'Expected application/json')
                return
            try:
                global whisper_job_id
                if not isinstance(body, dict) or body.get('source_language') not in ('vi', 'zh'):
                    raise ValueError('Chọn ngôn ngữ nguồn tiếng Việt hoặc tiếng Trung.')
                if not isinstance(body.get('include_source', False), bool):
                    raise ValueError('Tùy chọn lời gốc không hợp lệ.')
                model = body.get('whisper_model', '')
                if not isinstance(model, str) or (model and model not in WHISPER_TRANSLATION_MODELS):
                    raise ValueError('Model Whisper không hỗ trợ lựa chọn này.')
                configured_model = os.getenv('WHISPER_MODEL', 'base').strip().lower()
                if not model and (configured_model in {'turbo', 'large-v3-turbo'} or
                                  configured_model in {'tiny.en', 'base.en', 'small.en', 'medium.en', 'distil-small.en', 'distil-medium.en'}):
                    raise ValueError('Model Whisper mặc định không hỗ trợ dịch lời nói sang tiếng Anh; hãy chọn model đa ngôn ngữ.')
                job_id = body.get('job_id')
                if job_id is not None and (not isinstance(job_id, str) or len(job_id) > 128 or not job_id):
                    raise ValueError('Mã lượt dịch không hợp lệ.')
                video = self.source_video(body.get('video'), body.get('folder'))
                with whisper_state_lock:
                    if not whisper_translate_lock.acquire(blocking=False):
                        raise ValueError('Whisper đang dịch video khác; hãy đợi hoàn tất.')
                    whisper_job_id = job_id
                    whisper_cancel.clear()
                try:
                    source_hash = fingerprint(video)
                    with tempfile.TemporaryDirectory(prefix='vts-whisper-translate-') as tmp:
                        output = Path(tmp) / 'english.srt'
                        source_output = Path(tmp) / 'source.srt' if body.get('include_source') else None
                        if source_output is None and not model:
                            translate_speech(video, output, body['source_language'])
                        elif not model:
                            translate_speech(video, output, body['source_language'], source_output)
                        else:
                            translate_speech(video, output, body['source_language'], source_output, model=model)
                        text = output.read_text(encoding='utf-8')
                        source_text = source_output.read_text(encoding='utf-8') if source_output is not None else ''
                        if not text.strip():
                            raise ValueError('Whisper không tìm thấy lời nói để dịch.')
                        if fingerprint(video) != source_hash:
                            raise ValueError('Video nguồn đã thay đổi trong lúc dịch; hãy thử lại.')
                        with whisper_state_lock:
                            if whisper_cancel.is_set():
                                raise RuntimeError('Đã dừng dịch Whisper.')
                            self.send_json({'text': text, 'source': source_text})
                finally:
                    with whisper_state_lock:
                        whisper_job_id = None
                        whisper_translate_lock.release()
            except (ValueError, RuntimeError, OSError) as error:
                self.send_json({'error': str(error)}, status=400)
            return

        if path == "/api/studio/stop-speech":
            if self.headers.get_content_type() != 'application/json':
                self.send_error(415, 'Expected application/json')
                return
            self.send_json({'stopping': stop_speech(body.get('job_id') if isinstance(body, dict) else None)})
            return

        if path in ("/api/studio/project/load", "/api/studio/project/save", "/api/studio/project/history"):
            if self.headers.get_content_type() != 'application/json':
                self.send_error(415, "Expected application/json")
                return
            try:
                if not isinstance(body, dict):
                    raise ValueError('Yêu cầu không hợp lệ')
                self.source_video(body.get('video'), body.get('folder'))
                self.send_json(project(ROOT, body, save=path.endswith('/save'), history=path.endswith('/history')))
            except (ValueError, OSError) as error:
                self.send_json({'error': str(error)}, status=400)
            return

        if path == "/api/studio/stop":
            if self.headers.get_content_type() != 'application/json':
                self.send_error(415, "Expected application/json")
                return
            studio_export.stop()
            self.send_json(studio_export.snapshot())
            return

        if path == "/api/studio/export":
            if self.headers.get_content_type() != 'application/json':
                self.send_error(415, "Expected application/json")
                return
            try:
                if not isinstance(body, dict):
                    raise ValueError('Yêu cầu không hợp lệ')
                self.source_video(body.get('video'), body.get('folder'))
                studio_export.start(body)
                self.send_json({'ok': True})
            except (ValueError, OSError) as error:
                self.send_json({'error': str(error)}, status=400)
            return

        if path == "/api/preview_burn":
            if self.headers.get_content_type() != 'application/json':
                self.send_error(415, "Expected application/json")
                return
            try:
                self.send_json(video_preview.render(body))
            except Exception as error:
                self.send_json({'error': str(error)}, status=400)
            return

        if path in ("/api/subtitles/load", "/api/subtitles/save", "/api/translate_text"):
            if self.headers.get_content_type() != 'application/json':
                self.send_error(415, "Expected application/json")
                return
            try:
                if not isinstance(body, dict):
                    raise ValueError('Yêu cầu không hợp lệ')
                if path == "/api/translate_text":
                    text = body.get('text')
                    if not isinstance(text, str) or not text.strip() or len(text) > 10000:
                        raise ValueError('Nhập văn bản cần dịch (tối đa 10000 ký tự)')
                    result = {'text': translate_batch([{'index': '1', 'text': text}], target_language=body.get("target", "Vietnamese"))[0]}
                else:
                    with runner.lock:
                        if runner.status == 'running':
                            raise ValueError('Hãy đợi hàng đợi hoàn tất trước khi sửa phụ đề')
                        result = edit_subtitles(ROOT, body, save=path.endswith('/save'))
                self.send_json(result)
            except Exception as error:
                self.send_json({'error': str(error)}, status=400)
            return

        if path == "/api/test_ocr":
            self.handle_test_ocr(body)
            return

        if path == "/api/start_translate":
            self.handle_start_translate(body)
            return

        if path == "/api/stop_translate":
            self.handle_stop_translate()
            return

        if path == "/api/reset_process_status":
            self.handle_reset_process_status()
            return

        if path == "/api/sync_preview":
            self.handle_sync_preview(body)
            return

        self.send_error(404, "Not Found")

def find_free_port(start_port=7860, max_attempts=20):
    for p in range(start_port, start_port + max_attempts):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", p))
                return p
            except OSError:
                continue
    return start_port


def main():
    parser = argparse.ArgumentParser(description="Web UI cho Subtitle Translator")
    parser.add_argument("--port", type=int, default=0, help="Cổng chạy server (mặc định: tự tìm cổng từ 7860)")
    parser.add_argument("--no-browser", action="store_true", help="Không tự động mở trình duyệt")
    args = parser.parse_args()

    port = args.port if args.port > 0 else find_free_port()
    server_address = ("127.0.0.1", port)

    from socketserver import ThreadingMixIn
    class ThreadedHTTPServer(ThreadingMixIn, HTTPServer):
        daemon_threads = True

    httpd = ThreadedHTTPServer(server_address, AppRequestHandler)
    url = f"http://127.0.0.1:{port}"
    print(f"\n=======================================================")
    print(f"  🎬 Subtitle Translator - OCR Region Selector UI")
    print(f"  Truy cập: {url}")
    print(f"  Nhấn Ctrl+C để dừng server.")
    print(f"=======================================================\n")

    if not args.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nĐang tắt server...")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
