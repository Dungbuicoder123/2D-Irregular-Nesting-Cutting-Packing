<?php
/**
 * download.php - Tải nhanh file output.json hoặc layout.svg từ bản ghi runs trong MySQL.
 */
require_once __DIR__ . '/db.php';

$pdo   = get_db();
$runId = isset($_GET['run_id']) ? (int)$_GET['run_id'] : 0;
$type  = $_GET['type'] ?? 'json';

$stmt = $pdo->prepare(
    'SELECT r.id, r.output_json, r.svg_content, d.name AS dataset_name
     FROM runs r
     JOIN datasets d ON d.id = r.dataset_id
     WHERE r.id = :id'
);
$stmt->execute([':id' => $runId]);
$row = $stmt->fetch();

if (!$row) {
    http_response_code(404);
    die('Không tìm thấy bản ghi Run #' . $runId);
}

$safeBase = preg_replace('/[^a-zA-Z0-9_\-]/', '_', pathinfo((string)$row['dataset_name'], PATHINFO_FILENAME));
if ($safeBase === '') {
    $safeBase = 'nesting';
}

if ($type === 'svg') {
    $filename = sprintf('%s_run%d_layout.svg', $safeBase, $runId);
    header('Content-Type: image/svg+xml; charset=utf-8');
    header('Content-Disposition: attachment; filename="' . $filename . '"');
    echo (string)$row['svg_content'];
} else {
    $filename = sprintf('%s_run%d_output.json', $safeBase, $runId);
    header('Content-Type: application/json; charset=utf-8');
    header('Content-Disposition: attachment; filename="' . $filename . '"');
    echo (string)($row['output_json'] ?: '{"placements":[]}');
}
exit;
