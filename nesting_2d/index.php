<?php
/**
 * index.php - Trang chính: Nạp dữ liệu input.json (lưu MySQL) & Chạy tối ưu xếp hình 2D Nesting.
 */
require_once __DIR__ . '/db.php';
require_once __DIR__ . '/includes/nesting_bridge.php';

$pdo = get_db();
$errorMsg = '';
$successMsg = '';
$selectedDatasetId = isset($_GET['dataset_id']) ? (int)$_GET['dataset_id'] : 0;

if ($_SERVER['REQUEST_METHOD'] === 'POST') {
    $action = $_POST['action'] ?? '';

    // --- 1) Upload file input.json mới vào bảng datasets ---
    if ($action === 'upload_dataset') {
        if (!isset($_FILES['input_file']) || $_FILES['input_file']['error'] !== UPLOAD_ERR_OK) {
            $errorMsg = 'Vui lòng chọn file input.json hợp lệ để tải lên.';
        } else {
            $rawJson = (string)file_get_contents($_FILES['input_file']['tmp_name']);
            $customName = trim((string)($_POST['dataset_name'] ?? ''));
            $origName = basename((string)$_FILES['input_file']['name']);
            $name = $customName !== '' ? $customName : $origName;

            $info = inspect_input_json($rawJson);
            if (empty($info['ok'])) {
                $errorMsg = 'File input.json không hợp lệ: ' . ($info['error'] ?? 'Lỗi không xác định');
            } else {
                $stmt = $pdo->prepare(
                    'INSERT INTO datasets (name, L, W, num_types, total_pieces_per_set, set_area, max_n, input_json)
                     VALUES (:name, :L, :W, :num_types, :total_pieces, :set_area, :max_n, :input_json)'
                );
                $stmt->execute([
                    ':name'         => $name,
                    ':L'            => $info['L'],
                    ':W'            => $info['W'],
                    ':num_types'    => $info['num_types'],
                    ':total_pieces' => $info['total_pieces_per_set'],
                    ':set_area'     => $info['set_area'],
                    ':max_n'        => $info['max_n'],
                    ':input_json'   => $rawJson,
                ]);
                $selectedDatasetId = (int)$pdo->lastInsertId();
                $warnText = !empty($info['warnings']) ? (' (Cảnh báo: ' . implode('; ', $info['warnings']) . ')') : '';
                $successMsg = sprintf(
                    'Đã nạp dataset "%s" (#%d): %.0f × %.0f mm, %d loại (%d mảnh/bộ), A_bộ = %.2f mm², max_n = %d.%s',
                    $name, $selectedDatasetId, $info['L'], $info['W'],
                    $info['num_types'], $info['total_pieces_per_set'], $info['set_area'], $info['max_n'], $warnText
                );
            }
        }
    }

    // --- 2) Chạy thuật toán xếp hình Python & lưu kết quả vào bảng runs ---
    if ($action === 'run_solve') {
        $dsId      = (int)($_POST['dataset_id'] ?? 0);
        $timeLimit = (int)($_POST['time_limit'] ?? 20);
        $workers   = (int)($_POST['workers'] ?? DEFAULT_WORKERS);
        $colorMode = ($_POST['color_mode'] ?? 'piece_id') === 'set_id' ? 'set_id' : 'piece_id';

        if ($timeLimit < 10 || $timeLimit > 115) {
            $errorMsg = 'Thời gian chạy (time_limit) phải nằm trong khoảng 10 đến 115 giây.';
        } else {
            $stmt = $pdo->prepare('SELECT * FROM datasets WHERE id = :id');
            $stmt->execute([':id' => $dsId]);
            $ds = $stmt->fetch();

            if (!$ds) {
                $errorMsg = 'Không tìm thấy dataset đã chọn trong cơ sở dữ liệu.';
            } else {
                $res = execute_nesting_solve($ds['input_json'], $timeLimit, $colorMode, $workers);
                $ins = $pdo->prepare(
                    'INSERT INTO runs (
                        dataset_id, mode, time_limit, color_mode, n_sets, wa_area, util_pct,
                        elapsed_sec, checker_status, checker_msg, output_json, svg_content, terminal_log
                    ) VALUES (
                        :dataset_id, :mode, :time_limit, :color_mode, :n_sets, :wa_area, :util_pct,
                        :elapsed_sec, :checker_status, :checker_msg, :output_json, :svg_content, :terminal_log
                    )'
                );
                $ins->execute([
                    ':dataset_id'     => $dsId,
                    ':mode'           => $res['mode'],
                    ':time_limit'     => $res['time_limit'],
                    ':color_mode'     => $res['color_mode'],
                    ':n_sets'         => $res['n_sets'],
                    ':wa_area'        => $res['wa_area'],
                    ':util_pct'       => $res['util_pct'],
                    ':elapsed_sec'    => $res['elapsed_sec'],
                    ':checker_status' => $res['checker_status'],
                    ':checker_msg'    => $res['checker_msg'],
                    ':output_json'    => $res['output_json'],
                    ':svg_content'    => $res['svg_content'],
                    ':terminal_log'   => $res['terminal_log'],
                ]);
                $runId = (int)$pdo->lastInsertId();
                header('Location: view_run.php?id=' . $runId);
                exit;
            }
        }
    }
}

