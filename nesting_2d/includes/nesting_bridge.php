<?php
/**
 * nesting_bridge.php - Cầu nối giữa PHP (XAMPP) và lõi Python 2D Irregular Nesting.
 *
 * - Giữ nguyên 100% lõi Python độc lập (hackathon_2d_nesting.py, nest_common.py, nest_nfp.py, nest_solver.py).
 * - Gọi Python qua proc_open() với escapeshellarg() an toàn, tách STDOUT/STDERR.
 * - Dựng SVG tương tác chuẩn hệ tọa độ đề thi (lật trục y: y_svg = W - y), hỗ trợ tô màu theo piece_id/set_id
 *   và tô viền đỏ các mảnh vi phạm khe 1.0 mm hoặc tràn biên.
 */

require_once __DIR__ . '/../config.php';

function ensure_tmp_dir(): string {
    if (!is_dir(TMP_DIR)) {
        @mkdir(TMP_DIR, 0775, true);
    }
    return TMP_DIR;
}

/**
 * Chạy tiến trình hệ thống bằng proc_open() (truyền mảng với bypass_shell trên Windows để tránh lỗi ngoặc kép),
 * kiểm tra sẵn PYTHON_BIN / PYTHON_CORE_DIR và thu toàn bộ STDOUT + STDERR.
 */
function run_command_proc(array $cmdArgs, string $cwd): array {
    $exe = (string)($cmdArgs[0] ?? '');
    if ($exe === '' || !is_file($exe)) {
        return [
            'exit_code' => -1,
            'stdout'    => '',
            'stderr'    => 'Không tìm thấy PYTHON_BIN tại: ' . $exe . ' (kiểm tra config.php)',
            'elapsed'   => 0.0,
        ];
    }
    if (!is_dir($cwd)) {
        return [
            'exit_code' => -1,
            'stdout'    => '',
            'stderr'    => 'Không tìm thấy thư mục PYTHON_CORE_DIR tại: ' . $cwd . ' (kiểm tra config.php)',
            'elapsed'   => 0.0,
        ];
    }

    $descriptors = [
        0 => ['pipe', 'r'],
        1 => ['pipe', 'w'],
        2 => ['pipe', 'w'],
    ];
    $t0 = microtime(true);
    $options = (DIRECTORY_SEPARATOR === '\\') ? ['bypass_shell' => true] : [];
    $proc = @proc_open($cmdArgs, $descriptors, $pipes, $cwd, null, $options);
    if (!is_resource($proc)) {
        $cmdStr = implode(' ', array_map('escapeshellarg', $cmdArgs));
        return [
            'exit_code' => -1,
            'stdout'    => '',
            'stderr'    => 'Không thể khởi chạy tiến trình: ' . $cmdStr,
            'elapsed'   => 0.0,
        ];
    }
    fclose($pipes[0]);
    $stdout = stream_get_contents($pipes[1]);
    $stderr = stream_get_contents($pipes[2]);
    fclose($pipes[1]);
    fclose($pipes[2]);
    $exitCode = proc_close($proc);
    $elapsed = microtime(true) - $t0;

    return [
        'exit_code' => $exitCode,
        'stdout'    => (string)$stdout,
        'stderr'    => (string)$stderr,
        'elapsed'   => $elapsed,
    ];
}

/**
 * Phân tích & kiểm định file input.json bằng nest_common.load_problem() qua check_helper.py.
 */
function inspect_input_json(string $rawJson): array {
    $decoded = json_decode($rawJson, true);
    if (!is_array($decoded)) {
        return ['ok' => false, 'error' => 'File không phải JSON hợp lệ: ' . json_last_error_msg()];
    }

    $tmpDir = ensure_tmp_dir();
    $inPath = $tmpDir . DIRECTORY_SEPARATOR . 'inspect_' . uniqid('', true) . '.json';
    file_put_contents($inPath, $rawJson);

    $helper = __DIR__ . DIRECTORY_SEPARATOR . 'check_helper.py';
    $cmdArgs = [PYTHON_BIN, $helper, 'inspect', PYTHON_CORE_DIR, $inPath];

    try {
        $res = run_command_proc($cmdArgs, PYTHON_CORE_DIR);
        $data = json_decode(trim($res['stdout']), true);
        if (!is_array($data)) {
            return [
                'ok'    => false,
                'error' => 'Lỗi gọi Python inspect: ' . trim($res['stderr'] ?: $res['stdout']),
            ];
        }
        return $data;
    } finally {
        @unlink($inPath);
    }
}

