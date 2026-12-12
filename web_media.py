import base64
import json
import mimetypes
import os
from pathlib import Path
import queue
import shlex
import re
import subprocess
import cv2
from media import _get_video_info
from live_ocr import apply_rules, live_options
from recognition import (
    _ocr_engine, clean_ocr_subtitle, parse_crop_box, parse_ocr_config, prepare_ocr_frame,
    read_white_horizontal_text, subtitle_crops, subtitle_ocr_engine,
)
from web_runner import RunnerState
from translate import DEFAULT_INPUT, fingerprint


ROOT = Path(__file__).resolve().parent
runner = RunnerState(ROOT)


def discover_videos(search_dirs):
    results = []
    seen = set()
    for directory in search_dirs:
        dir_path = Path(directory).resolve()
        if not dir_path.exists():
            continue
        for entry in sorted(dir_path.rglob("*")):
            if entry.suffix.lower() != ".mp4":
                continue
            p = entry.resolve()
            if not p.is_relative_to(dir_path) or p.is_relative_to(ROOT / "models"):
                continue
            if (p.is_file() and p not in seen and not p.name.startswith(".")
                    and ".en.studio-" not in p.name.lower()
                    and not p.name.lower().endswith((".vi.burned.mp4", ".vi.softsub.mp4", ".en.burned.mp4", ".en.softsub.mp4"))):
                seen.add(p)
                size_mb = p.stat().st_size / (1024 * 1024)
                results.append({
                    "path": str(p),
                    "rel_path": str(p.relative_to(dir_path)),
                    "size": f"{size_mb:.1f} MB",
                })
    return results


def mark_subtitled(videos, output, target="Vietnamese", source_language="zh"):
    code = "en" if target == "English" else "vi"
    if not videos:
        return
    hashes = {}
    for directory in {ROOT / "outputs", output}:
        for srt in directory.rglob(f"*.{code}.srt"):
            destination = srt.parent.parent
            if ".archive" in srt.parts:
                continue
            try:
                if (srt.parent.name == "outputs" and (destination / ("srt.done" if code == "vi" else "en.srt.done")).is_file()
                        and srt.is_file() and srt.stat().st_size):
                    identity = json.loads((destination / "source.json").read_text())
                    if identity.get("source_language", "zh") != source_language:
                        continue
                    source_hash = identity["sha256"]
                    hashes.setdefault(srt.name[:-len(f".{code}.srt")], set()).add(source_hash)
            except (OSError, ValueError, TypeError, KeyError):
                continue
    for video in videos:
        path = Path(video["path"])
        candidates = hashes.get(path.stem)
        try:
            video["subtitled"] = bool(candidates and fingerprint(path) in candidates)
        except OSError:
            video["subtitled"] = False


def list_studio_projects(folder, output):
    folder, output = Path(folder).resolve(), Path(output).resolve()
    if not folder.is_dir() or not output.is_dir():
        return []
    videos = [Path(item['path']) for item in discover_videos([folder])]
    hashes = {}
    projects = []
    for path in output.rglob('studio-project.en.json'):
        try:
            if '.archive' in path.relative_to(output).parts or not path.resolve().is_relative_to(output) or path.stat().st_size > 2_000_000:
                continue
            data = json.loads(path.read_text(encoding='utf-8'))
            if data.get('version') != 1:
                continue
            for source_language in ('zh', 'vi'):
                destination = path.parent.parent if source_language == 'vi' else path.parent
                if source_language == 'vi' and path.parent.name != 'source-vi':
                    continue
                if data.get('source_language', source_language) != source_language:
                    continue
                candidates = [v for v in videos if v.stem == destination.name]
                matches = []
                for video in candidates:
                    if (data.get('video') and data['video'] != str(video)
                            and Path(data['video']).is_file()):
                        continue
                    if video not in hashes:
                        hashes[video] = fingerprint(video)
                    if hashes[video] != data.get('source_sha256'):
                        continue
                    matches.append(video)
                if len(matches) != 1:
                    continue
                video = matches[0]
                projects.append({'video': str(video), 'output': str(destination.parent),
                                 'source_language': source_language, 'updated': path.stat().st_mtime,
                                 'name': str(video.relative_to(folder)), 'path': str(path)})
                break
        except (OSError, ValueError, TypeError):
            continue
    return sorted(projects, key=lambda item: item['updated'], reverse=True)


