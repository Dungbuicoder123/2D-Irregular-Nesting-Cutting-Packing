<?php
/**
 * test_integration.php - Script kiểm thử tích hợp PHP <-> Python <-> MySQL (chạy qua CLI hoặc trình duyệt).
 *
 * Cách chạy CLI:
 *   C:\xampp\php\php.exe test_integration.php
 */

require_once __DIR__ . '/config.php';
require_once __DIR__ . '/includes/nesting_bridge.php';

$isCli = (PHP_SAPI === 'cli');
if (!$isCli) {
    header('Content-Type: text/plain; charset=utf-8');
}

function out(string $msg): void {
    echo $msg . "\n";
}

out("=== KIỂM THỬ TÍCH HỢP WEB 2D IRREGULAR NESTING (PHP + PYTHON + MYSQL) ===");
out("PHP Version     : " . PHP_VERSION);
out("PYTHON_BIN      : " . PYTHON_BIN);
out("PYTHON_CORE_DIR : " . PYTHON_CORE_DIR);

// 1. Kiểm tra file lõi Python
$coreFiles = ['hackathon_2d_nesting.py', 'nest_common.py', 'nest_nfp.py', 'nest_solver.py'];
$coreOk = is_file(PYTHON_BIN);
if (!$coreOk) {
    out("[FAIL] Không tìm thấy PYTHON_BIN tại: " . PYTHON_BIN);
} else {
    out("[PASS] Tìm thấy PYTHON_BIN.");
}
foreach ($coreFiles as $f) {
    $p = PYTHON_CORE_DIR . DIRECTORY_SEPARATOR . $f;
    if (is_file($p)) {
        out("[PASS] Tìm thấy lõi: $f");
    } else {
        out("[FAIL] Thiếu lõi Python: $p");
        $coreOk = false;
    }
}

// 2. Chọn file JSON mẫu để kiểm thử luồng PHP -> Python
$samplePath = PYTHON_CORE_DIR . DIRECTORY_SEPARATOR . 'train' . DIRECTORY_SEPARATOR . 'set_000000.json';
if (is_file($samplePath)) {
    $sampleJson = (string)file_get_contents($samplePath);
    $sampleName = 'set_000000.json';
} else {
    $sampleJson = json_encode([
        'L' => 6000,
        'W' => 1500,
        'pieces' => [
            ['id' => 'R1', 'quantity' => 2, 'vertices' => [[0, 0], [300, 0], [300, 200], [0, 200]]],
            ['id' => 'C1', 'quantity' => 1, 'radius' => 60],
        ],
    ]);
    $sampleName = 'inline_sample.json';
}

out("\n--- Bước 1: Kiểm thử inspect_input_json ($sampleName) ---");
$info = inspect_input_json($sampleJson);
if (empty($info['ok'])) {
    out("[FAIL] inspect_input_json lỗi: " . ($info['error'] ?? 'unknown'));
    exit(1);
}
out(sprintf(
    "[PASS] L=%.0f, W=%.0f, types=%d, pieces/set=%d, set_area=%.2f mm2, max_n=%d",
    $info['L'], $info['W'], $info['num_types'], $info['total_pieces_per_set'], $info['set_area'], $info['max_n']
));

out("\n--- Bước 2: Kiểm thử PHP gọi hackathon_2d_nesting.py solve (time=5s, workers=2) ---");
$solveRes = execute_nesting_solve($sampleJson, 5, 'piece_id', 2);
out(sprintf(
    "[%s] n=%d/%d | WA=%.2f mm2 | Util=%.2f%% | Time=%.2fs | Checker=%s (%s) | SVG=%d bytes",
    $solveRes['checker_status'],
    $solveRes['n_sets'],
    $info['max_n'],
    $solveRes['wa_area'],
    $solveRes['util_pct'],
    $solveRes['elapsed_sec'],
    $solveRes['checker_status'],
    $solveRes['checker_msg'],
    strlen($solveRes['svg_content'])
));

