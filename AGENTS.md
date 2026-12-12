# Video Translate Super

## Phạm vi và bản đồ mã nguồn

Dự án Python dịch phụ đề video Trung → Việt, có CLI và Web UI tĩnh dùng HTML, CSS và JavaScript. Chạy ứng dụng không cần Node. Chạy các lệnh bên dưới từ thư mục chứa file này.

- `ui.sh` → `web_ui.py`: HTTP server đa luồng trên `127.0.0.1`, phục vụ `web/`, video/frame, OCR test và SSE log.
- Sửa trực tiếp web/index.html, CSS và JS trong web/. Giữ thứ tự script defer rồi chạy `node --test tests/*.cjs`. Giữ canvas, localStorage, timeline, thao tác bàn phím và luồng chọn nguồn.
- `web_media.py` xử lý video, OCR thử và SSE. `subtitle_analysis.py` xử lý khung hình, vùng quét và thời gian câu.
- `web_runner.py`: `build_jobs` chuẩn hóa đầu vào và lệnh CLI. `RunnerState` quản lý hàng đợi, hủy nhóm tiến trình và nối video đích với phiên `/api/live_ocr`.
- `live_ocr.py`: quản lý checkpoint quét trực tiếp, quy tắc từ khóa, worker dịch và ghi SRT. `recognition.py` phát từng câu sau khi chốt timing qua `on_cue`.
- `translate.sh` → `translate.py`: khám phá MP4, fingerprint SHA-256, thư mục tương đối, khóa output và dấu hoàn tất; gọi `engine.py` với working directory riêng cho mỗi video.
- `engine.py`: đọc/ghi SRT, Whisper/RapidOCR, timing, Gemini retry/fallback và ffmpeg softsub/burn. Có CLI riêng nhận cả SRT, nhưng CLI batch chỉ khám phá MP4.
- `cr_region.py`: tiện ích Tkinter/Tesseract chọn vùng màn hình, tách biệt với RapidOCR của Web UI.
- `README.md`: cách cài đặt, sử dụng, định dạng kết quả và kiểm thử.

## Môi trường và lệnh

Dùng Python theo `pyproject.toml`, dependencies theo `uv.lock`; không thêm môi trường `venv` mới. PyAV đang bị chặn ở `av<19` vì tương thích faster-whisper, cần kiểm tra tương thích trước khi nới giới hạn.

```sh
./ui.sh                         # Tự chọn cổng từ 7860, mở trình duyệt
./ui.sh --no-browser --port 7867  # Chạy Web UI để kiểm tra chủ động
./translate.sh --input /đường-dẫn/video --list  # Chỉ liệt kê đầu vào, không tải model/gọi API
uv run python -m unittest -v     # Bộ kiểm thử offline
node --check web/events.js          # Kiểm tra cú pháp JavaScript nếu có Node
```

Các script `ui.sh` và `translate.sh` tự chuyển về thư mục dự án, ưu tiên ffmpeg-full tại Homebrew khi có. Chế độ burn cần filter `subtitles`/libass; ffmpeg và ffprobe phải có trong PATH. `.env` được nạp từ gốc dự án; không in hay đưa khóa Gemini vào tài liệu/log/test fixture. Đối chiếu `GEMINI_MODEL`, `GEMINI_FALLBACK_MODELS`, `WHISPER_MODEL` trong source khi thay đổi cấu hình; tên mặc định trong mã không chứng minh model còn khả dụng trên dịch vụ.

## Các bất biến cần giữ

### Nguồn, output và cache

