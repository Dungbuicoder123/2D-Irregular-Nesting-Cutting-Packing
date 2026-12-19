<?php
require_once __DIR__ . '/../config.php';
$activePage = $activePage ?? 'index';
$pageTitle  = isset($pageTitle) ? ($pageTitle . ' — ' . APP_TITLE) : APP_TITLE;
?>
<!DOCTYPE html>
<html lang="vi">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title><?= htmlspecialchars($pageTitle, ENT_QUOTES, 'UTF-8') ?></title>
    <link rel="stylesheet" href="assets/style.css">
</head>
<body>
<header class="topbar">
    <div class="container topbar-inner">
        <a href="index.php" class="brand">
            <span class="brand-badge">2D</span>
            <span>Irregular Nesting <small>IT Hackathon 2026</small></span>
        </a>
        <nav class="nav">
            <a href="index.php" class="<?= $activePage === 'index' ? 'active' : '' ?>">Nạp &amp; Chạy</a>
            <a href="check_output.php" class="<?= $activePage === 'check' ? 'active' : '' ?>">Kiểm tra Output</a>
            <a href="history.php" class="<?= $activePage === 'history' ? 'active' : '' ?>">Lịch sử &amp; So sánh</a>
        </nav>
    </div>
</header>
<main class="container main-content">