// Danh sách datasets đã lưu trong MySQL
$datasets = $pdo->query(
    'SELECT id, name, L, W, num_types, total_pieces_per_set, set_area, max_n, created_at
     FROM datasets ORDER BY id DESC'
)->fetchAll();

if ($selectedDatasetId === 0 && !empty($datasets)) {
    $selectedDatasetId = (int)$datasets[0]['id'];
}

// 8 lần chạy gần nhất
$recentRuns = $pdo->query(
    'SELECT r.id, r.mode, r.time_limit, r.n_sets, r.wa_area, r.util_pct, r.elapsed_sec,
            r.checker_status, r.created_at, d.name AS dataset_name, d.max_n
     FROM runs r
     JOIN datasets d ON d.id = r.dataset_id
     ORDER BY r.id DESC
     LIMIT 8'
)->fetchAll();

$activePage = 'index';
$pageTitle  = 'Nạp dữ liệu & Chạy xếp hình';
require __DIR__ . '/includes/header.php';
?>

<h1>Nạp dữ liệu &amp; Chạy xếp hình 2D Nesting</h1>

<?php if ($errorMsg !== ''): ?>
    <div class="alert alert-danger"><?= htmlspecialchars($errorMsg, ENT_QUOTES, 'UTF-8') ?></div>
<?php endif; ?>
<?php if ($successMsg !== ''): ?>
    <div class="alert alert-success"><?= htmlspecialchars($successMsg, ENT_QUOTES, 'UTF-8') ?></div>
<?php endif; ?>