- Giữ nguyên video gốc; output phải nằm ngoài thư mục nguồn. Không coi `.part` là MP4 đã tải xong; danh sách Web UI loại video `.vi.burned.mp4` và `.vi.softsub.mp4` đã xuất.
- `translate.py` tạo thư mục công việc `<output>/<đường-dẫn-video-bỏ-đuôi>/`; engine ghi vào `outputs/` bên trong thư mục đó. Không đổi working directory hoặc cách ghép đường dẫn mà bỏ qua cache hiện có.
- `source.json` chứa fingerprint/cấu hình. Khi nguồn đổi SHA-256, chuyển artifact, checkpoint và dấu hoàn tất của video cũ vào `.archive/`; đổi model/OCR giữ SRT đã lưu. Với phiên OCR trực tiếp đã có checkpoint, đổi vùng quét sẽ quét lại và dùng lại bản dịch của câu nguồn trùng chữ và timing. Giữ phạm vi xóa trong cache của video.
- Chỉ bỏ qua công việc khi dấu hoàn tất và file kết quả không rỗng cùng tồn tại. `srt_burn` dùng đầu ra `.vi.burned.mp4` và dấu `burn.done`; `srt.done` có thể tồn tại trước khi burn hoàn tất.
- Engine dùng lại `.vi.srt` không rỗng. Khi thay vùng OCR hoặc quy tắc nguồn trong phiên trực tiếp, các câu thay đổi có thể cần dịch lại. `.zh.srt` chỉ là transcript nguồn. Giữ ghi bản dịch qua `.srt.tmp` rồi replace sau khi đủ câu; không công bố bản dịch dở dang.
- Giữ khóa `fcntl.flock` trên `.translate.lock`; không thay bằng kiểm tra file tồn tại. Luồng batch và hủy nhóm tiến trình hiện phụ thuộc API POSIX.

### Hàng đợi và giao diện

- Web UI gửi `videos`; backend còn nhận trường `video` cho một nguồn. Các chế độ hợp lệ là `srt`, `soft`, `burn`, `srt_burn`.
- Mỗi video hoàn tất SRT và bước xuất đã chọn trước khi video kế tiếp bắt đầu. Mã thoát khác 0 đánh dấu video lỗi rồi tiếp tục; trạng thái tổng phải phản ánh lỗi.
- Chụp output và chế độ khi bắt đầu hàng đợi. Vùng OCR và prompt theo từng video, quy tắc từ khóa áp dụng chung cho lượt chạy. Nếu không có video đánh dấu, chạy video đang xem.
- Với nhiều video, `build_jobs` giữ phần thư mục tương đối từ cha chung; với một video, output giữ cách lưu cũ. Thay nhóm nguồn có thể đổi vị trí cache; giữ preview đường dẫn trong JS khớp backend.
- Khóa trạng thái phải ngăn chạy trùng và khởi động video mới sau yêu cầu dừng. Dừng cả nhóm tiến trình để bao gồm engine/ffmpeg; không chỉ diệt tiến trình CLI cha.
- Trạng thái/log của hàng đợi nằm trong bộ nhớ server. SSE và `/api/status` dùng cùng snapshot. `/api/live_ocr` đọc dữ liệu câu riêng theo video, ngôn ngữ đích và thư mục đầu ra. Khi sửa giao thức, cập nhật cả Python và JS.
- Giữ thứ tự crop `ymin,ymax,xmin,xmax`; UI lưu tỉ lệ, `parse_crop_box` còn nhận pixel. Giữ các khóa `vts_*` tương thích khi sửa lưu cài đặt.

### OCR và dịch trực tiếp

