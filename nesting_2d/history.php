<?php
/**
 * history.php - Lịch sử chạy & So sánh từ MySQL:
 * - Lọc theo tên dataset, trạng thái PASS/FAIL, chế độ solve/check_only
 * - Mở lại sơ đồ SVG cũ tức thì (không cần chạy lại Python)
 * - So sánh song song n / WA / Util % / thời gian giữa nhiều lần chạy
 * - Xóa bản ghi cũ và xuất bảng ra file .csv (UTF-8 BOM cho Excel)
 */
require_once __DIR__ . '/db.php';

$pdo = get_db();
$flashMsg = '';

// Xử lý xóa bản ghi (POST)
if ($_SERVER['REQUEST_METHOD'] === 'POST' && ($_POST['action'] ?? '') === 'delete_run') {
    $delId = (int)($_POST['run_id'] ?? 0);
    if ($delId > 0) {
        $stmt = $pdo->prepare('DELETE FROM runs WHERE id = :id');
        $stmt->execute([':id' => $delId]);
        $flashMsg = 'Đã xóa bản ghi Run #' . $delId . ' khỏi MySQL.';
    }
}

// Tham số lọc
$qDataset = trim((string)($_GET['dataset'] ?? ''));
$qStatus  = (string)($_GET['status'] ?? '');
$qMode    = (string)($_GET['mode'] ?? '');

$where = [];
$params = [];
if ($qDataset !== '') {
    $where[] = 'd.name LIKE :ds_name';
    $params[':ds_name'] = '%' . $qDataset . '%';
}
if (in_array($qStatus, ['PASS', 'FAIL'], true)) {
    $where[] = 'r.checker_status = :status';
    $params[':status'] = $qStatus;
}
if (in_array($qMode, ['solve', 'check_only'], true)) {
    $where[] = 'r.mode = :mode';
    $params[':mode'] = $qMode;
}

$sql = 'SELECT r.id, r.dataset_id, r.mode, r.time_limit, r.n_sets, r.wa_area, r.util_pct,
               r.elapsed_sec, r.checker_status, r.checker_msg, r.created_at,
               d.name AS dataset_name, d.L, d.W, d.max_n, d.set_area
        FROM runs r
        JOIN datasets d ON d.id = r.dataset_id';
if (!empty($where)) {
    $sql .= ' WHERE ' . implode(' AND ', $where);
}
$sql .= ' ORDER BY r.id DESC';

$stmt = $pdo->prepare($sql);
$stmt->execute($params);
$runs = $stmt->fetchAll();

// Xuất CSV nếu có ?export=csv
if (($_GET['export'] ?? '') === 'csv') {
    header('Content-Type: text/csv; charset=utf-8');
    header('Content-Disposition: attachment; filename="nesting_runs_' . date('Ymd_His') . '.csv"');
    // UTF-8 BOM để Excel hiển thị tiếng Việt chuẩn
    echo "\xEF\xBB\xBF";
    $out = fopen('php://output', 'w');
    fputcsv($out, [
        'Run ID', 'Dataset', 'Mode', 'Time Limit (s)', 'n_sets', 'max_n',
        'WA (mm2)', 'Util (%)', 'Elapsed (s)', 'Checker Status', 'Checker Msg', 'Created At'
    ]);
    foreach ($runs as $r) {
        fputcsv($out, [
            $r['id'],
            $r['dataset_name'],
            $r['mode'],
            $r['time_limit'],
            $r['n_sets'],
            $r['max_n'],
            number_format((float)$r['wa_area'], 2, '.', ''),
            number_format((float)$r['util_pct'], 2, '.', ''),
            number_format((float)$r['elapsed_sec'], 2, '.', ''),
            $r['checker_status'],
            $r['checker_msg'],
            $r['created_at'],
        ]);
    }
    fclose($out);
    exit;
}

// So sánh các Run được tick chọn (?compare[]=1&compare[]=2...)
$compareIds = [];
if (isset($_GET['compare']) && is_array($_GET['compare'])) {
    foreach ($_GET['compare'] as $cid) {
        $iv = (int)$cid;
        if ($iv > 0) $compareIds[] = $iv;
    }
    $compareIds = array_values(array_unique($compareIds));
}

