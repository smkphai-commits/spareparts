-- SMK QR Machine Checklist - isolated test database
-- IMPORTANT: This is the ONLY database used by this test package.
-- It does NOT use or modify checklist_app.
CREATE DATABASE IF NOT EXISTS smk_checklist_qr_test
  CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

-- Run this script while logged in as MySQL/MariaDB root/admin.
-- The application itself also uses the root account by default.
