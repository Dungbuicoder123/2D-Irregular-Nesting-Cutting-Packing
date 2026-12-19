# Hướng dẫn cài đặt & chạy Web 2D Irregular Nesting trên XAMPP (100% Offline)

Ứng dụng Web PHP/MySQL bọc quanh 4 module lõi Python (`hackathon_2d_nesting.py`, `nest_common.py`, `nest_nfp.py`, `nest_solver.py`) mà **không làm thay đổi hay ảnh hưởng đến khả năng chạy CLI độc lập** của lõi nộp thi.

---

## Cấu trúc thư mục `nesting_2d/`

```text
nesting_2d/
├── schema.sql                # Script tạo DB nesting_2d_db (2 bảng datasets, runs)
├── config.php                # Cấu hình MySQL, PYTHON_BIN, PYTHON_CORE_DIR
├── db.php                    # Kết nối PDO MySQL (utf8mb4)
├── index.php                 # Trang chính: Upload input.json & Chạy xếp hình
├── view_run.php              # Xem kết quả: 5 KPI, SVG tương tác, bảng set_id, log
├── check_output.php          # Kiểm định output.json có sẵn & dựng SVG
├── history.php               # Lịch sử chạy, lọc, so sánh song song, xóa, xuất CSV
├── download.php              # Tải nhanh output.json / layout.svg
├── test_integration.php      # Script kiểm thử PHP <-> Python <-> MySQL
├── includes/
│   ├── header.php            # Khung giao diện đầu trang
│   ├── footer.php            # Khung giao diện chân trang
│   ├── nesting_bridge.php    # Cầu nối proc_open() gọi Python & dựng SVG tương tác
│   └── check_helper.py       # Script cầu nối đọc nest_common.py (không sửa lõi)
├── assets/
│   ├── style.css             # CSS thuần 100% offline
│   └── viewer.js             # JS thuần: Zoom 50%–300%, Tooltip, tô màu live, lọc set_id
└── tmp/                      # Tự động tạo để lưu file tạm khi PHP gọi Python
```

---

## Các bước triển khai trên XAMPP

### Bước 1: Đưa thư mục web vào `htdocs` của XAMPP
Copy thư mục `D:\cut\nesting_2d` vào `C:\xampp\htdocs\nesting_2d`:
```powershell
Copy-Item -Path "D:\cut\nesting_2d" -Destination "C:\xampp\htdocs\nesting_2d" -Recurse -Force
```
*(Hoặc tạo symlink nếu bạn muốn chỉnh sửa trực tiếp tại `D:\cut\nesting_2d`)*.

### Bước 2: Khởi động Apache & MySQL
Mở **XAMPP Control Panel** → bấm **Start** cho cả **Apache** và **MySQL**.

### Bước 3: Import cơ sở dữ liệu trong phpMyAdmin
1. Mở trình duyệt truy cập: `http://localhost/phpmyadmin/`
2. Chọn tab **Import** (Nhập) ở thanh menu trên cùng.
3. Chọn tệp `schema.sql` trong thư mục `nesting_2d/`.
4. Bấm **Import / Thực hiện**. Database `nesting_2d_db` (mã `utf8mb4`) cùng 2 bảng `datasets` và `runs` sẽ được tạo tự động.

### Bước 4: Kiểm tra cấu hình `config.php`
Mở `C:\xampp\htdocs\nesting_2d\config.php` và đảm bảo các hằng số đúng với máy bạn:
- `DB_HOST`, `DB_USER`, `DB_PASS`: mặc định XAMPP là `127.0.0.1`, `root`, mật khẩu rỗng `""`.
- `PYTHON_BIN`: mặc định đã đặt sẵn `D:\Python314\python.exe` (Python có cài `numpy` và `shapely`).
- `PYTHON_CORE_DIR`: mặc định đã đặt sẵn `D:\cut` (nơi chứa 4 file `.py` lõi).

### Bước 5: Chạy kiểm thử tích hợp (tuỳ chọn)
Chạy lệnh sau trong PowerShell để xác nhận PHP + Python + MySQL thông suốt:
```powershell
C:\xampp\php\php.exe C:\xampp\htdocs\nesting_2d\test_integration.php
```

### Bước 6: Mở ứng dụng trên trình duyệt
Truy cập: **`http://localhost/nesting_2d/`**
- Vào **Nạp & Chạy**: upload bất kỳ file nào từ `D:\cut\train\set_000000.json` hoặc `D:\cut\edge_tests\`, chọn `time_limit` (10–115s), bấm **Chạy xếp hình**.
- Vào **Kiểm tra Output**: upload `output.json` (ví dụ trong `D:\cut\bench_svg\`) để kiểm định và trực quan hóa SVG ngay.
- Vào **Lịch sử & So sánh**: lọc, mở lại SVG tức thì, tick chọn >= 2 lần chạy để so sánh `n / WA / thời gian`, hoặc xuất `.csv`.