$compareRows = [];
if (count($compareIds) >= 2) {
    $placeholders = implode(',', array_fill(0, count($compareIds), '?'));
    $cStmt = $pdo->prepare(
        "SELECT r.id, r.mode, r.time_limit, r.n_sets, r.wa_area, r.util_pct, r.elapsed_sec,
                r.checker_status, r.created_at, d.name AS dataset_name, d.max_n
         FROM runs r
         JOIN datasets d ON d.id = r.dataset_id
         WHERE r.id IN ($placeholders)
         ORDER BY r.wa_area ASC, r.elapsed_sec ASC"
    );
    $cStmt->execute($compareIds);
    $compareRows = $cStmt->fetchAll();
}

$exportQuery = http_build_query([
    'dataset' => $qDataset,
    'status'  => $qStatus,
    'mode'    => $qMode,
    'export'  => 'csv',
]);

$activePage = 'history';
$pageTitle  = 'Lịch sử & So sánh kết quả';
require __DIR__ . '/includes/header.php';
?>

<div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;margin-bottom:14px;">
    <h1 style="margin:0;">Lịch sử chạy &amp; So sánh từ MySQL</h1>
    <div style="display:flex;gap:8px;">
        <a href="history.php?<?= htmlspecialchars($exportQuery, ENT_QUOTES, 'UTF-8') ?>" class="btn btn-secondary btn-sm">Xuất bảng CSV</a>
        <a href="index.php" class="btn btn-primary btn-sm">+ Chạy bài toán mới</a>
    </div>
</div>

<?php if ($flashMsg !== ''): ?>
    <div class="alert alert-success"><?= htmlspecialchars($flashMsg, ENT_QUOTES, 'UTF-8') ?></div>
<?php endif; ?>

<!-- Bộ lọc -->
<div class="card">
    <form method="get" class="form-row" style="align-items:flex-end;">
        <div class="form-group" style="margin-bottom:0;">
            <label for="dataset">Tìm theo tên Dataset</label>
            <input type="text" id="dataset" name="dataset" class="form-control"
                   value="<?= htmlspecialchars($qDataset, ENT_QUOTES, 'UTF-8') ?>" placeholder="VD: set_000339 hoặc edge_">
        </div>
        <div class="form-group" style="margin-bottom:0;max-width:190px;">
            <label for="status">Trạng thái Checker</label>
            <select id="status" name="status" class="form-control">
                <option value="">Tất cả</option>
                <option value="PASS" <?= $qStatus === 'PASS' ? 'selected' : '' ?>>PASS</option>
                <option value="FAIL" <?= $qStatus === 'FAIL' ? 'selected' : '' ?>>FAIL</option>
            </select>
        </div>
        <div class="form-group" style="margin-bottom:0;max-width:190px;">
            <label for="mode">Chế độ</label>
            <select id="mode" name="mode" class="form-control">
                <option value="">Tất cả</option>
                <option value="solve" <?= $qMode === 'solve' ? 'selected' : '' ?>>solve</option>
                <option value="check_only" <?= $qMode === 'check_only' ? 'selected' : '' ?>>check_only</option>
            </select>
        </div>
        <div style="display:flex;gap:8px;">
            <button type="submit" class="btn btn-primary">Lọc</button>
            <a href="history.php" class="btn btn-secondary">Đặt lại</a>
        </div>
    </form>
</div>

<!-- Bảng So sánh nếu người dùng chọn >= 2 runs -->
<?php if (count($compareRows) >= 2): ?>
    <?php $bestWa = (float)$compareRows[0]['wa_area']; ?>
    <div class="card" style="border-left:4px solid var(--primary);">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;">
            <h2 style="margin:0;">So sánh <?= count($compareRows) ?> lần chạy (xếp theo WA nhỏ nhất &rarr; thời gian nhanh nhất)</h2>
            <a href="history.php" class="btn btn-secondary btn-sm">Đóng so sánh</a>
        </div>
        <div class="table-wrap">
            <table>
                <thead>
                    <tr>
                        <th>Hạng</th>
                        <th>Run</th>
                        <th>Dataset</th>
                        <th class="num">n / max_n</th>
                        <th class="num">WA (mm²)</th>
                        <th class="num">Chênh WA so với #1</th>
                        <th class="num">Util (%)</th>
                        <th class="num">Thời gian (s)</th>
                        <th>Checker</th>
                        <th>Xem</th>
                    </tr>
                </thead>
                <tbody>
                    <?php foreach ($compareRows as $idx => $cr): ?>
                        <?php $delta = (float)$cr['wa_area'] - $bestWa; ?>
                        <tr>
                            <td><strong>#<?= $idx + 1 ?></strong></td>
                            <td>#<?= (int)$cr['id'] ?></td>
                            <td><?= htmlspecialchars($cr['dataset_name'], ENT_QUOTES, 'UTF-8') ?></td>
                            <td class="num"><strong><?= (int)$cr['n_sets'] ?></strong> / <?= (int)$cr['max_n'] ?></td>
                            <td class="num"><strong><?= number_format((float)$cr['wa_area'], 2) ?></strong></td>
                            <td class="num"><?= $delta <= 0.01 ? '0.00 (Tốt nhất)' : ('+' . number_format($delta, 2)) ?></td>
                            <td class="num"><?= number_format((float)$cr['util_pct'], 2) ?>%</td>
                            <td class="num"><?= number_format((float)$cr['elapsed_sec'], 2) ?>s</td>
                            <td>
                                <span class="badge <?= $cr['checker_status'] === 'PASS' ? 'badge-pass' : 'badge-fail' ?>">
                                    <?= htmlspecialchars($cr['checker_status'], ENT_QUOTES, 'UTF-8') ?>
                                </span>
                            </td>
                            <td><a href="view_run.php?id=<?= (int)$cr['id'] ?>" class="btn btn-primary btn-sm">Mở SVG</a></td>
                        </tr>
                    <?php endforeach; ?>
                </tbody>
            </table>
        </div>
    </div>
