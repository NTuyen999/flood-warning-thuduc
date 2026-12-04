# Hướng dẫn Nâng cấp ML/DL & Tài liệu Báo cáo (TP Thủ Đức)

Tài liệu này tóm tắt các nâng cấp đã triển khai cho hệ thống cảnh báo ngập TP Thủ Đức, bao gồm nguồn dữ liệu minh bạch, pipeline tái lập mô hình chấm điểm từng đoạn đường (`0–100`) và cách train model phân loại ảnh Deep Learning trên Google Colab GPU.

## 1. Minh bạch nguồn dữ liệu
- **Độ cao địa hình (`data/processed/segment_elevation.{csv,json}`):** Lấy trực tiếp từ [Open-Meteo Elevation API](https://api.open-meteo.com/v1/elevation) (Copernicus DEM GLO-90, độ phân giải ~90 m) trên 5 điểm lấy mẫu đều dọc theo mỗi đoạn đường trong 29 đoạn (`backend/db/road_segments.geojson`).
- **Thời tiết hiện tại & lịch sử (`data/processed/weather_clean.csv`):** Số liệu mô hình/lịch sử từ Open-Meteo (không phải số đo trạm thủy văn).
- **Nhãn nguy cơ ngập từng đoạn:** Xây dựng bằng quy tắc weak-supervision kết hợp danh sách các tuyến đường hay ngập tại TP Thủ Đức (tham khảo báo cáo điểm ngập: Kha Vạn Cân, Tô Ngọc Vân, Quốc lộ 13, Đỗ Xuân Hợp, Nguyễn Duy Trinh, Lương Định Của, Nguyễn Thị Định, Trần Não, Võ Văn Ngân, Đặng Văn Bi, Lê Văn Việt...) với đặc trưng cao độ DEM và cường độ mưa lịch sử. **Không ngụy tạo số đo cảm biến mực nước thực tế.**

## 2. Chạy lại Pipeline ML Chấm điểm Nguy cơ Đoạn đường
Chạy từ thư mục gốc repo bằng `.venv`:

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

## 4. Lệnh kiểm tra toàn bộ hệ thống
```powershell
# Kiểm tra Backend (mock/demo/routing/ONNX chạy ngay không cần Docker DB; test_api.py cần PostGIS)
.venv\Scripts\python.exe -m pytest backend/tests/test_demo.py backend/tests/test_features.py -v

# Kiểm tra Flutter Analyze + Unit/Widget tests
cd mobile
D:\flutter\bin\flutter.bat analyze
D:\flutter\bin\flutter.bat test
```