out("\n--- Bước 3: Kiểm thử check_only (kể cả test phát hiện mảnh vi phạm tô viền đỏ) ---");
$chkRes = execute_nesting_check_only($sampleJson, $solveRes['output_json'], 'set_id');
out(sprintf(
    "[%s] check_only: n=%d | WA=%.2f | Checker=%s | Violations=%d",
    $chkRes['checker_status'],
    $chkRes['n_sets'],
    $chkRes['wa_area'],
    $chkRes['checker_status'],
    count($chkRes['violations'] ?? [])
));

out("\n--- Bước 4: Kiểm thử kết nối MySQL & ghi/đọc bảng datasets + runs ---");
try {
    $dsn = sprintf('mysql:host=%s;port=%d;dbname=%s;charset=utf8mb4', DB_HOST, DB_PORT, DB_NAME);
    $pdo = new PDO($dsn, DB_USER, DB_PASS, [
        PDO::ATTR_ERRMODE            => PDO::ERRMODE_EXCEPTION,
        PDO::ATTR_DEFAULT_FETCH_MODE => PDO::FETCH_ASSOC,
    ]);
    out("[PASS] Kết nối MySQL thành công tới database `" . DB_NAME . "`.");

    $tables = $pdo->query("SHOW TABLES")->fetchAll(PDO::FETCH_COLUMN);
    if (!in_array('datasets', $tables, true) || !in_array('runs', $tables, true)) {
        out("[WARN] Thiếu bảng `datasets` hoặc `runs`. Hãy import file schema.sql trong phpMyAdmin.");
    } else {
        out("[PASS] Đã xác nhận đủ 2 bảng `datasets` và `runs`.");
        $pdo->beginTransaction();
        $stmtDs = $pdo->prepare(
            'INSERT INTO datasets (name, L, W, num_types, total_pieces_per_set, set_area, max_n, input_json)
             VALUES (:name, :L, :W, :nt, :tp, :sa, :mn, :ij)'
        );
        $stmtDs->execute([
            ':name' => '[TEST] ' . $sampleName,
            ':L'    => $info['L'],
            ':W'    => $info['W'],
            ':nt'   => $info['num_types'],
            ':tp'   => $info['total_pieces_per_set'],
            ':sa'   => $info['set_area'],
            ':mn'   => $info['max_n'],
            ':ij'   => $sampleJson,
        ]);
        $dsId = (int)$pdo->lastInsertId();

        $stmtRun = $pdo->prepare(
            'INSERT INTO runs (dataset_id, mode, time_limit, color_mode, n_sets, wa_area, util_pct,
                               elapsed_sec, checker_status, checker_msg, output_json, svg_content, terminal_log)
             VALUES (:did, :m, :tl, :cm, :ns, :wa, :ut, :el, :cs, :cmsg, :oj, :svg, :log)'
        );
        $stmtRun->execute([
            ':did'  => $dsId,
            ':m'    => $solveRes['mode'],
            ':tl'   => $solveRes['time_limit'],
            ':cm'   => $solveRes['color_mode'],
            ':ns'   => $solveRes['n_sets'],
            ':wa'   => $solveRes['wa_area'],
            ':ut'   => $solveRes['util_pct'],
            ':el'   => $solveRes['elapsed_sec'],
            ':cs'   => $solveRes['checker_status'],
            ':cmsg' => $solveRes['checker_msg'],
            ':oj'   => $solveRes['output_json'],
            ':svg'  => $solveRes['svg_content'],
            ':log'  => $solveRes['terminal_log'],
        ]);
        $runId = (int)$pdo->lastInsertId();
        $pdo->rollBack(); // Tự dọn dữ liệu test để không làm rác DB
        out("[PASS] Ghi thử vào bảng `datasets` (#$dsId) và `runs` (#$runId) thành công (đã rollback sạch).");
    }
} catch (PDOException $e) {
    out("[WARN] Chưa kết nối được MySQL (hãy bật MySQL trong XAMPP và import schema.sql): " . $e->getMessage());
}

out("\n=== HOÀN TẤT KIỂM THỬ ===");