<?php endif; ?>

<!-- Bảng danh sách Runs -->
<div class="card">
    <form method="get" id="compareForm">
        <input type="hidden" name="dataset" value="<?= htmlspecialchars($qDataset, ENT_QUOTES, 'UTF-8') ?>">
        <input type="hidden" name="status" value="<?= htmlspecialchars($qStatus, ENT_QUOTES, 'UTF-8') ?>">
        <input type="hidden" name="mode" value="<?= htmlspecialchars($qMode, ENT_QUOTES, 'UTF-8') ?>">

        <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:10px;">
            <h2 style="margin:0;">Tổng số bản ghi: <?= count($runs) ?></h2>
            <button type="submit" class="btn btn-secondary btn-sm">So sánh các Run đã chọn (&ge; 2)</button>
        </div>

        <?php if (empty($runs)): ?>
            <p class="help-text">Không có bản ghi nào khớp điều kiện lọc.</p>
        <?php else: ?>
            <div class="table-wrap">
                <table>
                    <thead>
                        <tr>
                            <th style="width:36px;">Chọn</th>
                            <th>Run</th>
                            <th>Dataset</th>
                            <th>Chế độ</th>
                            <th class="num">n / max_n</th>
                            <th class="num">WA (mm²)</th>
                            <th class="num">Util (%)</th>
                            <th class="num">Thời gian</th>
                            <th>Checker</th>
                            <th>Thời điểm</th>
                            <th>Thao tác</th>
                        </tr>
                    </thead>
                    <tbody>
                        <?php foreach ($runs as $r): ?>
                            <?php $rid = (int)$r['id']; ?>
                            <tr>
                                <td>
                                    <input type="checkbox" name="compare[]" value="<?= $rid ?>"
                                           <?= in_array($rid, $compareIds, true) ? 'checked' : '' ?>>
                                </td>
                                <td><strong>#<?= $rid ?></strong></td>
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
                                <td style="white-space:nowrap;font-size:0.83rem;color:#475569;"><?= htmlspecialchars($r['created_at'], ENT_QUOTES, 'UTF-8') ?></td>
                                <td style="white-space:nowrap;">
                                    <a href="view_run.php?id=<?= $rid ?>" class="btn btn-primary btn-sm">Xem SVG</a>
                                    <a href="download.php?run_id=<?= $rid ?>&type=json" class="btn btn-secondary btn-sm">JSON</a>
                                    <button type="button" class="btn btn-danger btn-sm" onclick="deleteRun(<?= $rid ?>)">Xóa</button>
                                </td>
                            </tr>
                        <?php endforeach; ?>
                    </tbody>
                </table>
            </div>
        <?php endif; ?>
    </form>
</div>

<!-- Form ẩn xóa bản ghi -->
<form method="post" id="deleteForm" style="display:none;">
    <input type="hidden" name="action" value="delete_run">
    <input type="hidden" name="run_id" id="deleteRunId" value="0">
</form>

<script>
function deleteRun(id) {
    if (confirm('Bạn có chắc muốn xóa bản ghi Run #' + id + ' khỏi MySQL?')) {
        document.getElementById('deleteRunId').value = id;
        document.getElementById('deleteForm').submit();
    }
}
</script>

<?php require __DIR__ . '/includes/footer.php'; ?>
