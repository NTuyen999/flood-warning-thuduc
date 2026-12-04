# Hướng dẫn Nâng cấp ML/DL & Tài liệu Báo cáo (TP Thủ Đức)

Tài liệu này tóm tắt các nâng cấp đã triển khai cho hệ thống cảnh báo ngập TP Thủ Đức, bao gồm nguồn dữ liệu minh bạch, pipeline tái lập mô hình chấm điểm từng đoạn đường (`0–100`) và cách train model phân loại ảnh Deep Learning trên Google Colab GPU.

## 1. Minh bạch nguồn dữ liệu
- **Độ cao địa hình (`data/processed/segment_elevation.{csv,json}`):** Lấy trực tiếp từ [Open-Meteo Elevation API](https://api.open-meteo.com/v1/elevation) (Copernicus DEM GLO-90, độ phân giải ~90 m) trên 5 điểm lấy mẫu đều dọc theo mỗi đoạn đường trong 29 đoạn (`backend/db/road_segments.geojson`).
- **Thời tiết hiện tại & lịch sử (`data/processed/weather_clean.csv`):** Số liệu mô hình/lịch sử từ Open-Meteo (không phải số đo trạm thủy văn).
- **Nhãn nguy cơ ngập từng đoạn:** Xây dựng bằng quy tắc weak-supervision kết hợp danh sách các tuyến đường hay ngập tại TP Thủ Đức (tham khảo báo cáo điểm ngập: Kha Vạn Cân, Tô Ngọc Vân, Quốc lộ 13, Đỗ Xuân Hợp, Nguyễn Duy Trinh, Lương Định Của, Nguyễn Thị Định, Trần Não, Võ Văn Ngân, Đặng Văn Bi, Lê Văn Việt...) với đặc trưng cao độ DEM và cường độ mưa lịch sử. **Không ngụy tạo số đo cảm biến mực nước thực tế.**

## 2. Cách chuẩn bị & train dữ liệu thời tiết khớp với các thuật toán đã chọn

Hệ thống sử dụng 2 nhánh mô hình cây quyết định (**RandomForest**, **XGBoost**, **LightGBM**) nên **không cần chuẩn hóa `StandardScaler/MinMaxScaler`**, nhưng bắt buộc tuân thủ chống rò rỉ dữ liệu thời gian (temporal leakage) và dùng chung công thức đặc trưng giữa lúc train và lúc chạy live.

### 2.1. Nhánh dự báo mưa lớn `h1–h6` (RandomForest / XGBoost / LightGBM → chọn XGBoost)
- **Dữ liệu gốc:** Chuỗi thời gian theo giờ từ Open-Meteo Archive (`2010 → 09/2026`, `01_collect_historical.py` → `03_clean_data.py`), sắp xếp tăng dần theo `time`.
- **Tạo nhãn (`05_create_labels.py`):** 6 cột nhãn nhị phân `target_h1`…`target_h6` = `1` khi tổng mưa 3 giờ tương lai (từ `t+1` trở đi) `≥ 30 mm`.
- **30 đặc trưng đầu vào tại `<= t`** (`ml/src/features/06_feature_engineering.py`, `ml/saved_models/final/feature_list.json`):
  - Biến tức thời: `temperature_2m`, `relative_humidity_2m`, `pressure_msl`, `surface_pressure`, `cloud_cover`, `wind_speed_10m`, `wind_gusts_10m`.
  - Mưa lũy kế & độ trễ: `rain_last_1h/3h/6h/12h/24h`, `rain_lag_1h/2h/3h`.
  - Biến thiên khí tượng: `humidity/pressure/wind_speed` với `lag_1h`, `change_1h`, `mean_3h`.
  - Mã hóa chu kỳ: `wind_direction_sin/cos`, `hour_sin/cos`, `month_sin/cos`, `rainy_season`.
  - Tuyệt đối không đưa `target_h*` hay `observed_rain_h*` vào đầu vào; lúc live tái sử dụng cùng logic qua `ml/src/features/18_build_live_features.py`.
- **Chia tập & xử lý lệch lớp (`07_split_data.py`, `09_train_models.py`, `10`–`16`):**
  - Không chia ngẫu nhiên; chia theo thời gian: **Train `<= 2023`**, **Validation `2024–2025`**, **Test `2026`** (Temporal CV có loại bỏ khoảng nhãn chồng lấn).
  - Xử lý mất cân bằng lớp bằng `scale_pos_weight`, chọn ngưỡng tối ưu trên Validation (không mặc định `0.5`), hiệu chỉnh xác suất (`13_calibrate_probabilities.py`), đánh giá **PR-AUC, F1, ROC-AUC, Brier Score** và giải thích **SHAP**.
- **Thứ tự chạy lại khi cập nhật dữ liệu thời tiết mới:** `01` → `03` → `05` → `06` → `07` → `09` → `12` → `13` → `14` → `15` → `16` trong `ml/src/`.

### 2.2. Nhánh chấm điểm nguy cơ 29 đoạn đường `0–100` (RandomForest vs XGBoost)
- **Lọc phân tầng dữ liệu thời tiết (`build_weather_regimes` trong `21_train_segment_risk_model.py`):** Từ `data/processed/weather_clean.csv`, tính `rain_1h`, `rain_3h`, `rain_6h`, `rain_24h`; giữ toàn bộ giờ mưa đáng kể (`rain_3h >= 3.0 mm`) + lấy mẫu cân bằng `1,500` giờ mưa nhẹ và `1,500` giờ khô ráo.
- **Ghép bảng `đoạn đường × giờ` (`426,271` mẫu) với 14 đặc trưng (`FEATURE_COLS`):**
  - **7 đặc trưng địa hình & điểm ngập:** `elev_min_m`, `elev_mean_m`, `elev_std_m`, `elev_range_m`, `slope_pct`, `low_lying_score`, `known_hotspot_tier`.
  - **7 đặc trưng thời tiết:** `rain_1h`, `rain_3h`, `rain_6h`, `rain_24h`, `relative_humidity_2m`, `pressure_msl`, `rainy_season`.
- **Chạy lại từ thư mục gốc repo bằng `.venv`:**

```powershell
# Bước 1: Thu thập & cache cao độ 29 đoạn đường từ Open-Meteo Elevation API
.venv\Scripts\python.exe ml\src\features\20_collect_segment_elevation.py

# Bước 2: Huấn luyện so sánh RandomForest vs XGBoost & xuất biểu đồ/metrics
.venv\Scripts\python.exe ml\src\models\21_train_segment_risk_model.py
```

Kết quả đầu ra phục vụ báo cáo:
- Model bundle: `ml/saved_models/segment_risk_model.joblib`
- Bảng so sánh metrics: `ml/outputs/metrics/segment_risk_model_comparison.csv`
- Bảng xếp hạng 29 đoạn đường theo kịch bản mưa: `ml/outputs/metrics/segment_terrain_risk_summary.csv`
- Biểu đồ TreeSHAP Feature Importance: `ml/outputs/figures/segment_risk_feature_importance.png`
- Biểu đồ ROC & Precision-Recall: `ml/outputs/figures/segment_risk_roc_pr.png`

### Tóm tắt kết quả thực nghiệm (426,271 mẫu đoạn đường × giờ)
Chia theo thời gian tránh rò rỉ dữ liệu: **Train** (`<= 2023`), **Val** (`2024`), **Test** (`2025–2026`).

| Tập đánh giá | Model | ROC-AUC | PR-AUC | F1 | Brier Score | MAE (0–100) | RMSE (0–100) | R² (0–100) |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| Validation 2024 | RandomForest | 0.9545 | 0.6777 | 0.4798 | 0.1022 | 0.66 | 0.98 | 0.9961 |
| Validation 2024 | **XGBoost** | **0.9561** | **0.6869** | **0.5700** | **0.0398** | **0.27** | **0.41** | **0.9993** |
| Test 2025–2026 | RandomForest | 0.9570 | 0.6769 | 0.4506 | 0.1005 | 0.75 | 1.14 | 0.9946 |
| Test 2025–2026 | **XGBoost** | **0.9579** | **0.6865** | **0.5758** | **0.0356** | **0.27** | **0.45** | **0.9991** |

Ví dụ điểm nguy cơ phân hóa trên các đoạn đường (kịch bản mưa vừa 15 mm/3h vs mưa lớn 35 mm/3h):
- `SEG29` Quốc lộ 13 (đoạn 2, `elev_min = 3.0 m`): **65.8 / 97.4**
- `SEG01` Kha Vạn Cân (đoạn 1, `elev_min = 4.0 m`): **62.3 / 97.2**
- `SEG05` Tô Ngọc Vân (đoạn 1, `elev_min = 8.0 m`): **49.9 / 93.5**
- `SEG03` Võ Văn Ngân (`elev_min = 15.0 m`): **17.7 / 64.7**
- `SEG12` Phạm Văn Đồng (đoạn 2, `elev_min = 21.0 m`): **7.6 / 44.5**

## 3. Huấn luyện Deep Learning Phân loại Ảnh trên Google Colab & Gắn `flood_cls.onnx`
1. Chuẩn bị thư mục ảnh 3 lớp `none/`, `light/`, `heavy/` trên Google Drive (`/content/drive/MyDrive/flood_dataset/`) hoặc nén file `.zip`.
2. Mở file `ml/notebooks/train_flood_image_dl.ipynb` trên [Google Colab](https://colab.research.google.com/) (bật Runtime GPU T4).
3. Chạy tuần tự toàn bộ các cell: notebook tự train và so sánh **MobileNetV3-Small** vs **ResNet18**, vẽ đường cong Train/Val Loss & Accuracy, Confusion Matrix 3 lớp, Grad-CAM, và export file `flood_cls.onnx` + `flood_cls.labels.json`.
4. Tải 2 file về đặt vào thư mục:
   - `ml/saved_models/flood_cls.onnx`
   - `ml/saved_models/flood_cls.labels.json`
5. Khởi động lại backend FastAPI: endpoint `POST /api/v1/uploads/analyze` và `POST /api/v1/uploads` sẽ tự động nạp ONNX Runtime trên CPU để phân tích ảnh người dùng gửi từ app Flutter (`mode: "onnx"`). Nếu chưa đặt file `.onnx`, backend tự chạy ở chế độ dự phòng an toàn (`mode: "model_missing"`, không làm lỗi thao tác gửi báo cáo).

## 4. Chế độ Offline Demo, Định tuyến Ngoại tuyến & Tab Thời tiết (Mobile/Backend)
- **Cache dữ liệu & Seed tĩnh sẵn trong APK:**
  - `mobile/assets/offline_seed.json` (khai báo trong `mobile/pubspec.yaml`) đóng gói sẵn snapshot 29 đoạn đường Thủ Đức, thời tiết, báo cáo và mô phỏng để cài mới vẫn mở demo được khi chưa nối máy chủ.
  - `mobile/lib/data/services/api_service.dart` tự lưu JSON phản hồi vào `SharedPreferences` khi có backend và tự đọc cache kèm banner ngoại tuyến (`mobile/lib/main.dart`) khi tắt database/server.
- **Định tuyến Dijkstra ngoại tuyến trên Flutter:** `mobile/lib/core/offline_routing.dart` xây đồ thị từ 29 đoạn đường đã cache/seed để tìm tuyến an toàn giữa **2 điểm bất kỳ** ngay cả khi offline.
- **Tab Thời tiết & Card tương tác:**
  - `mobile/lib/features/weather/uiverse_weather_card.dart` (chuyển thể từ Uiverse.io `Praashoo7/old-dingo-81`, MIT License) hiển thị nhiệt độ, địa điểm, Độ ẩm, Gió, Lượng mưa, Real Feel, Áp suất và trạng thái thời tiết.
  - `mobile/lib/features/weather/weather_screen.dart` thêm tab **Thời tiết** hỗ trợ **Chọn địa điểm** tại Thủ Đức, bật/tắt **Dùng vị trí hiện tại (GPS)** (mặc định GPS hoặc vị trí lưu gần nhất) và **Chia sẻ vị trí & thời tiết**.
  - Backend `GET /api/v1/weather/current` (`backend/app/main.py`) hỗ trợ thêm query tùy chọn `lat`, `lon`, `location_name` để lấy thời tiết Open-Meteo theo tọa độ chọn (fallback an toàn về `weather_hourly`).

## 5. Lệnh kiểm tra toàn bộ hệ thống
```powershell
# Kiểm tra Backend (mock/demo/routing/ONNX/weather chạy ngay không cần Docker DB: 14 passed; test_api.py cần PostGIS)
.venv\Scripts\python.exe -m pytest backend/tests/test_demo.py backend/tests/test_features.py -v

# Kiểm tra Flutter Analyze (No issues found!) + Unit/Widget tests (47/47 passed)
cd mobile
D:\flutter\bin\flutter.bat analyze
D:\flutter\bin\flutter.bat test
```