- Luồng Web UI ở chế độ Chỉ OCR truyền `--live-ocr` qua `translate.py` tới `engine.py`. Lượt quét chính đọc khung theo thứ tự, chạy bộ OCR đã chọn trên vùng cắt và dùng lại kết quả khi mặt nạ nét trắng giống hệt. Tinh chỉnh timing quanh điểm đổi câu bằng bộ đọc riêng. Crop `exclude` che các phần giao với vùng OCR.
- Chế độ Chỉ OCR chọn RapidOCR hoặc Apple Vision qua `ocr_regions.backend`; thiếu trường này dùng RapidOCR. Vision chạy một worker Swift cho mỗi lượt quét, cần macOS và Swift, và trả về cùng định dạng hộp chữ để dùng chung bộ lọc và ghép timing. Test OCR dùng cùng bộ nhận dạng và vùng loại trừ.
- Dùng ID câu ổn định trong phiên để nối chữ OCR, bản dịch và thao tác sửa/xóa. Quy tắc từ khóa khớp chuỗi có phân biệt hoa thường, chạy trước khi gửi chữ gốc hoặc sau khi nhận bản dịch tùy phạm vi. Hành động xóa loại cả mục khỏi bảng, timeline và SRT đích. Bản ghi nguồn `.zh.srt` là transcript OCR thô để dùng lại khi đổi quy tắc. Chỉnh sửa thủ công lưu trong checkpoint và SRT đích.
- Giữ prompt và schema phản hồi cố định theo lượt video. Mỗi nhóm mang ID, câu mới và ngữ cảnh giới hạn. Worker dịch chạy đồng thời với OCR nhưng xử lý nhóm theo thứ tự. Khi tiếp tục với nguồn và cấu hình tương ứng, dùng lại câu đã dịch và chỉ gửi câu còn thiếu.
- Checkpoint `.live-<mã-ngôn-ngữ>.json` nằm trong thư mục công việc của video. Ghi qua file tạm dưới khóa riêng của checkpoint. API chỉ cho sửa câu đã dịch, kiểm tra token lượt chạy và bỏ qua kết quả AI về muộn cho câu đã xóa. Khi đang ghi SRT hoặc xuất video, khóa thao tác ghi. Sau lượt chạy, lấy khóa đầu ra và kiểm tra phiên bản SRT trước khi sửa, đồng thời bỏ dấu xuất MP4 nếu SRT đổi.
- Prompt theo video và quy tắc từ khóa lưu ở `localStorage`. Cấu hình thay đổi áp dụng khi bắt đầu lượt mới. Giữ riêng dữ liệu checkpoint theo ngôn ngữ đích.

## Kiểm tra theo phần thay đổi

- `test_translate.py`: khám phá video, cache, nguồn đổi và dùng lại kết quả.
- `test_engine.py`: timing/crop, dùng lại SRT ở các chế độ và ghi bản dịch khi bị gián đoạn.
- `test_fallback.py`: phản hồi Gemini giả lập, retry/fallback, bổ sung đúng các ID thiếu. Không thay test offline bằng gọi API thật.
- `test_live_ocr.py`: quét và dịch đồng thời, khóa sửa câu chưa dịch, xóa, thay thế, ghi SRT và thử lại riêng ID thiếu.
- `test_web_runner.py`: tạo lệnh/đường dẫn, chạy tuần tự, lỗi từng video, chặn chạy trùng và dừng hàng đợi.
- Sửa UI cần kiểm tra bằng trình duyệt ở desktop/mobile: chọn nhiều nguồn → gửi đúng payload → tiến độ/SSE → dừng; kiểm tra canvas crop và preview đường dẫn nếu bị ảnh hưởng. Phân biệt kiểm tra với phản hồi giả lập và chạy dịch/burn thật; chạy thật có thể tải model, gọi API tính phí và ghi output.

## Ranh giới và điểm dễ nhầm

`outputs/`, `.venv/`, `venv/`, `__pycache__/` là dữ liệu sinh ra/môi trường; không chỉnh như source hay xóa cache để làm kiểm thử vượt qua. Nguồn mặc định là `videos/` trong thư mục dự án.

`preview.sh` là lệnh burn trỏ một video cụ thể và có thể được endpoint `/api/sync_preview` ghi lại; hàng đợi hiện gọi thẳng `translate.py`. Đọc script thực tế trước khi chạy, không giả định script đang trỏ tới video đang xem trên Web UI. `ocr.sh` gọi `cr_region.py` qua uv; đây là GUI Tkinter/Tesseract, cần dữ liệu ngôn ngữ `vie+eng` và không hỗ trợ `--list`. Kiểm tra cú pháp/script không chứng minh GUI, quyền chụp màn hình hay OCR trên máy đã hoạt động.