/**
 * Kiểm định output.json so với input.json bằng nest_common.check_solution() + quét chi tiết vi phạm.
 */
function check_output_files(string $inPath, string $outPath): array {
    $helper = __DIR__ . DIRECTORY_SEPARATOR . 'check_helper.py';
    $cmdArgs = [PYTHON_BIN, $helper, 'check', PYTHON_CORE_DIR, $inPath, $outPath];
    $res = run_command_proc($cmdArgs, PYTHON_CORE_DIR);
    $data = json_decode(trim($res['stdout']), true);
    if (!is_array($data)) {
        return [
            'ok'          => false,
            'msg'         => 'Lỗi gọi Python check: ' . trim($res['stderr'] ?: $res['stdout']),
            'n'           => 0,
            'max_n'       => 0,
            'wa'          => 0.0,
            'util_pct'    => 0.0,
            'min_dist'    => null,
            'violations'  => [],
            'set_summary' => [],
            'raw_log'     => trim($res['stdout'] . "\n" . $res['stderr']),
        ];
    }
    $data['raw_log'] = trim($res['stderr']);
    return $data;
}

/**
 * Gọi hackathon_2d_nesting.py solve ... --svg ... và trả về toàn bộ kết quả để lưu bảng `runs`.
 */
function execute_nesting_solve(
    string $inputJson,
    int $timeLimit,
    string $colorMode = 'piece_id',
    int $workers = DEFAULT_WORKERS
): array {
    set_time_limit(PHP_SOLVE_TIMEOUT);
    $timeLimit = max(5, min(115, $timeLimit));
    $workers   = max(1, min(8, $workers));
    $colorMode = ($colorMode === 'set_id') ? 'set_id' : 'piece_id';

    $tmpDir  = ensure_tmp_dir();
    $uid     = uniqid('run_', true);
    $inPath  = $tmpDir . DIRECTORY_SEPARATOR . $uid . '_in.json';
    $outPath = $tmpDir . DIRECTORY_SEPARATOR . $uid . '_out.json';
    $svgPath = $tmpDir . DIRECTORY_SEPARATOR . $uid . '_out.svg';

    file_put_contents($inPath, $inputJson);

    $cliPath = PYTHON_CORE_DIR . DIRECTORY_SEPARATOR . 'hackathon_2d_nesting.py';
    $cmdArgs = [
        PYTHON_BIN, $cliPath, 'solve', $inPath, $outPath,
        '--time', (string)$timeLimit,
        '--workers', (string)$workers,
        '--svg', $svgPath,
        '--verbose',
    ];
    $cmd = implode(' ', array_map('escapeshellarg', $cmdArgs));

    try {
        $procRes = run_command_proc($cmdArgs, PYTHON_CORE_DIR);
        $logParts = ["$ " . $cmd];
        if (trim($procRes['stdout']) !== '') {
            $logParts[] = "[STDOUT]\n" . trim($procRes['stdout']);
        }
        if (trim($procRes['stderr']) !== '') {
            $logParts[] = "[STDERR]\n" . trim($procRes['stderr']);
        }
        $logParts[] = sprintf("[EXIT CODE] %d | Wall time: %.2fs", $procRes['exit_code'], $procRes['elapsed']);

        $outputJson = is_file($outPath) ? (string)file_get_contents($outPath) : '{"placements":[]}';
        if (!is_file($outPath)) {
            file_put_contents($outPath, $outputJson);
        }

        // Kiểm định độc lập bằng nest_common.check_solution + lấy danh sách vi phạm
        $chk = check_output_files($inPath, $outPath);

        $inArr  = json_decode($inputJson, true) ?: [];
        $outArr = json_decode($outputJson, true) ?: ['placements' => []];

        // Dựng SVG tương tác chuẩn hệ tọa độ đề thi (y_svg = W - y)
        $svgContent = build_interactive_svg($inArr, $outArr, $colorMode, $chk['violations'] ?? []);

        return [
            'mode'           => 'solve',
            'time_limit'     => $timeLimit,
            'color_mode'     => $colorMode,
            'n_sets'         => (int)($chk['n'] ?? 0),
            'wa_area'        => (float)($chk['wa'] ?? 0.0),
            'util_pct'       => (float)($chk['util_pct'] ?? 0.0),
            'elapsed_sec'    => round((float)$procRes['elapsed'], 2),
            'checker_status' => !empty($chk['ok']) ? 'PASS' : 'FAIL',
            'checker_msg'    => (string)($chk['msg'] ?? ''),
            'min_dist'       => $chk['min_dist'] ?? null,
            'output_json'    => $outputJson,
            'svg_content'    => $svgContent,
            'terminal_log'   => implode("\n\n", $logParts),
            'violations'     => $chk['violations'] ?? [],
            'set_summary'    => $chk['set_summary'] ?? [],
        ];
    } finally {
        @unlink($inPath);
        @unlink($outPath);
        @unlink($svgPath);
    }
}

