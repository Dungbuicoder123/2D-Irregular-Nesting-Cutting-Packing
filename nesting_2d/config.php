<?php
/**
 * config.php - Cấu hình kết nối MySQL (XAMPP) và đường dẫn lõi Python 2D Nesting.
 * Chỉnh sửa các hằng số bên dưới cho phù hợp với máy chạy XAMPP của bạn.
 */

// --- Cấu hình MySQL (XAMPP mặc định: user=root, password rỗng) ---
define('DB_HOST', '127.0.0.1');
define('DB_PORT', 3306);
define('DB_NAME', 'nesting_2d_db');
define('DB_USER', 'root');
define('DB_PASS', '');

// --- Cấu hình đường dẫn Python và thư mục lõi 4 module ---
// Đường dẫn tới python.exe có cài numpy, shapely (VD: D:\Python314\python.exe hoặc C:\Python312\python.exe)
define('PYTHON_BIN', 'D:\\Python314\\python.exe');

// Thư mục chứa hackathon_2d_nesting.py, nest_common.py, nest_nfp.py, nest_solver.py
define('PYTHON_CORE_DIR', 'D:\\cut');

// Số worker mặc định khi chạy solve (khuyến nghị 2..4)
define('DEFAULT_WORKERS', 4);

// Thư mục tạm cho file input/output/svg khi PHP gọi Python
define('TMP_DIR', __DIR__ . DIRECTORY_SEPARATOR . 'tmp');

// Giới hạn thời gian PHP khi chạy tối ưu (giây) - phải lớn hơn time_limit tối đa (115s)
define('PHP_SOLVE_TIMEOUT', 180);

// Tên hiển thị ứng dụng
define('APP_TITLE', '2D Irregular Nesting — IT Hackathon 2026');
