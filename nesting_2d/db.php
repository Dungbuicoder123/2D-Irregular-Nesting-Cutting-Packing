<?php
/**
 * db.php - Kết nối PDO MySQL (utf8mb4) cho ứng dụng 2D Irregular Nesting.
 */

require_once __DIR__ . '/config.php';

function get_db(): PDO {
    static $pdo = null;
    if ($pdo instanceof PDO) {
        return $pdo;
    }

    $dsn = sprintf(
        'mysql:host=%s;port=%d;dbname=%s;charset=utf8mb4',
        DB_HOST,
        DB_PORT,
        DB_NAME
    );

    try {
        $pdo = new PDO($dsn, DB_USER, DB_PASS, [
            PDO::ATTR_ERRMODE            => PDO::ERRMODE_EXCEPTION,
            PDO::ATTR_DEFAULT_FETCH_MODE => PDO::FETCH_ASSOC,
            PDO::ATTR_EMULATE_PREPARES   => false,
        ]);
    } catch (PDOException $e) {
        http_response_code(500);
        $msg = htmlspecialchars($e->getMessage(), ENT_QUOTES, 'UTF-8');
        die(
            '<div style="font-family:sans-serif;max-width:720px;margin:40px auto;padding:20px;border:1px solid #f5c2c7;background:#f8d7da;color:#842029;border-radius:8px;">'
            . '<h3>Không thể kết nối MySQL (<code>' . htmlspecialchars(DB_NAME, ENT_QUOTES, 'UTF-8') . '</code>)</h3>'
            . '<p>Vui lòng kiểm tra: (1) MySQL trong XAMPP Control Panel đã bấm <strong>Start</strong>; '
            . '(2) Đã import file <code>schema.sql</code> trong phpMyAdmin; '
            . '(3) Thông tin trong <code>config.php</code> chính xác.</p>'
            . '<pre style="white-space:pre-wrap;background:#fff;padding:10px;border-radius:4px;">' . $msg . '</pre>'
            . '</div>'
        );
    }

    return $pdo;
}
