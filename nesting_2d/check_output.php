<?php
/**
 * check_output.php - Kiểm định file output.json có sẵn bằng nest_common.py,
 * dựng SVG tương tác (tô viền đỏ nếu vi phạm) và lưu bản ghi vào bảng runs (mode='check_only').
 */
require_once __DIR__ . '/db.php';
require_once __DIR__ . '/includes/nesting_bridge.php';

$pdo = get_db();
$errorMsg = '';

if ($_SERVER['REQUEST_METHOD'] === 'POST') {
    $sourceMode = $_POST['input_source'] ?? 'existing';
    $colorMode  = ($_POST['color_mode'] ?? 'piece_id') === 'set_id' ? 'set_id' : 'piece_id';

    if (!isset($_FILES['output_file']) || $_FILES['output_file']['error'] !== UPLOAD_ERR_OK) {
        $errorMsg = 'Vui lòng chọn file output.json cần kiểm định.';
    } else {
        $outputJson = (string)file_get_contents($_FILES['output_file']['tmp_name']);
        if (!is_array(json_decode($outputJson, true))) {
            $errorMsg = 'File output.json không đúng cú pháp JSON: ' . json_last_error_msg();
        } else {
            $dsId = 0;
            $inputJson = '';

            if ($sourceMode === 'upload') {
                if (!isset($_FILES['input_file']) || $_FILES['input_file']['error'] !== UPLOAD_ERR_OK) {
                    $errorMsg = 'Vui lòng chọn file input.json tương ứng.';
                } else {
                    $inputJson = (string)file_get_contents($_FILES['input_file']['tmp_name']);
                    $info = inspect_input_json($inputJson);
                    if (empty($info['ok'])) {
                        $errorMsg = 'File input.json không hợp lệ: ' . ($info['error'] ?? '');
                    } else {
                        $name = basename((string)$_FILES['input_file']['name']);
                        $insDs = $pdo->prepare(
                            'INSERT INTO datasets (name, L, W, num_types, total_pieces_per_set, set_area, max_n, input_json)
                             VALUES (:name, :L, :W, :num_types, :total_pieces, :set_area, :max_n, :input_json)'
                        );
                        $insDs->execute([
                            ':name'         => $name,
                            ':L'            => $info['L'],
                            ':W'            => $info['W'],
                            ':num_types'    => $info['num_types'],
                            ':total_pieces' => $info['total_pieces_per_set'],
                            ':set_area'     => $info['set_area'],
                            ':max_n'        => $info['max_n'],
                            ':input_json'   => $inputJson,
                        ]);
                        $dsId = (int)$pdo->lastInsertId();
                    }
                }
            } else {
                $dsId = (int)($_POST['dataset_id'] ?? 0);
                $stmt = $pdo->prepare('SELECT id, input_json FROM datasets WHERE id = :id');
                $stmt->execute([':id' => $dsId]);
                $ds = $stmt->fetch();
                if (!$ds) {
                    $errorMsg = 'Vui lòng chọn một Dataset hợp lệ trong MySQL.';
                } else {
                    $inputJson = (string)$ds['input_json'];
                }
            }

            if ($errorMsg === '' && $dsId > 0) {
                $res = execute_nesting_check_only($inputJson, $outputJson, $colorMode);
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
                    ':mode'           => 'check_only',
                    ':time_limit'     => 0,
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

$datasets = $pdo->query(
    'SELECT id, name, L, W, num_types, total_pieces_per_set, max_n
     FROM datasets ORDER BY id DESC'
)->fetchAll();

$activePage = 'check';
$pageTitle  = 'Kiểm tra Output có sẵn';
require __DIR__ . '/includes/header.php';
?>

<h1>Kiểm tra &amp; Trực quan hóa Output có sẵn</h1>

<?php if ($errorMsg !== ''): ?>
    <div class="alert alert-danger"><?= htmlspecialchars($errorMsg, ENT_QUOTES, 'UTF-8') ?></div>
<?php endif; ?>

<div class="card" style="max-width:780px;">
    <h2>Nạp <code>input.json</code> + <code>output.json</code> để kiểm định bằng <code>nest_common.py</code></h2>
    <form method="post" enctype="multipart/form-data">
        <div class="form-group">
            <label>Nguồn dữ liệu đầu vào (<code>input.json</code>)</label>
            <div style="display:flex;gap:18px;margin-top:4px;">
                <label style="font-weight:500;cursor:pointer;">
                    <input type="radio" name="input_source" value="existing" <?= !empty($datasets) ? 'checked' : '' ?> onchange="toggleSource(this.value)">
                    Chọn Dataset đã lưu trong MySQL
                </label>
                <label style="font-weight:500;cursor:pointer;">
                    <input type="radio" name="input_source" value="upload" <?= empty($datasets) ? 'checked' : '' ?> onchange="toggleSource(this.value)">
                    Tải lên file <code>input.json</code> mới
                </label>
            </div>
        </div>

        <div class="form-group" id="boxExisting" style="<?= empty($datasets) ? 'display:none;' : '' ?>">
            <label for="dataset_id">Chọn Dataset trong MySQL</label>
            <select id="dataset_id" name="dataset_id" class="form-control">
                <?php foreach ($datasets as $ds): ?>
                    <option value="<?= (int)$ds['id'] ?>">
                        #<?= (int)$ds['id'] ?> — <?= htmlspecialchars($ds['name'], ENT_QUOTES, 'UTF-8') ?>
                        (<?= (int)$ds['L'] ?>×<?= (int)$ds['W'] ?> mm | max_n=<?= (int)$ds['max_n'] ?>)
                    </option>
                <?php endforeach; ?>
            </select>
        </div>

        <div class="form-group" id="boxUpload" style="<?= !empty($datasets) ? 'display:none;' : '' ?>">
            <label for="input_file">Chọn file <code>input.json</code></label>
            <input type="file" id="input_file" name="input_file" accept=".json,application/json" class="form-control">
            <div class="help-text">File mới sẽ được phân tích và tự động lưu vào bảng <code>datasets</code>.</div>
        </div>

        <div class="form-group">
            <label for="output_file">Chọn file <code>output.json</code> cần kiểm tra</label>
            <input type="file" id="output_file" name="output_file" accept=".json,application/json" class="form-control" required>
            <div class="help-text">Kiểm tra đủ bộ <code>1..n</code>, biên vải <code>[0, L] × [0, W]</code>, bảo toàn hình học cứng và khe dao cắt <code>g &ge; 1.0 mm</code>.</div>
        </div>

        <div class="form-group">
            <label for="color_mode">Chế độ tô màu SVG</label>
            <select id="color_mode" name="color_mode" class="form-control" style="max-width:300px;">
                <option value="piece_id">Theo loại mảnh (piece_id)</option>
                <option value="set_id">Theo bộ sản phẩm (set_id)</option>
            </select>
        </div>

        <button type="submit" class="btn btn-primary">Kiểm định &amp; Dựng sơ đồ SVG</button>
    </form>
</div>

<script>
function toggleSource(val) {
    document.getElementById('boxExisting').style.display = (val === 'existing') ? '' : 'none';
    document.getElementById('boxUpload').style.display   = (val === 'upload') ? '' : 'none';
}
</script>

<?php require __DIR__ . '/includes/footer.php'; ?>
