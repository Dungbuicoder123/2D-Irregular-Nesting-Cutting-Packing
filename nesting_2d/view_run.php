<?php
/**
 * view_run.php - Xem kết quả, 5 thẻ KPI, khung SVG tương tác (Zoom, Tooltip, Viền đỏ vi phạm),
 * bảng chi tiết từng set_id và log terminal.
 */
require_once __DIR__ . '/db.php';
require_once __DIR__ . '/includes/nesting_bridge.php';

$pdo = get_db();
$runId = isset($_GET['id']) ? (int)$_GET['id'] : 0;

$stmt = $pdo->prepare(
    'SELECT r.*, d.name AS dataset_name, d.L, d.W, d.num_types, d.total_pieces_per_set,
            d.set_area, d.max_n, d.input_json
     FROM runs r
     JOIN datasets d ON d.id = r.dataset_id
     WHERE r.id = :id'
);
$stmt->execute([':id' => $runId]);
$run = $stmt->fetch();

if (!$run) {
    http_response_code(404);
    $activePage = 'history';
    $pageTitle  = 'Không tìm thấy kết quả';
    require __DIR__ . '/includes/header.php';
    echo '<div class="alert alert-danger">Không tìm thấy bản ghi Run #' . $runId . ' trong MySQL.</div>';
    echo '<a href="history.php" class="btn btn-secondary">&larr; Quay lại lịch sử</a>';
    require __DIR__ . '/includes/footer.php';
    exit;
}

$inputData  = json_decode((string)$run['input_json'], true) ?: [];
$outputData = json_decode((string)$run['output_json'], true) ?: ['placements' => []];
$setSummary = compute_set_summary_php($inputData, $outputData);
$isPass     = ($run['checker_status'] === 'PASS');

// Đảm bảo luôn có SVG để hiển thị (nếu bản ghi cũ thiếu thì dựng lại ngay từ JSON)
$svgContent = (string)$run['svg_content'];
if (trim($svgContent) === '') {
    $svgContent = build_interactive_svg($inputData, $outputData, (string)($run['color_mode'] ?? 'piece_id'), []);
}

$activePage = 'history';
$pageTitle  = 'Kết quả Run #' . $runId . ' — ' . $run['dataset_name'];
require __DIR__ . '/includes/header.php';
?>

<div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;margin-bottom:14px;">
    <div>
        <h1 style="margin-bottom:4px;">
            Kết quả Run #<?= (int)$run['id'] ?> — <?= htmlspecialchars($run['dataset_name'], ENT_QUOTES, 'UTF-8') ?>
        </h1>
        <div class="help-text" style="margin:0;">
            Chế độ: <strong><?= htmlspecialchars($run['mode'], ENT_QUOTES, 'UTF-8') ?></strong>
            &bull; Khổ vải: <strong><?= number_format((float)$run['L'], 0) ?> × <?= number_format((float)$run['W'], 0) ?> mm</strong>
            &bull; A_bộ: <strong><?= number_format((float)$run['set_area'], 2) ?> mm²</strong>
            &bull; Lưu lúc: <?= htmlspecialchars($run['created_at'], ENT_QUOTES, 'UTF-8') ?>
        </div>
    </div>
    <div style="display:flex;gap:8px;flex-wrap:wrap;">
        <a href="download.php?run_id=<?= (int)$run['id'] ?>&type=json" class="btn btn-primary btn-sm">Tải output.json</a>
        <a href="download.php?run_id=<?= (int)$run['id'] ?>&type=svg" class="btn btn-secondary btn-sm">Tải layout.svg</a>
        <a href="index.php?dataset_id=<?= (int)$run['dataset_id'] ?>" class="btn btn-secondary btn-sm">Chạy lại dataset này</a>
        <a href="history.php" class="btn btn-secondary btn-sm">&larr; Lịch sử</a>
    </div>
</div>

<!-- 5 Thẻ KPI -->
<div class="kpi-grid">
    <div class="kpi-card">
        <div class="kpi-label">Số bộ hoàn chỉnh (n / max_n)</div>
        <div class="kpi-value"><?= (int)$run['n_sets'] ?> / <?= (int)$run['max_n'] ?></div>
        <div class="kpi-sub"><?= (int)$run['total_pieces_per_set'] ?> mảnh/bộ &bull; <?= count($outputData['placements'] ?? []) ?> mảnh đã đặt</div>
    </div>
    <div class="kpi-card">
        <div class="kpi-label">Diện tích thừa — WA (mm²)</div>
        <div class="kpi-value"><?= number_format((float)$run['wa_area'], 2) ?></div>
        <div class="kpi-sub">L×W &minus; n×A_bộ (nhỏ hơn tốt hơn)</div>
    </div>
    <div class="kpi-card">
        <div class="kpi-label">Tỷ lệ sử dụng vải</div>
        <div class="kpi-value"><?= number_format((float)$run['util_pct'], 2) ?>%</div>
        <div class="kpi-sub">Trên tổng <?= number_format((float)$run['L'] * (float)$run['W'], 0) ?> mm²</div>
    </div>
    <div class="kpi-card">
        <div class="kpi-label">Thời gian chạy</div>
        <div class="kpi-value"><?= number_format((float)$run['elapsed_sec'], 2) ?>s</div>
        <div class="kpi-sub"><?= $run['mode'] === 'solve' ? ('Giới hạn: ' . (int)$run['time_limit'] . 's') : 'Chế độ kiểm định' ?></div>
    </div>
    <div class="kpi-card <?= $isPass ? 'kpi-pass' : 'kpi-fail' ?>">
        <div class="kpi-label">Self-Checker (g &ge; 1.0 mm)</div>
        <div class="kpi-value" style="color:<?= $isPass ? 'var(--success)' : 'var(--danger)' ?>;">
            <?= htmlspecialchars($run['checker_status'], ENT_QUOTES, 'UTF-8') ?>
        </div>
        <div class="kpi-sub" title="<?= htmlspecialchars((string)$run['checker_msg'], ENT_QUOTES, 'UTF-8') ?>">
            <?= htmlspecialchars(mb_strimwidth((string)$run['checker_msg'], 0, 70, '...'), ENT_QUOTES, 'UTF-8') ?>
        </div>
    </div>