/**
 * Kiểm định file output.json có sẵn so với input.json, dựng SVG và trả kết quả để lưu bảng `runs`.
 */
function execute_nesting_check_only(
    string $inputJson,
    string $outputJson,
    string $colorMode = 'piece_id'
): array {
    set_time_limit(60);
    $colorMode = ($colorMode === 'set_id') ? 'set_id' : 'piece_id';

    $tmpDir  = ensure_tmp_dir();
    $uid     = uniqid('chk_', true);
    $inPath  = $tmpDir . DIRECTORY_SEPARATOR . $uid . '_in.json';
    $outPath = $tmpDir . DIRECTORY_SEPARATOR . $uid . '_out.json';

    file_put_contents($inPath, $inputJson);
    file_put_contents($outPath, $outputJson);

    $t0 = microtime(true);
    try {
        // Chạy luôn CLI `hackathon_2d_nesting.py check` để lấy log chuẩn đề
        $cliPath = PYTHON_CORE_DIR . DIRECTORY_SEPARATOR . 'hackathon_2d_nesting.py';
        $cmdArgs = [PYTHON_BIN, $cliPath, 'check', $inPath, $outPath];
        $cmd = implode(' ', array_map('escapeshellarg', $cmdArgs));
        $procRes = run_command_proc($cmdArgs, PYTHON_CORE_DIR);

        // Chạy kiểm định chi tiết (vi phạm từng mảnh + bảng từng set_id)
        $chk = check_output_files($inPath, $outPath);
        $elapsed = microtime(true) - $t0;

        $inArr  = json_decode($inputJson, true) ?: [];
        $outArr = json_decode($outputJson, true) ?: ['placements' => []];
        $svgContent = build_interactive_svg($inArr, $outArr, $colorMode, $chk['violations'] ?? []);

        $logParts = ["$ " . $cmd];
        if (trim($procRes['stdout']) !== '') {
            $logParts[] = "[STDOUT]\n" . trim($procRes['stdout']);
        }
        if (trim($procRes['stderr']) !== '') {
            $logParts[] = "[STDERR]\n" . trim($procRes['stderr']);
        }

        return [
            'mode'           => 'check_only',
            'time_limit'     => 0,
            'color_mode'     => $colorMode,
            'n_sets'         => (int)($chk['n'] ?? 0),
            'wa_area'        => (float)($chk['wa'] ?? 0.0),
            'util_pct'       => (float)($chk['util_pct'] ?? 0.0),
            'elapsed_sec'    => round($elapsed, 3),
            'checker_status' => !empty($chk['ok']) ? 'PASS' : 'FAIL',
            'checker_msg'    => (string)($chk['msg'] ?? ''),
            'min_dist'       => $chk['min_dist'] ?? null,
            'output_json'    => $outputJson,
            'svg_content'    => $svgContent,
            'terminal_log'   => implode("\n\n", $logParts),
            'violations'     => $chk['violations'] ?? [],
            'set_summary'    => $chk['set_summary'] ?? [],
        ];
    } finally {
        @unlink($inPath);
        @unlink($outPath);
    }
}

/**
 * Dựng SVG tương tác với hệ tọa độ đề thi (gốc dưới-trái, y hướng lên => y_svg = W - y).
 * Gắn đầy đủ data-* attributes cho JS thuần (tooltip, đổi chế độ màu live, lọc set_id, tô viền đỏ mảnh lỗi).
 */