<div class="grid-2">
    <!-- Card 1: Upload input.json -->
    <div class="card">
        <h2>1. Tải lên Dataset mới (<code>input.json</code>)</h2>
        <form method="post" enctype="multipart/form-data">
            <input type="hidden" name="action" value="upload_dataset">
            <div class="form-group">
                <label for="input_file">Chọn file JSON đầu vào</label>
                <input type="file" id="input_file" name="input_file" accept=".json,application/json" class="form-control" required>
                <div class="help-text">Định dạng chuẩn đề thi: <code>L</code>, <code>W</code>, danh sách <code>pieces</code> (đa giác 3–256 đỉnh hoặc hình tròn). Tự động tính <code>A_bộ</code> và <code>max_n</code> bằng <code>nest_common.py</code>.</div>
            </div>
            <div class="form-group">
                <label for="dataset_name">Tên hiển thị (tuỳ chọn)</label>
                <input type="text" id="dataset_name" name="dataset_name" class="form-control" placeholder="Để trống sẽ lấy theo tên file gốc (vd: set_000000.json)">
            </div>
            <button type="submit" class="btn btn-secondary">Phân tích &amp; Lưu vào MySQL</button>
        </form>
    </div>

    <!-- Card 2: Cấu hình & Chạy xếp hình -->
    <div class="card">
        <h2>2. Cấu hình &amp; Chạy tối ưu</h2>
        <?php if (empty($datasets)): ?>
            <div class="alert alert-warn">Chưa có dataset nào trong MySQL. Hãy tải lên 1 file <code>input.json</code> ở khung bên trái trước.</div>
        <?php else: ?>
            <form method="post" id="solveForm">
                <input type="hidden" name="action" value="run_solve">
                <div class="form-group">
                    <label for="dataset_id">Chọn Dataset từ MySQL</label>
                    <select id="dataset_id" name="dataset_id" class="form-control" required>
                        <?php foreach ($datasets as $ds): ?>
                            <option value="<?= (int)$ds['id'] ?>"
                                <?= ((int)$ds['id'] === $selectedDatasetId) ? 'selected' : '' ?>>
                                #<?= (int)$ds['id'] ?> — <?= htmlspecialchars($ds['name'], ENT_QUOTES, 'UTF-8') ?>
                                (<?= (int)$ds['L'] ?>×<?= (int)$ds['W'] ?> mm | <?= (int)$ds['num_types'] ?> loại / <?= (int)$ds['total_pieces_per_set'] ?> mảnh | max_n=<?= (int)$ds['max_n'] ?>)
                            </option>
                        <?php endforeach; ?>
                    </select>
                </div>

                <div class="form-row">
                    <div class="form-group">
                        <label for="time_limit">Thời gian chạy (giây)</label>
                        <input type="number" id="time_limit" name="time_limit" class="form-control" min="10" max="115" value="20" required>
                        <div class="help-text">Từ 10 đến 115 giây (đề thi tối đa 120s).</div>
                    </div>
                    <div class="form-group">
                        <label for="workers">Số luồng (Workers)</label>
                        <input type="number" id="workers" name="workers" class="form-control" min="1" max="8" value="<?= (int)DEFAULT_WORKERS ?>" required>
                        <div class="help-text">Khuyến nghị 2–4 tiến trình song song.</div>
                    </div>
                </div>

                <div class="form-group">
                    <label for="color_mode">Tô màu sơ đồ SVG mặc định</label>
                    <select id="color_mode" name="color_mode" class="form-control">
                        <option value="piece_id">Theo loại mảnh (piece_id)</option>
                        <option value="set_id">Theo từng bộ sản phẩm (set_id)</option>
                    </select>
                </div>

                <button type="submit" class="btn btn-primary" id="btnRunSolve">Chạy xếp hình</button>
            </form>
        <?php endif; ?>
    </div>
</div>

<!-- Bảng Datasets đã lưu -->
<div class="card">
    <h2>Danh sách Dataset trong MySQL (<?= count($datasets) ?>)</h2>
    <?php if (empty($datasets)): ?>
        <p class="help-text">Chưa có dữ liệu đầu vào nào được lưu.</p>
    <?php else: ?>
        <div class="table-wrap">
            <table>
                <thead>
                    <tr>
                        <th>ID</th>
                        <th>Tên Dataset</th>
                        <th class="num">Khổ vải (mm)</th>
                        <th class="num">Loại mảnh</th>
                        <th class="num">Mảnh/bộ</th>
                        <th class="num">A_bộ (mm²)</th>
                        <th class="num">max_n</th>
                        <th>Ngày nạp</th>
                    </tr>
                </thead>
                <tbody>
                    <?php foreach ($datasets as $ds): ?>
                        <tr>
                            <td>#<?= (int)$ds['id'] ?></td>
                            <td><strong><?= htmlspecialchars($ds['name'], ENT_QUOTES, 'UTF-8') ?></strong></td>
                            <td class="num"><?= number_format((float)$ds['L'], 0) ?> × <?= number_format((float)$ds['W'], 0) ?></td>
                            <td class="num"><?= (int)$ds['num_types'] ?></td>
                            <td class="num"><?= (int)$ds['total_pieces_per_set'] ?></td>
                            <td class="num"><?= number_format((float)$ds['set_area'], 2) ?></td>
                            <td class="num"><strong><?= (int)$ds['max_n'] ?></strong></td>
                            <td><?= htmlspecialchars($ds['created_at'], ENT_QUOTES, 'UTF-8') ?></td>
                        </tr>
                    <?php endforeach; ?>
                </tbody>
            </table>
        </div>
    <?php endif; ?>
