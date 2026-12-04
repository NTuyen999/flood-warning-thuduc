# Hướng dẫn xử lý lỗi khi chạy Demo trên điện thoại thật (USB) & Backend

Tài liệu ghi lại các lỗi cấu hình thường gặp khi cập nhật code mới và chạy demo trên điện thoại Android qua USB.

---

## 1. App trên điện thoại không kết nối được với Backend

### Hiện tượng
- Backend trên máy tính (`http://127.0.0.1:8000/health`) vẫn trả về `200 OK`, nhưng app trên điện thoại báo lỗi không kết nối được.

### Nguyên nhân
1. **Mặc định của app trỏ vào máy ảo:** `mobile/lib/data/services/api_service.dart` dùng mặc định `http://10.0.2.2:8000` (chỉ hoạt động trên Android Emulator, không hoạt động trên điện thoại thật).
2. **Mất `adb reverse`:** Khi `adb` daemon khởi động lại hoặc rút/cắm lại cáp USB, cấu hình chuyển tiếp cổng `tcp:8000` bị mất.
3. **App lưu URL cũ trong `SharedPreferences`:** Nếu trước đó đã từng lưu một `api_url` khác trong phần Cài đặt máy chủ, app sẽ ưu tiên dùng URL đã lưu đó thay vì `API_URL` lúc build.

### Cách xử lý
1. Bật chuyển tiếp cổng từ điện thoại về máy tính qua USB:
   ```powershell
   adb reverse tcp:8000 tcp:8000
   adb reverse --list
   ```
   *(Phải thấy dòng `UsbFfs tcp:8000 tcp:8000`)*
2. Khi build/cài APK cho điện thoại thật (ARM64), truyền `API_URL=http://127.0.0.1:8000`:
   ```powershell
   cd mobile
   flutter build apk --release --target-platform android-arm64 --dart-define=API_URL=http://127.0.0.1:8000
   adb install -r build\app\outputs\flutter-apk\app-release.apk
   ```
3. Nếu vẫn không nối được do lưu URL cũ:
   - Mở **Cài đặt máy chủ** (biểu tượng trên thanh tiêu đề của app) và đổi lại thành `http://127.0.0.1:8000`.
   - Hoặc gỡ app cài lại để xóa dữ liệu cũ (`adb uninstall com.floodwarning.thuduc` rồi `adb install ...`), vì một số máy OPPO/ColorOS chặn `adb shell pm clear`.

---

## 2. Mục "Gợi ý đường đi" báo lỗi (`404 Not Found`) sau khi pull code mới

### Hiện tượng
- Bản đồ chính vẫn chạy, nhưng vào mục **Gợi ý đường đi** bị lỗi.
- Kiểm tra `http://127.0.0.1:8000/api/v1/demo/route-points` trả về `{"detail":"Not Found"}` (`404`).

### Nguyên nhân
- Tiến trình backend `uvicorn` cũ (từ trước khi `git pull`) vẫn đang chạy và giữ cổng `8000`.
- Script `run_demo.bat` kiểm tra thấy `http://127.0.0.1:8000/health` đã phản hồi nên bỏ qua bước khởi động lại API, khiến server vẫn chạy code cũ chưa có router `/api/v1/demo/*`.

### Cách xử lý
Dừng tiến trình đang chiếm cổng `8000` và khởi động lại backend:
```powershell
$pids = (Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue).OwningProcess | Select-Object -Unique
if ($pids) { Stop-Process -Id $pids -Force }

.venv\Scripts\python.exe -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000
```

---

## 3. Backend lỗi `PoolTimeout` hoặc Docker không kết nối được

### Hiện tượng
- `docker compose up -d --wait db` báo: `failed to connect to the docker API at npipe:////./pipe/dockerDesktopLinuxEngine`.
- Hoặc `uvicorn` báo: `psycopg_pool.PoolTimeout: pool initialization incomplete after 20 sec`.

### Nguyên nhân
- **Docker Desktop** chưa được bật (hoặc `com.docker.service` đang dừng), nên container PostgreSQL/PostGIS (`db`) chưa chạy.

### Cách xử lý
1. Mở **Docker Desktop** thủ công trên Windows và đợi đến khi trạng thái báo **Engine running**.
2. Khởi động database và chờ healthy:
   ```powershell
   docker compose up -d --wait db
   ```
3. Sau đó mới chạy lại backend `uvicorn`.