function build_interactive_svg(
    array $inputData,
    array $outputData,
    string $colorMode = 'piece_id',
    array $violations = []
): string {
    $L = (float)($inputData['L'] ?? 6000.0);
    $W = (float)($inputData['W'] ?? 1500.0);
    if ($L <= 0) $L = 6000.0;
    if ($W <= 0) $W = 1500.0;

    $widthPx = 1200.0;
    $scale   = $widthPx / $L;
    $H       = $W * $scale;
    $padL    = 46.0;
    $padT    = 18.0;
    $padR    = 20.0;
    $padB    = 34.0;
    $vbW     = $widthPx + $padL + $padR;
    $vbH     = $H + $padT + $padB;

    $piecesMap = [];
    $pieceIdx  = [];
    $piecesArr = $inputData['pieces'] ?? [];
    foreach ($piecesArr as $i => $pt) {
        $pid = (string)($pt['id'] ?? "p$i");
        $piecesMap[$pid] = $pt;
        $pieceIdx[$pid]  = $i;
    }
    $numTypes = max(1, count($piecesMap));

    $placements = $outputData['placements'] ?? [];
    $setIds = [];
    foreach ($placements as $pl) {
        if (isset($pl['set_id'])) {
            $setIds[(string)$pl['set_id']] = true;
        }
    }
    $numSets = max(1, count($setIds));

    $lines = [];
    $lines[] = sprintf(
        '<svg xmlns="http://www.w3.org/2000/svg" id="nestingSvg" class="nesting-svg" width="%.1f" height="%.1f" viewBox="0 0 %.1f %.1f" data-l="%.2f" data-w="%.2f" data-color-mode="%s">',
        $vbW, $vbH, $vbW, $vbH, $L, $W, htmlspecialchars($colorMode, ENT_QUOTES, 'UTF-8')
    );

    // Khung vải chính
    $lines[] = sprintf(
        '<g transform="translate(%.1f, %.1f)">',
        $padL, $padT
    );
    $lines[] = sprintf(
        '<rect x="0" y="0" width="%.2f" height="%.2f" fill="#f8fafc" stroke="#0f172a" stroke-width="1.5"/>',
        $widthPx, $H
    );

    // Lưới thước đo 500 mm
    $stepX = ($L >= 2000) ? 500.0 : 200.0;
    for ($gx = $stepX; $gx < $L; $gx += $stepX) {
        $sx = $gx * $scale;
        $lines[] = sprintf('<line x1="%.2f" y1="0" x2="%.2f" y2="%.2f" stroke="#e2e8f0" stroke-width="0.7" stroke-dasharray="3,3"/>', $sx, $sx, $H);
        $lines[] = sprintf('<text x="%.2f" y="%.2f" font-size="10" fill="#64748b" text-anchor="middle" font-family="monospace">%.0f</text>', $sx, $H + 16, $gx);
    }
    $lines[] = sprintf('<text x="0" y="%.2f" font-size="10" fill="#64748b" text-anchor="middle" font-family="monospace">0</text>', $H + 16);
    $lines[] = sprintf('<text x="%.2f" y="%.2f" font-size="10" fill="#64748b" text-anchor="middle" font-family="monospace">%.0f mm</text>', $widthPx, $H + 16, $L);

    $stepY = ($W >= 1000) ? 500.0 : 250.0;
    for ($gy = 0.0; $gy <= $W + 1e-6; $gy += $stepY) {
        $sy = ($W - $gy) * $scale;
        if ($gy > 0 && $gy < $W) {
            $lines[] = sprintf('<line x1="0" y1="%.2f" x2="%.2f" y2="%.2f" stroke="#e2e8f0" stroke-width="0.7" stroke-dasharray="3,3"/>', $sy, $widthPx, $sy);
        }
        $lines[] = sprintf('<text x="-6" y="%.2f" font-size="10" fill="#64748b" text-anchor="end" font-family="monospace">%.0f</text>', $sy + 3, $gy);
    }

    // Vẽ từng mảnh đặt
    foreach ($placements as $idx => $pl) {
        $sid = (int)($pl['set_id'] ?? 0);
        $pid = (string)($pl['piece_id'] ?? '');
        $pt  = $piecesMap[$pid] ?? null;

        $huePiece = (int)round(360 * (($pieceIdx[$pid] ?? 0) / $numTypes)) % 360;
        $hueSet   = (int)round(($sid * 137.508)) % 360; // góc vàng để các set liền kề khác màu rõ rệt
        $colPiece = sprintf('hsl(%d, 65%%, 60%%)', $huePiece);
        $colSet   = sprintf('hsl(%d, 62%%, 58%%)', $hueSet);
        $fillCol  = ($colorMode === 'set_id') ? $colSet : $colPiece;

        $violMsg = $violations[(string)$idx] ?? '';
        $isViol  = ($violMsg !== '');
        $cls     = $isViol ? 'piece-shape piece-violation' : 'piece-shape';
        $stroke  = $isViol ? '#dc2626' : '#1e293b';
        $strokeW = $isViol ? '2.2' : '0.65';

        $ePid  = htmlspecialchars($pid, ENT_QUOTES, 'UTF-8');
        $eViol = htmlspecialchars($violMsg, ENT_QUOTES, 'UTF-8');

        if (isset($pl['center']) && is_array($pl['center']) && count($pl['center']) === 2) {
            $cx = (float)$pl['center'][0];
            $cy = (float)$pl['center'][1];
            $r  = (float)($pt['radius'] ?? 10.0);
            $coordsTxt = sprintf('Tâm: (%.2f, %.2f) mm | r = %.2f mm', $cx, $cy, $r);
            $lines[] = sprintf(
                '<circle class="%s" cx="%.2f" cy="%.2f" r="%.2f" fill="%s" fill-opacity="0.86" stroke="%s" stroke-width="%s" '
                . 'data-set-id="%d" data-piece-id="%s" data-col-piece="%s" data-col-set="%s" data-coords="%s" data-violation="%s"/>',
                $cls,
                $cx * $scale,
                ($W - $cy) * $scale,
                $r * $scale,
                $fillCol,
                $stroke,
                $strokeW,
                $sid,
                $ePid,
                $colPiece,
                $colSet,
                htmlspecialchars($coordsTxt, ENT_QUOTES, 'UTF-8'),
                $eViol
            );
        } elseif (isset($pl['vertices']) && is_array($pl['vertices']) && count($pl['vertices']) >= 3) {
            $ptsStr = [];
            $minX = INF; $maxX = -INF; $minY = INF; $maxY = -INF;
            foreach ($pl['vertices'] as $v) {
                $vx = (float)$v[0];
                $vy = (float)$v[1];
                if ($vx < $minX) $minX = $vx;
                if ($vx > $maxX) $maxX = $vx;
                if ($vy < $minY) $minY = $vy;
                if ($vy > $maxY) $maxY = $vy;
                $ptsStr[] = sprintf('%.2f,%.2f', $vx * $scale, ($W - $vy) * $scale);
            }
            $coordsTxt = sprintf(
                'BBox: [%.1f..%.1f, %.1f..%.1f] mm (%d đỉnh)',
                $minX, $maxX, $minY, $maxY, count($pl['vertices'])
            );
            $lines[] = sprintf(
                '<polygon class="%s" points="%s" fill="%s" fill-opacity="0.86" stroke="%s" stroke-width="%s" '
                . 'data-set-id="%d" data-piece-id="%s" data-col-piece="%s" data-col-set="%s" data-coords="%s" data-violation="%s"/>',
                $cls,
                implode(' ', $ptsStr),
                $fillCol,
                $stroke,
                $strokeW,
                $sid,
                $ePid,
                $colPiece,
                $colSet,
                htmlspecialchars($coordsTxt, ENT_QUOTES, 'UTF-8'),
                $eViol
            );
        }
    }

    $lines[] = '</g>';
    $lines[] = '</svg>';
    return implode("\n", $lines);
}