</div>

<!-- Lịch sử chạy gần nhất -->
<?php if (!empty($recentRuns)): ?>
<div class="card">
    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;">
        <h2 style="margin:0;">Các lần chạy gần nhất</h2>
        <a href="history.php" class="btn btn-secondary btn-sm">Xem toàn bộ lịch sử &rarr;</a>
    </div>
    <div class="table-wrap">
        <table>
            <thead>
                <tr>
                    <th>Run</th>
                    <th>Dataset</th>
                    <th>Chế độ</th>
                    <th class="num">n / max_n</th>
                    <th class="num">WA (mm²)</th>
                    <th class="num">Util (%)</th>
                    <th class="num">Thời gian</th>
                    <th>Checker</th>
                    <th>Hành động</th>
                </tr>
            </thead>
            <tbody>
                <?php foreach ($recentRuns as $r): ?>
                    <tr>
                        <td>#<?= (int)$r['id'] ?></td>
                        <td><?= htmlspecialchars($r['dataset_name'], ENT_QUOTES, 'UTF-8') ?></td>
                        <td>
                            <span class="badge <?= $r['mode'] === 'solve' ? 'badge-solve' : 'badge-check' ?>">
                                <?= htmlspecialchars($r['mode'], ENT_QUOTES, 'UTF-8') ?>
                            </span>
                        </td>
                        <td class="num"><strong><?= (int)$r['n_sets'] ?></strong> / <?= (int)$r['max_n'] ?></td>
                        <td class="num"><?= number_format((float)$r['wa_area'], 2) ?></td>
                        <td class="num"><?= number_format((float)$r['util_pct'], 2) ?>%</td>
                        <td class="num"><?= number_format((float)$r['elapsed_sec'], 2) ?>s</td>
                        <td>
                            <span class="badge <?= $r['checker_status'] === 'PASS' ? 'badge-pass' : 'badge-fail' ?>">
                                <?= htmlspecialchars($r['checker_status'], ENT_QUOTES, 'UTF-8') ?>
                            </span>
                        </td>
                        <td><a href="view_run.php?id=<?= (int)$r['id'] ?>" class="btn btn-primary btn-sm">Xem sơ đồ</a></td>
                    </tr>
                <?php endforeach; ?>
            </tbody>
        </table>
    </div>
</div>
<?php endif; ?>

<!-- Loading overlay khi PHP đang gọi Python -->
<div class="loading-overlay" id="loadingOverlay">
    <div class="loading-box">
        <div class="spinner"></div>
        <h3 style="margin-bottom:6px;">Đang chạy lõi tối ưu Python...</h3>
        <p style="margin:0;color:#475569;font-size:0.9rem;">
            Đang thực thi <code>hackathon_2d_nesting.py</code> (thời gian cấu hình: <strong id="loadingSecs">20</strong>s).
            Vui lòng không đóng trình duyệt.
        </p>
    </div>
</div>

<script>
(function () {
    const form = document.getElementById('solveForm');
    const overlay = document.getElementById('loadingOverlay');
    const secsEl = document.getElementById('loadingSecs');
    const timeInp = document.getElementById('time_limit');
    if (form && overlay) {
        form.addEventListener('submit', function () {
            if (secsEl && timeInp) secsEl.textContent = timeInp.value;
            overlay.classList.add('show');
        });
    }
})();
</script>

<?php require __DIR__ . '/includes/footer.php'; ?>