def choose_local_folder():
    script = """
try
    return POSIX path of (choose folder with prompt "Chọn thư mục video")
on error number -128
    return ""
end try
"""
    result = subprocess.run(['osascript', '-e', script], capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError('Không mở được hộp chọn thư mục trên macOS')
    value = result.stdout.rstrip('\n')
    return str(Path(value).resolve()) if value else ""


def update_preview_script(video_path: str, output_path: str) -> None:
    """Cập nhật preview.sh với input và output của video hiện tại."""
    preview_file = ROOT / "preview.sh"
    try:
        vid_p = Path(video_path).resolve()
        try:
            rel_vid = os.path.relpath(vid_p, ROOT)
        except ValueError:
            rel_vid = str(vid_p)

        out_p = Path(output_path).resolve()
        try:
            rel_out = os.path.relpath(out_p, ROOT)
        except ValueError:
            rel_out = str(out_p)

        content = f"""#!/bin/sh
set -eu
cd "$(dirname "$0")"
exec ./translate.sh \\
  --input {shlex.quote(rel_vid)} \\
  --output {shlex.quote(rel_out)} \\
  --mode burn "$@"
"""
        preview_file.write_text(content, encoding="utf-8")
        preview_file.chmod(0o755)
    except Exception as e:
        print(f"Lỗi khi cập nhật preview.sh: {e}")


class MediaHandlers:
    # --- Handlers ---
    def send_json(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    @staticmethod
    def source_video(value, folder):
        if not isinstance(value, str) or not isinstance(folder, str) or not folder:
            raise ValueError("Hãy chọn thư mục video")
        path = Path(value).resolve()
        directory = Path(folder).resolve()
        if (not path.is_relative_to(directory) or path.is_relative_to(ROOT / "models")
                or not path.is_file() or path.suffix.lower() != ".mp4"
                or path.name.startswith(".")
                or ".en.studio-" in path.name.lower()
                or path.name.lower().endswith((".vi.burned.mp4", ".vi.softsub.mp4", ".en.burned.mp4", ".en.softsub.mp4"))):
            raise ValueError("Video phải nằm trong thư mục đã chọn")
        return path

    def handle_get_videos(self, query):
        folder = Path(query.get("folder", [""])[0] or DEFAULT_INPUT).resolve()
        output = (ROOT / query.get("output", ["outputs"])[0]).resolve()
        videos = discover_videos([folder])
        mark_subtitled(videos, output, query.get("target", ["Vietnamese"])[0], query.get("source_language", ["zh"])[0])
        self.send_json({"folder": str(folder), "videos": videos})

    def handle_get_video_info(self, query):
        video_path = query.get("path", [None])[0]
        if not video_path or not os.path.exists(video_path):
            self.send_json({"error": "Video không tồn tại"}, status=404)
            return
        try:
            fps, duration, width, height = _get_video_info(Path(video_path))
            self.send_json({
                "fps": round(fps, 2),
                "duration": round(duration, 2),
                "width": width,
                "height": height,
            })
        except Exception as e:
            self.send_json({"error": str(e)}, status=500)

    def handle_get_frame(self, query):
        video_path = query.get("path", [None])[0]
        t_sec = float(query.get("time", [0])[0])

        if not video_path or not os.path.exists(video_path):
            self.send_error(404)
            return

        try:
            cap = cv2.VideoCapture(video_path)
            fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(t_sec * fps))
            ret, frame = cap.read()
            cap.release()

            if not ret or frame is None:
                self.send_error(500)
                return

            _, jpeg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
            body = jpeg.tobytes()

            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except Exception:
            self.send_error(500)

    def handle_stream_video(self, query):
        video_path_str = query.get("path", [None])[0]
        if not video_path_str or not os.path.exists(video_path_str):
            self.send_error(404)
            return

        file_path = Path(video_path_str).resolve()
        if not file_path.is_file() or file_path.suffix.lower() != ".mp4":
            self.send_error(404)
            return
        file_size = file_path.stat().st_size
        range_header = self.headers.get("Range", None)

        content_type = mimetypes.guess_type(str(file_path))[0] or "video/mp4"

        if range_header:
            match = re.search(r"bytes=(\d+)-(\d*)", range_header)
            if match:
                start = int(match.group(1))
                end = int(match.group(2)) if match.group(2) else file_size - 1
                end = min(end, file_size - 1)
                length = end - start + 1

                self.send_response(206)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
                self.send_header("Content-Length", str(length))
                self.send_header("Accept-Ranges", "bytes")
                self.end_headers()

                with file_path.open("rb") as f:
                    f.seek(start)
                    chunk_size = 64 * 1024
                    remaining = length
                    while remaining > 0:
                        read_len = min(chunk_size, remaining)
                        data = f.read(read_len)
                        if not data:
                            break
                        self.wfile.write(data)
                        remaining -= len(data)
                return

        # Full video request
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(file_size))
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()
        with file_path.open("rb") as f:
            while chunk := f.read(64 * 1024):
                self.wfile.write(chunk)

    def handle_test_ocr(self, body):
        video_path = body.get("video")
        t_sec = float(body.get("time", 0.0))
        crop_arr = body.get("crop", [0.78, 0.96, 0.12, 0.88])

        if not video_path or not os.path.exists(video_path):
            self.send_json({"error": "Video không tồn tại"}, status=404)
            return

        try:
            cap = cv2.VideoCapture(video_path)
            fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(t_sec * fps))
            ret, frame = cap.read()
            cap.release()

            if not ret or frame is None:
                self.send_json({"error": "Không đọc được khung hình video"}, status=500)
                return

            h, w = frame.shape[:2]
            crop_str = f"{crop_arr[0]},{crop_arr[1]},{crop_arr[2]},{crop_arr[3]}"
            y1, y2, x1, x2 = parse_crop_box(crop_str, w, h)

            config = parse_ocr_config(body['ocr_regions']) if body.get('ocr_regions') else None
            if config and not body.get('ocr_only'):
                frame = prepare_ocr_frame(frame, config)
                y1, y2, x1, x2 = 0, h, 0, w
            crops = list(subtitle_crops(frame, config, (y1, y2, x1, x2))) if body.get('ocr_only') else [frame[y1:y2, x1:x2]]
            cropped = crops[0]
            _, thumb_jpg = cv2.imencode(".jpg", cropped, [cv2.IMWRITE_JPEG_QUALITY, 90])
            b64_thumb = base64.b64encode(thumb_jpg).decode("utf-8")

            if body.get("ocr_only"):
                with subtitle_ocr_engine(config) as ocr:
                    lines = [line for crop in crops for line in read_white_horizontal_text(crop, ocr, config)]
                separator = "\n"
            else:
                ocr = _ocr_engine()
                if ocr is None:
                    raise RuntimeError("Cần RapidOCR để thử nhận dạng")
                results, _ = ocr(cropped)
                lines = [(text.strip(), float(conf)) for _, text, conf in results or []
                         if text.strip() and float(conf) > 0.35]
                separator = ""
            details = []
            for text, conf in lines:
                cleaned = clean_ocr_subtitle(text)
                if cleaned:
                    details.append({"text": cleaned, "conf": round(conf, 2)})
            ocr_text = separator.join(item["text"] for item in details)

            filtered = apply_rules(ocr_text, live_options('', body.get('rules', []))['rules'], 'source') if body.get('ocr_only') else ocr_text
            self.send_json({
                "ok": True,
                "text": filtered,
                "filtered": ocr_text if filtered != ocr_text else "",
                "details": details,
                "crop_coords": [y1, y2, x1, x2],
                "crop_image": b64_thumb,
            })
        except Exception as e:
            self.send_json({"error": str(e)}, status=500)

    def handle_start_translate(self, body):
        try:
            if not isinstance(body, dict):
                raise ValueError("Yêu cầu không hợp lệ")
            values = body.get("videos", [body.get("video")])
            if not isinstance(values, list):
                raise ValueError("Danh sách video không hợp lệ")
            videos = [{"path": str(self.source_video(value, body.get("folder")))} for value in values]
            output = body.get("output") or "outputs"
            if not isinstance(output, str):
                raise ValueError("Thư mục đầu ra không hợp lệ")
            with runner.lock:
                if runner.status == "running":
                    raise ValueError("Một hàng đợi đang chạy hoặc đang dừng")
                if body.get("mode", "srt") == "srt" and body.get("live_ocr") is None:
                    mark_subtitled(videos, (ROOT / (output.strip() or "outputs")).resolve(), body.get("target", "Vietnamese"), body.get("source_language", "zh"))
                    if any(video["subtitled"] for video in videos):
                        raise ValueError("Danh sách có video đã có phụ đề cho ngôn ngữ này. Hãy làm mới danh sách.")
                runner.start(body)
            self.send_json({"ok": True})
        except (ValueError, OSError) as error:
            self.send_json({"error": str(error)}, status=400)

    def handle_stop_translate(self):
        runner.stop()
        self.send_json({"ok": True})

    def handle_reset_process_status(self):
        runner.stop()
        self.send_json({"ok": True})

    def handle_sync_preview(self, body):
        video = body.get("video")
        output = body.get("output", "outputs")
        if video and os.path.exists(video):
            update_preview_script(video, output)
            self.send_json({"ok": True, "message": "Đã cập nhật preview.sh thành công"})
        else:
            self.send_json({"error": "Video không hợp lệ"}, status=400)

    def handle_sse_logs(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()

        q = runner.subscribe()
        try:
            # First send current status
            self.wfile.write(f"data: {json.dumps(runner.snapshot())}\n\n".encode("utf-8"))
            self.wfile.flush()

            while True:
                try:
                    item = q.get(timeout=20.0)
                    line = f"data: {json.dumps(item, ensure_ascii=False)}\n\n".encode("utf-8")
                    self.wfile.write(line)
                    self.wfile.flush()
                except queue.Empty:
                    # Keep-alive heartbeat
                    self.wfile.write(b": heartbeat\n\n")
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            runner.unsubscribe(q)