/**
 * Tính bảng chi tiết từng set_id bằng PHP thuần (dùng khi mở lại run cũ từ MySQL không cần gọi Python).
 */
function compute_set_summary_php(array $inputData, array $outputData): array {
    $need = [];
    $expectedPerSet = 0;
    foreach (($inputData['pieces'] ?? []) as $pt) {
        $pid = (string)($pt['id'] ?? '');
        $qty = (int)($pt['quantity'] ?? 0);
        $need[$pid] = $qty;
        $expectedPerSet += $qty;
    }

    $sets = [];
    foreach (($outputData['placements'] ?? []) as $pl) {
        if (!isset($pl['set_id'])) continue;
        $sid = (int)$pl['set_id'];
        $pid = (string)($pl['piece_id'] ?? '');
        if (!isset($sets[$sid])) $sets[$sid] = [];
        $sets[$sid][$pid] = ($sets[$sid][$pid] ?? 0) + 1;
    }
    ksort($sets, SORT_NUMERIC);

    $summary = [];
    foreach ($sets as $sid => $counts) {
        $total = array_sum($counts);
        $diffs = [];
        foreach ($need as $pid => $reqQ) {
            $gotQ = $counts[$pid] ?? 0;
            if ($gotQ !== $reqQ) {
                $diffs[] = "{$pid}: {$gotQ}/{$reqQ}";
            }
        }
        foreach ($counts as $pid => $gotQ) {
            if (!isset($need[$pid])) {
                $diffs[] = "{$pid} (lạ): {$gotQ}";
            }
        }
        $summary[] = [
            'set_id'   => $sid,
            'count'    => $total,
            'expected' => $expectedPerSet,
            'complete' => empty($diffs),
            'note'     => empty($diffs) ? 'Đủ bộ' : implode('; ', $diffs),
        ];
    }
    return $summary;
}
