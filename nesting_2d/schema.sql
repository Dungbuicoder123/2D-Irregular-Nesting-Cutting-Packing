-- ============================================================================
-- schema.sql - Cơ sở dữ liệu MySQL cho Ứng dụng Web 2D Irregular Nesting
-- Import trực tiếp file này trong phpMyAdmin (XAMPP)
-- ============================================================================

CREATE DATABASE IF NOT EXISTS `nesting_2d_db`
  CHARACTER SET utf8mb4
  COLLATE utf8mb4_unicode_ci;

USE `nesting_2d_db`;

-- 1. Bảng lưu dữ liệu đầu vào (input.json)
CREATE TABLE IF NOT EXISTS `datasets` (
  `id` INT NOT NULL AUTO_INCREMENT,
  `name` VARCHAR(255) NOT NULL,
  `L` DOUBLE NOT NULL,
  `W` DOUBLE NOT NULL,
  `num_types` INT NOT NULL,
  `total_pieces_per_set` INT NOT NULL,
  `set_area` DOUBLE NOT NULL,
  `max_n` INT NOT NULL,
  `input_json` LONGTEXT NOT NULL,
  `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  INDEX `idx_datasets_name` (`name`),
  INDEX `idx_datasets_created` (`created_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 2. Bảng lưu lịch sử chạy tối ưu, kiểm định output và sơ đồ SVG
CREATE TABLE IF NOT EXISTS `runs` (
  `id` INT NOT NULL AUTO_INCREMENT,
  `dataset_id` INT NOT NULL,
  `mode` ENUM('solve', 'check_only') NOT NULL DEFAULT 'solve',
  `time_limit` INT NOT NULL DEFAULT 30,
  `color_mode` ENUM('piece_id', 'set_id') NOT NULL DEFAULT 'piece_id',
  `n_sets` INT NOT NULL DEFAULT 0,
  `wa_area` DOUBLE NOT NULL DEFAULT 0,
  `util_pct` DOUBLE NOT NULL DEFAULT 0,
  `elapsed_sec` DOUBLE NOT NULL DEFAULT 0,
  `checker_status` ENUM('PASS', 'FAIL') NOT NULL DEFAULT 'FAIL',
  `checker_msg` TEXT NULL,
  `output_json` LONGTEXT NULL,
  `svg_content` LONGTEXT NULL,
  `terminal_log` MEDIUMTEXT NULL,
  `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  INDEX `idx_runs_dataset` (`dataset_id`),
  INDEX `idx_runs_status` (`checker_status`),
  INDEX `idx_runs_created` (`created_at`),
  CONSTRAINT `fk_runs_dataset`
    FOREIGN KEY (`dataset_id`) REFERENCES `datasets` (`id`)
    ON DELETE CASCADE
    ON UPDATE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