</div>

<?php if (!$isPass): ?>
    <div class="alert alert-danger">
        <strong>Chi tiết lỗi Self-Checker:</strong>
        <?= htmlspecialchars((string)$run['checker_msg'], ENT_QUOTES, 'UTF-8') ?>
        <br><small>Các mảnh vi phạm khe cắt 1.0 mm hoặc tràn biên được <strong>tô viền đỏ nét đứt</strong> trên sơ đồ SVG bên dưới (rê chuột lên mảnh để xem lý do cụ thể).</small>
    </div>
<?php endif; ?>

<!-- Khung xem SVG tương tác -->
<div class="card">
    <h2 style="margin-bottom:10px;">Sơ đồ cắt trực quan (Trục y hướng lên, gốc dưới-trái)</h2>
    <div class="viewer-toolbar">
        <div class="viewer-controls">
            <button type="button" class="btn btn-secondary btn-sm" id="btnZoomOut">&minus;</button>
            <input type="range" id="zoomRange" min="50" max="300" step="10" value="100" style="width:140px;">
            <button type="button" class="btn btn-secondary btn-sm" id="btnZoomIn">+</button>
            <span id="zoomLabel" style="font-family:monospace;font-weight:700;min-width:46px;">100%</span>
            <button type="button" class="btn btn-secondary btn-sm" id="btnZoomReset">100%</button>
        </div>

        <div class="viewer-controls">
            <label for="liveColorMode" style="font-size:0.86rem;font-weight:600;">Tô màu:</label>
            <select id="liveColorMode" class="form-control" style="width:auto;padding:4px 8px;font-size:0.86rem;">
                <option value="piece_id" <?= ($run['color_mode'] ?? 'piece_id') === 'piece_id' ? 'selected' : '' ?>>Theo piece_id</option>
                <option value="set_id" <?= ($run['color_mode'] ?? '') === 'set_id' ? 'selected' : '' ?>>Theo set_id</option>
            </select>

            <label for="setFilter" style="font-size:0.86rem;font-weight:600;margin-left:6px;">Lọc bộ:</label>
            <select id="setFilter" class="form-control" style="width:auto;padding:4px 8px;font-size:0.86rem;">
                <option value="all">Tất cả (<?= count($setSummary) ?> bộ)</option>
                <?php foreach ($setSummary as $s): ?>
                    <option value="<?= (int)$s['set_id'] ?>">set_id #<?= (int)$s['set_id'] ?></option>
                <?php endforeach; ?>
            </select>
        </div>
    </div>

    <div class="svg-viewport">
        <div class="svg-stage" id="svgStage">
            <?= $svgContent ?>
        </div>
    </div>
    <div class="help-text">Rê chuột lên từng mảnh để xem <code>set_id</code>, <code>piece_id</code> và tọa độ thực (mm). Dùng thanh trượt để phóng to/thu nhỏ từ 50% đến 300%.</div>
</div>

<div id="svgTooltip" class="svg-tooltip"></div>

<!-- Bảng chi tiết từng set_id -->
<div class="card">
    <h2>Chi tiết từng bộ sản phẩm (<code>set_id</code>)</h2>
    <?php if (empty($setSummary)): ?>
        <p class="help-text">Không có mảnh nào được đặt (<code>placements</code> rỗng).</p>
    <?php else: ?>
        <div class="table-wrap">
            <table>
                <thead>
                    <tr>
                        <th>set_id</th>
                        <th class="num">Số mảnh thực tế / Yêu cầu</th>
                        <th>Trạng thái</th>
                        <th>Ghi chú</th>
                        <th>Thao tác</th>
                    </tr>
                </thead>
                <tbody>
                    <?php foreach ($setSummary as $s): ?>
                        <tr>
                            <td><strong>#<?= (int)$s['set_id'] ?></strong></td>
                            <td class="num"><?= (int)$s['count'] ?> / <?= (int)$s['expected'] ?></td>
                            <td>
                                <span class="badge <?= $s['complete'] ? 'badge-pass' : 'badge-fail' ?>">
                                    <?= $s['complete'] ? 'ĐỦ BỘ' : 'THIẾU / DƯ' ?>
                                </span>
                            </td>
                            <td><?= htmlspecialchars($s['note'], ENT_QUOTES, 'UTF-8') ?></td>
                            <td>
                                <button type="button" class="btn btn-secondary btn-sm" data-highlight-set="<?= (int)$s['set_id'] ?>">
                                    Làm nổi bật trên SVG
                                </button>
                            </td>
                        </tr>
                    <?php endforeach; ?>
                </tbody>
            </table>
        </div>
    <?php endif; ?>
</div>

<!-- Terminal Log -->
<div class="card">
    <h2>Log Terminal (STDOUT / STDERR)</h2>
    <pre class="terminal-log"><?= htmlspecialchars((string)($run['terminal_log'] ?: '(Không có log)'), ENT_QUOTES, 'UTF-8') ?></pre>
</div>

<script src="assets/viewer.js"></script>
<?php require __DIR__ . '/includes/footer.php'; ?>
