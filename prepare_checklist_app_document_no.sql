-- SAFE PREPARATION FOR MIGRATION FROM checklist_app
-- This script only adds a controlled Document No. field to checklist_app.machines.
-- It does NOT copy or delete any checklist data.

USE checklist_app;

SET @col_exists := (
    SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'machines'
      AND COLUMN_NAME = 'document_no'
);
SET @sql := IF(@col_exists = 0,
    'ALTER TABLE machines ADD COLUMN document_no VARCHAR(100) NULL',
    'SELECT 1');
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

SET @idx_exists := (
    SELECT COUNT(*) FROM INFORMATION_SCHEMA.STATISTICS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'machines'
      AND INDEX_NAME = 'uniq_machine_document_no'
);
SET @sql := IF(@idx_exists = 0,
    'CREATE UNIQUE INDEX uniq_machine_document_no ON machines(document_no)',
    'SELECT 1');
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- Now assign ONE unique Document No. to each machine, for example:
-- UPDATE machines SET document_no='SMK-ASM-L01-M01' WHERE id=1;
-- UPDATE machines SET document_no='SMK-ASM-L01-M02' WHERE id=2;
--
-- Leave document_no NULL only for machines you do not want to migrate yet.
