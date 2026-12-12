"""Keep one Apple Vision worker alive for the duration of a subtitle scan."""

import base64
import json
import shutil
import subprocess
import sys
from contextlib import contextmanager, suppress
from pathlib import Path


@contextmanager
def vision_ocr():
    import cv2

    swift = shutil.which('swift')
    if sys.platform != 'darwin' or not swift or subprocess.run(
        ['xcode-select', '-p'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    ).returncode:
        raise RuntimeError('Apple Vision cần macOS và Swift (Xcode hoặc Command Line Tools).')

    script = Path(__file__).with_name('vision_ocr.swift')
    process = subprocess.Popen(
        [swift, str(script)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
    )
    try:
        if process.stdout.readline().strip() != b'ready':
            raise RuntimeError('Không khởi động được Apple Vision. Hãy kiểm tra Swift và hỗ trợ tiếng Trung.')

        def recognize(crop):
            ok, encoded = cv2.imencode('.png', crop, [cv2.IMWRITE_PNG_COMPRESSION, 1])
            if not ok:
                raise RuntimeError('Không tạo được ảnh cho Apple Vision.')
            try:
                process.stdin.write(base64.b64encode(encoded) + b'\n')
                process.stdin.flush()
                rows = json.loads(process.stdout.readline())
            except (BrokenPipeError, ValueError) as error:
                raise RuntimeError('Apple Vision không trả kết quả nhận dạng.') from error
            return [(row['box'], row['text'], row['confidence']) for row in rows], None

        yield recognize
    finally:
        with suppress(BrokenPipeError):
            process.stdin.close()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        process.stdout.close()
