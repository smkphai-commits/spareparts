from __future__ import annotations
import os
import re
from pathlib import Path
from contextlib import contextmanager
from datetime import datetime
import pymysql
from pymysql.cursors import DictCursor
from dotenv import load_dotenv

load_dotenv()


SCHEMA = [
"""CREATE TABLE IF NOT EXISTS areas (
 id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
 area_name VARCHAR(120) NOT NULL,
 spare_type VARCHAR(16) NOT NULL DEFAULT 'NORMAL',
 active TINYINT(1) NOT NULL DEFAULT 1,
 created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
 INDEX idx_areas_name_type (area_name, spare_type)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
"""CREATE TABLE IF NOT EXISTS users (
 id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
 username VARCHAR(80) NOT NULL UNIQUE,
 display_name VARCHAR(160) NOT NULL,
 email VARCHAR(254) NULL DEFAULT NULL,
 role VARCHAR(24) NOT NULL,
 password_hash VARCHAR(255) NOT NULL,
 active TINYINT(1) NOT NULL DEFAULT 1,
 must_change_password TINYINT(1) NOT NULL DEFAULT 0,
 area_access_configured TINYINT(1) NOT NULL DEFAULT 0,
 menu_access_configured TINYINT(1) NOT NULL DEFAULT 0,
 created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
 updated_at DATETIME NULL DEFAULT NULL,
 UNIQUE KEY uq_users_email (email(191)),
 INDEX idx_users_role_active (role, active)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
"""CREATE TABLE IF NOT EXISTS user_area_access (
 user_id BIGINT UNSIGNED NOT NULL,
 area_id BIGINT UNSIGNED NOT NULL,
 created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
 PRIMARY KEY (user_id, area_id),
 INDEX idx_user_area_area (area_id),
 CONSTRAINT fk_user_area_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
 CONSTRAINT fk_user_area_area FOREIGN KEY (area_id) REFERENCES areas(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
"""CREATE TABLE IF NOT EXISTS telegram_approval_profiles (
 id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
 profile_name VARCHAR(120) NOT NULL UNIQUE,
 chat_id VARCHAR(64) NOT NULL,
 service_user_id BIGINT UNSIGNED NOT NULL,
 active TINYINT(1) NOT NULL DEFAULT 1,
 created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
 updated_at DATETIME NULL DEFAULT NULL,
 CONSTRAINT fk_telegram_profile_user FOREIGN KEY (service_user_id) REFERENCES users(id),
 INDEX idx_telegram_profile_active (active)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
"""CREATE TABLE IF NOT EXISTS telegram_area_routes (
 area_id BIGINT UNSIGNED NOT NULL PRIMARY KEY,
 profile_id BIGINT UNSIGNED NOT NULL,
 created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
 updated_at DATETIME NULL DEFAULT NULL,
 CONSTRAINT fk_telegram_route_area FOREIGN KEY (area_id) REFERENCES areas(id) ON DELETE CASCADE,
 CONSTRAINT fk_telegram_route_profile FOREIGN KEY (profile_id) REFERENCES telegram_approval_profiles(id) ON DELETE CASCADE,
 INDEX idx_telegram_route_profile (profile_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
"""CREATE TABLE IF NOT EXISTS email_notification_profiles (
 id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
 profile_name VARCHAR(120) NOT NULL UNIQUE,
 release_to TEXT NULL,
 release_cc TEXT NULL,
 adjustment_to TEXT NULL,
 adjustment_cc TEXT NULL,
 out_of_stock_to TEXT NULL,
 out_of_stock_cc TEXT NULL,
 low_stock_to TEXT NULL,
 low_stock_cc TEXT NULL,
 weekly_to TEXT NULL,
 weekly_cc TEXT NULL,
 weekly_day VARCHAR(10) NOT NULL DEFAULT 'MONDAY',
 weekly_time VARCHAR(5) NOT NULL DEFAULT '08:00',
 active TINYINT(1) NOT NULL DEFAULT 1,
 created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
 updated_at DATETIME NULL DEFAULT NULL,
 INDEX idx_email_profile_active (active)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
"""CREATE TABLE IF NOT EXISTS email_area_routes (
 area_id BIGINT UNSIGNED NOT NULL PRIMARY KEY,
 profile_id BIGINT UNSIGNED NOT NULL,
 created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
 updated_at DATETIME NULL DEFAULT NULL,
 CONSTRAINT fk_email_route_area FOREIGN KEY (area_id) REFERENCES areas(id) ON DELETE CASCADE,
 CONSTRAINT fk_email_route_profile FOREIGN KEY (profile_id) REFERENCES email_notification_profiles(id) ON DELETE CASCADE,
 INDEX idx_email_route_profile (profile_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
"""CREATE TABLE IF NOT EXISTS user_menu_access (
 user_id BIGINT UNSIGNED NOT NULL,
 page_key VARCHAR(64) NOT NULL,
 enabled TINYINT(1) NOT NULL DEFAULT 1,
 updated_at DATETIME NULL DEFAULT NULL,
 PRIMARY KEY (user_id, page_key),
 CONSTRAINT fk_user_menu_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
"""CREATE TABLE IF NOT EXISTS parts (
 id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
 part_no VARCHAR(80) NOT NULL UNIQUE,
 description VARCHAR(255) NOT NULL,
 category VARCHAR(100) NOT NULL DEFAULT 'General',
 area VARCHAR(120) NOT NULL DEFAULT 'General',
 area_id BIGINT UNSIGNED NULL,
 spare_type VARCHAR(16) NOT NULL DEFAULT 'NORMAL',
 maker VARCHAR(160) NOT NULL DEFAULT '',
 part_number VARCHAR(180) NOT NULL DEFAULT '',
 machine_used VARCHAR(255) NOT NULL DEFAULT '',
 lead_time VARCHAR(100) NOT NULL DEFAULT '',
 location VARCHAR(100) NOT NULL DEFAULT 'Unassigned',
 qty_on_hand INT NOT NULL DEFAULT 0,
 min_qty INT NOT NULL DEFAULT 0,
 maintaining_qty INT NOT NULL DEFAULT 0,
 order_point INT NOT NULL DEFAULT 0,
 order_quantity INT NOT NULL DEFAULT 0,
 unit_cost DECIMAL(14,2) NOT NULL DEFAULT 0,
 unit_cost_currency VARCHAR(10) NOT NULL DEFAULT 'PHP',
 supplier VARCHAR(200) NOT NULL DEFAULT '',
 remarks TEXT NULL,
 machine_status VARCHAR(40) NOT NULL DEFAULT 'Active',
 active TINYINT(1) NOT NULL DEFAULT 1,
 created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
 updated_at DATETIME NULL DEFAULT NULL,
 INDEX idx_parts_category (category), INDEX idx_parts_area (area), INDEX idx_parts_area_id (area_id), INDEX idx_parts_type (spare_type), INDEX idx_parts_active (active)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
"""CREATE TABLE IF NOT EXISTS part_number_sequences (
 prefix VARCHAR(80) NOT NULL PRIMARY KEY,
 last_value BIGINT UNSIGNED NOT NULL DEFAULT 0,
 updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
"""CREATE TABLE IF NOT EXISTS withdrawal_requests (
 id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
 request_no VARCHAR(40) NOT NULL UNIQUE,
 requestor_id BIGINT UNSIGNED NOT NULL,
 part_id BIGINT UNSIGNED NOT NULL,
 qty_requested INT NOT NULL,
 qty_released INT NOT NULL DEFAULT 0,
 machine_no VARCHAR(120) NOT NULL,
 reason TEXT NOT NULL,
 work_order VARCHAR(120) NOT NULL DEFAULT '',
 status VARCHAR(40) NOT NULL,
 pic_approved_by VARCHAR(254) NULL,
 pic_approved_at DATETIME NULL,
 engineer_approved_by VARCHAR(254) NULL,
 engineer_approved_at DATETIME NULL,
 rejected_stage VARCHAR(24) NULL,
 rejected_by VARCHAR(254) NULL,
 rejected_at DATETIME NULL,
 rejection_reason TEXT NULL,
 requestor_confirmed_by BIGINT UNSIGNED NULL,
 requestor_confirmed_at DATETIME NULL,
 door_unlock_at DATETIME NULL,
 created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
 updated_at DATETIME NULL DEFAULT NULL,
 CONSTRAINT fk_wr_requestor FOREIGN KEY (requestor_id) REFERENCES users(id),
 CONSTRAINT fk_wr_part FOREIGN KEY (part_id) REFERENCES parts(id),
 INDEX idx_wr_status_created (status, created_at), INDEX idx_wr_requestor (requestor_id), INDEX idx_wr_part_status (part_id, status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
"""CREATE TABLE IF NOT EXISTS approval_tokens (
 id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
 request_id BIGINT UNSIGNED NOT NULL,
 stage VARCHAR(24) NOT NULL,
 approver_email VARCHAR(254) NOT NULL,
 token_hash CHAR(64) NOT NULL,
 expires_at DATETIME NOT NULL,
 consumed_at DATETIME NULL,
 decision VARCHAR(12) NULL,
 created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
 CONSTRAINT fk_token_request FOREIGN KEY (request_id) REFERENCES withdrawal_requests(id),
 UNIQUE KEY uq_token_request_stage (request_id, stage),
 INDEX idx_token_expiry (expires_at), INDEX idx_token_approver (approver_email(191))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
"""CREATE TABLE IF NOT EXISTS stock_transactions (
 id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
 part_id BIGINT UNSIGNED NOT NULL,
 request_id BIGINT UNSIGNED NULL,
 movement_type VARCHAR(24) NOT NULL,
 qty INT NOT NULL,
 reference_no VARCHAR(100) NOT NULL DEFAULT '',
 actor_user_id BIGINT UNSIGNED NULL,
 notes TEXT NULL,
 created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
 CONSTRAINT fk_tx_part FOREIGN KEY (part_id) REFERENCES parts(id),
 CONSTRAINT fk_tx_request FOREIGN KEY (request_id) REFERENCES withdrawal_requests(id),
 CONSTRAINT fk_tx_actor FOREIGN KEY (actor_user_id) REFERENCES users(id),
 INDEX idx_tx_created (created_at), INDEX idx_tx_part (part_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
"""CREATE TABLE IF NOT EXISTS audit_log (
 id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
 actor_user_id BIGINT UNSIGNED NULL,
 actor_email VARCHAR(254) NOT NULL DEFAULT '',
 action VARCHAR(80) NOT NULL,
 request_id BIGINT UNSIGNED NULL,
 details TEXT NOT NULL,
 created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
 CONSTRAINT fk_audit_actor FOREIGN KEY (actor_user_id) REFERENCES users(id),
 CONSTRAINT fk_audit_request FOREIGN KEY (request_id) REFERENCES withdrawal_requests(id),
 INDEX idx_audit_created (created_at), INDEX idx_audit_request (request_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
"""CREATE TABLE IF NOT EXISTS processed_email_messages (
 id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
 fingerprint CHAR(64) NOT NULL UNIQUE,
 message_id VARCHAR(998) NOT NULL DEFAULT '',
 sender_email VARCHAR(254) NOT NULL DEFAULT '',
 subject VARCHAR(998) NOT NULL DEFAULT '',
 request_no VARCHAR(40) NOT NULL DEFAULT '',
 stage VARCHAR(24) NOT NULL DEFAULT '',
 decision VARCHAR(12) NOT NULL DEFAULT '',
 result VARCHAR(32) NOT NULL DEFAULT '',
 details VARCHAR(1000) NOT NULL DEFAULT '',
 processed_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
 INDEX idx_processed_at (processed_at), INDEX idx_processed_request (request_no)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
"""CREATE TABLE IF NOT EXISTS email_send_log (
 id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
 recipient VARCHAR(254) NOT NULL DEFAULT '',
 subject VARCHAR(998) NOT NULL DEFAULT '',
 result VARCHAR(24) NOT NULL,
 purpose VARCHAR(40) NOT NULL DEFAULT 'EMAIL',
 request_no VARCHAR(40) NOT NULL DEFAULT '',
 stage VARCHAR(24) NOT NULL DEFAULT '',
 details VARCHAR(1000) NOT NULL DEFAULT '',
 to_recipients TEXT NULL,
 cc_recipients TEXT NULL,
 attachment_names TEXT NULL,
 created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
 INDEX idx_email_send_created (created_at), INDEX idx_email_send_result (result)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
"""CREATE TABLE IF NOT EXISTS email_system_log (
 id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
 event VARCHAR(40) NOT NULL,
 result VARCHAR(24) NOT NULL,
 details VARCHAR(1000) NOT NULL DEFAULT '',
 created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
 INDEX idx_email_system_created (created_at), INDEX idx_email_system_result (result)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
"""CREATE TABLE IF NOT EXISTS stock_alert_state (
 part_id BIGINT UNSIGNED NOT NULL PRIMARY KEY,
 current_status VARCHAR(24) NOT NULL DEFAULT 'OK',
 last_notified_status VARCHAR(24) NOT NULL DEFAULT 'OK',
 transition_key VARCHAR(40) NOT NULL DEFAULT '',
 last_attempt_at DATETIME NULL,
 last_notified_at DATETIME NULL,
 last_error VARCHAR(1000) NOT NULL DEFAULT '',
 updated_at DATETIME NULL DEFAULT NULL,
 CONSTRAINT fk_stock_alert_part FOREIGN KEY (part_id) REFERENCES parts(id),
 INDEX idx_stock_alert_status (current_status, last_notified_status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
"""CREATE TABLE IF NOT EXISTS scheduled_report_log (
 id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
 report_type VARCHAR(30) NOT NULL,
 schedule_key VARCHAR(20) NOT NULL,
 recipient VARCHAR(254) NOT NULL,
 recipient_hash CHAR(64) NOT NULL,
 result VARCHAR(24) NOT NULL,
 details VARCHAR(1000) NOT NULL DEFAULT '',
 attempted_at DATETIME NULL,
 sent_at DATETIME NULL,
 created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
 UNIQUE KEY uq_scheduled_report_delivery (report_type, schedule_key, recipient_hash),
 INDEX idx_scheduled_report_week (report_type, schedule_key), INDEX idx_scheduled_report_result (result)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
"""CREATE TABLE IF NOT EXISTS telegram_withdrawal_messages (
 request_no VARCHAR(40) NOT NULL PRIMARY KEY,
 profile_id BIGINT UNSIGNED NULL,
 bot_id BIGINT UNSIGNED NULL,
 chat_id VARCHAR(40) NOT NULL,
 message_id BIGINT NULL,
 stage VARCHAR(32) NOT NULL DEFAULT 'PENDING_ENGINEER',
 updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
 INDEX idx_telegram_stage (stage)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
"""CREATE TABLE IF NOT EXISTS telegram_bot_state (
 state_key VARCHAR(80) NOT NULL PRIMARY KEY,
 state_value VARCHAR(255) NOT NULL DEFAULT '',
 updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
"""CREATE TABLE IF NOT EXISTS outbound_approval_email_queue (
 id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
 request_no VARCHAR(40) NOT NULL,
 stage VARCHAR(24) NOT NULL DEFAULT 'ENGINEER',
 status VARCHAR(16) NOT NULL DEFAULT 'PENDING',
 attempts INT NOT NULL DEFAULT 0,
 last_error VARCHAR(1000) NOT NULL DEFAULT '',
 next_attempt_at DATETIME NULL,
 created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
 updated_at DATETIME NULL DEFAULT NULL,
 UNIQUE KEY uq_outbound_approval_request_stage (request_no, stage),
 INDEX idx_outbound_approval_queue_due (status, next_attempt_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
]


def _setting(name: str, default: str | None = None) -> str | None:
    value = os.getenv(name, default)
    return value if value is None else value.strip()


def _db_name() -> str:
    name = _setting("DB_NAME", "spare_parts_inventory") or "spare_parts_inventory"
    # Database identifiers cannot be parameterized. Only allow a conservative
    # identifier set before interpolating the name into CREATE DATABASE.
    if not re.fullmatch(r"[A-Za-z0-9_]+", name):
        raise ValueError("DB_NAME may contain only letters, numbers, and underscores.")
    return name


def _connection_options(*, include_database: bool) -> dict:
    options = {
        "host": _setting("DB_HOST", "127.0.0.1"),
        "port": int(_setting("DB_PORT", "3306") or "3306"),
        "user": _setting("DB_USER", "root"),
        "password": _setting("DB_PASSWORD", "") or "",
        "charset": _setting("DB_CHARSET", "utf8mb4"),
        "cursorclass": DictCursor,
        "connect_timeout": 8,
        "read_timeout": 30,
        "write_timeout": 30,
    }
    if include_database:
        options["database"] = _db_name()
    return options


def connect(*, autocommit: bool = False):
    """Connect to the configured application database.

    An empty password is allowed to support local MariaDB configurations like
    the supplied SMK dashboard sample. For a remote server, use a dedicated
    account and strong password according to the site's database policy.
    """
    conn = pymysql.connect(**_connection_options(include_database=True), autocommit=autocommit)
    return conn


@contextmanager
def db_cursor(*, autocommit: bool = False):
    conn = connect(autocommit=autocommit)
    try:
        with conn.cursor() as cur:
            yield conn, cur
        if not autocommit:
            conn.commit()
    except Exception:
        if not autocommit:
            conn.rollback()
        raise
    finally:
        conn.close()



def _ensure_prefix_index(cur, table: str, column: str, index_name: str, *, unique: bool) -> None:
    """Ensure a one-column prefix index compatible with older InnoDB limits.

    If an older installation already has a full-length index over the same
    column, replace that index rather than dropping the table or its data.
    Table/column/index names are internal constants, not user input.
    """
    cur.execute(f"SHOW INDEX FROM `{table}`")
    rows = list(cur.fetchall())
    grouped: dict[str, list[dict]] = {}
    for row in rows:
        grouped.setdefault(str(row.get("Key_name", "")), []).append(row)

    expected_non_unique = 0 if unique else 1
    desired = grouped.get(index_name, [])
    if (
        len(desired) == 1
        and str(desired[0].get("Column_name", "")) == column
        and int(desired[0].get("Sub_part") or 0) == 191
        and int(desired[0].get("Non_unique", 1)) == expected_non_unique
    ):
        return

    # Drop any one-column index on this field that is obsolete, including an
    # inline UNIQUE index typically named after the column. Do not touch the
    # primary key or unrelated/composite indexes.
    for name, parts in grouped.items():
        if name == "PRIMARY":
            continue
        columns = [str(part.get("Column_name", "")) for part in parts]
        indexes_this_column = column in columns
        is_simple_column_index = len(parts) == 1 and columns == [column]
        if indexes_this_column and (is_simple_column_index or name == index_name):
            cur.execute(f"ALTER TABLE `{table}` DROP INDEX `{name}`")

    index_kind = "UNIQUE KEY" if unique else "INDEX"
    cur.execute(
        f"ALTER TABLE `{table}` ADD {index_kind} `{index_name}` (`{column}`(191))"
    )

def init_db() -> None:
    """Create the database and all tables automatically, like the SMK
    Production + Andon application. Safe to call on every application start.

    The DB_USER must be permitted to CREATE DATABASE on first startup. After
    creation, normal schema creation occurs inside the configured database.
    """
    db_name = _db_name()
    admin_conn = pymysql.connect(**_connection_options(include_database=False), autocommit=True)
    try:
        with admin_conn.cursor() as cur:
            cur.execute(
                f"CREATE DATABASE IF NOT EXISTS `{db_name}` "
                "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
            )
    finally:
        admin_conn.close()

    with db_cursor() as (_, cur):
        for statement in SCHEMA:
            cur.execute(statement)

        # Area-based email weekly schedules are profile-specific. When upgrading an older
        # installation, seed the new columns from the former global .env schedule exactly once
        # (only when the columns are first added), so existing profiles retain their old send time.
        cur.execute("SHOW COLUMNS FROM `email_notification_profiles` LIKE 'weekly_day'")
        weekly_day_missing = not cur.fetchone()
        if weekly_day_missing:
            cur.execute("ALTER TABLE `email_notification_profiles` ADD COLUMN `weekly_day` VARCHAR(10) NOT NULL DEFAULT 'MONDAY' AFTER `weekly_cc`")
        cur.execute("SHOW COLUMNS FROM `email_notification_profiles` LIKE 'weekly_time'")
        weekly_time_missing = not cur.fetchone()
        if weekly_time_missing:
            cur.execute("ALTER TABLE `email_notification_profiles` ADD COLUMN `weekly_time` VARCHAR(5) NOT NULL DEFAULT '08:00' AFTER `weekly_day`")
        if weekly_day_missing:
            legacy_day = str(os.getenv('WEEKLY_SUMMARY_DAY', 'MONDAY') or 'MONDAY').strip().upper()
            if legacy_day not in {'MONDAY','TUESDAY','WEDNESDAY','THURSDAY','FRIDAY','SATURDAY','SUNDAY'}:
                legacy_day = 'MONDAY'
            cur.execute("UPDATE `email_notification_profiles` SET `weekly_day`=%s", (legacy_day,))
        if weekly_time_missing:
            legacy_time = str(os.getenv('WEEKLY_SUMMARY_TIME', '08:00') or '08:00').strip()
            try:
                hh, mm = [int(x) for x in legacy_time.split(':', 1)]
                if not (0 <= hh <= 23 and 0 <= mm <= 59):
                    raise ValueError
                legacy_time = f'{hh:02d}:{mm:02d}'
            except Exception:
                legacy_time = '08:00'
            cur.execute("UPDATE `email_notification_profiles` SET `weekly_time`=%s", (legacy_time,))

        # V50 upgrade bridge: users upgrading from a build that still had global
        # recipients must not lose them. Copy legacy values into blank profile fields
        # only; preserve any recipients already configured per profile. Once this is
        # done, the global keys are removed from .env so the profile UI is authoritative.
        cur.execute("SELECT id,release_to,release_cc,adjustment_to,adjustment_cc,out_of_stock_to,out_of_stock_cc,low_stock_to,low_stock_cc,weekly_to,weekly_cc,weekly_day,weekly_time FROM email_notification_profiles ORDER BY id")
        mail_profile_rows_for_migration = cur.fetchall()
        if mail_profile_rows_for_migration:
            legacy_recipient_sources = {
                "release_to": ("RELEASE_NOTIFICATION_EMAILS",),
                "release_cc": ("RELEASE_NOTIFICATION_CC",),
                "adjustment_to": ("STOCK_ADJUSTMENT_ALERT_EMAILS", "STOCK_MOVEMENT_ALERT_EMAILS"),
                "adjustment_cc": ("STOCK_ADJUSTMENT_ALERT_CC", "STOCK_MOVEMENT_ALERT_CC"),
                "out_of_stock_to": ("OUT_OF_STOCK_ALERT_EMAILS",),
                "out_of_stock_cc": ("OUT_OF_STOCK_ALERT_CC",),
                "low_stock_to": ("LOW_STOCK_ALERT_EMAILS",),
                "low_stock_cc": ("LOW_STOCK_ALERT_CC",),
                "weekly_to": ("WEEKLY_SUMMARY_EMAILS",),
                "weekly_cc": ("WEEKLY_SUMMARY_CC",),
            }
            for profile_field, legacy_keys in legacy_recipient_sources.items():
                legacy_values = []
                for legacy_key in legacy_keys:
                    legacy_value = str(os.getenv(legacy_key, "") or "").strip()
                    if legacy_value and legacy_value not in legacy_values:
                        legacy_values.append(legacy_value)
                if not legacy_values:
                    continue
                legacy_value = "; ".join(legacy_values)
                # Profile field names are selected only from the fixed allow-list above.
                cur.execute(
                    f"UPDATE `email_notification_profiles` SET `{profile_field}`=%s WHERE `{profile_field}` IS NULL OR TRIM(`{profile_field}`)=''",
                    (legacy_value,),
                )

            # When profile schedule columns already existed in V47/V48, the simple
            # column-missing migration above would not run. If every profile still has
            # untouched schema defaults, seed the former global weekday/time once before
            # removing those global keys. If any profile has a customized schedule, trust
            # the profile schedules and do not overwrite them.
            schedules_all_default = all(
                str(row.get("weekly_day") or "MONDAY").strip().upper() == "MONDAY"
                and str(row.get("weekly_time") or "08:00").strip() == "08:00"
                for row in mail_profile_rows_for_migration
            )
            if schedules_all_default:
                legacy_day_value = str(os.getenv("WEEKLY_SUMMARY_DAY", "") or "").strip().upper()
                valid_days = {"MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY"}
                if legacy_day_value in valid_days:
                    cur.execute("UPDATE `email_notification_profiles` SET `weekly_day`=%s WHERE `weekly_day`='MONDAY'", (legacy_day_value,))
                legacy_time_value = str(os.getenv("WEEKLY_SUMMARY_TIME", "") or "").strip()
                if legacy_time_value:
                    try:
                        hh, mm = [int(x) for x in legacy_time_value.split(":", 1)]
                        if not (0 <= hh <= 23 and 0 <= mm <= 59):
                            raise ValueError
                        legacy_time_value = f"{hh:02d}:{mm:02d}"
                    except Exception:
                        legacy_time_value = ""
                    if legacy_time_value:
                        cur.execute("UPDATE `email_notification_profiles` SET `weekly_time`=%s WHERE `weekly_time`='08:00'", (legacy_time_value,))

        # Area-based Telegram routing is additive. Telegram API tokens are stored in the local .env
        # under per-profile keys; only non-secret profile/route metadata is stored in the database.
        cur.execute("SHOW COLUMNS FROM `telegram_withdrawal_messages` LIKE 'profile_id'")
        if not cur.fetchone():
            cur.execute("ALTER TABLE `telegram_withdrawal_messages` ADD COLUMN `profile_id` BIGINT UNSIGNED NULL AFTER `request_no`")
        cur.execute("SHOW COLUMNS FROM `telegram_withdrawal_messages` LIKE 'bot_id'")
        if not cur.fetchone():
            cur.execute("ALTER TABLE `telegram_withdrawal_messages` ADD COLUMN `bot_id` BIGINT UNSIGNED NULL AFTER `profile_id`")

        # Requestor receipt confirmation is additive; existing request and inventory data is preserved.
        cur.execute("SHOW COLUMNS FROM `withdrawal_requests` LIKE 'requestor_confirmed_by'")
        if not cur.fetchone():
            cur.execute("ALTER TABLE `withdrawal_requests` ADD COLUMN `requestor_confirmed_by` BIGINT UNSIGNED NULL AFTER `rejection_reason`")
        cur.execute("SHOW COLUMNS FROM `withdrawal_requests` LIKE 'requestor_confirmed_at'")
        if not cur.fetchone():
            cur.execute("ALTER TABLE `withdrawal_requests` ADD COLUMN `requestor_confirmed_at` DATETIME NULL AFTER `requestor_confirmed_by`")

        cur.execute("SHOW COLUMNS FROM `withdrawal_requests` LIKE 'door_unlock_at'")
        if not cur.fetchone():
            cur.execute("ALTER TABLE `withdrawal_requests` ADD COLUMN `door_unlock_at` DATETIME NULL AFTER `requestor_confirmed_at`")

        # Final receipt acknowledgement is the end of the withdrawal workflow. Migrate
        # older records where receipt was already confirmed but status remained RELEASED.
        cur.execute("UPDATE `withdrawal_requests` SET `status`='COMPLETED', `updated_at`=NOW() WHERE `status`='RELEASED' AND `requestor_confirmed_at` IS NOT NULL")

        # User email is optional. Multiple accounts may now have no email; MySQL unique
        # indexes allow multiple NULL values while preserving uniqueness for actual emails.
        cur.execute("SHOW COLUMNS FROM `users` LIKE 'email'")
        email_column = cur.fetchone()
        if email_column and (str(email_column.get("Null", "")).upper() != "YES" or email_column.get("Default") is not None):
            cur.execute("ALTER TABLE `users` MODIFY COLUMN `email` VARCHAR(254) NULL DEFAULT NULL")

        # Add bootstrap-password enforcement for existing installations.
        cur.execute("SHOW COLUMNS FROM `users` LIKE 'must_change_password'")
        if not cur.fetchone():
            cur.execute("ALTER TABLE `users` ADD COLUMN `must_change_password` TINYINT(1) NOT NULL DEFAULT 0 AFTER `active`")

        # Per-user area assignments and sidebar page access are additive; existing accounts
        # receive the full existing area set once, preserving behavior until Admin narrows access.
        cur.execute("SHOW COLUMNS FROM `users` LIKE 'area_access_configured'")
        if not cur.fetchone():
            cur.execute("ALTER TABLE `users` ADD COLUMN `area_access_configured` TINYINT(1) NOT NULL DEFAULT 0 AFTER `must_change_password`")
        cur.execute("SHOW COLUMNS FROM `users` LIKE 'menu_access_configured'")
        if not cur.fetchone():
            cur.execute("ALTER TABLE `users` ADD COLUMN `menu_access_configured` TINYINT(1) NOT NULL DEFAULT 0 AFTER `area_access_configured`")

        cur.execute("SHOW COLUMNS FROM `areas` LIKE 'spare_type'")
        if not cur.fetchone():
            cur.execute("ALTER TABLE `areas` ADD COLUMN `spare_type` VARCHAR(16) NOT NULL DEFAULT 'NORMAL' AFTER `area_name`")
        cur.execute("UPDATE `areas` SET `spare_type`='NORMAL' WHERE `spare_type` IS NULL OR UPPER(`spare_type`) NOT IN ('NORMAL','CRITICAL')")
        # Older installs had UNIQUE(area_name). Remove only single-column unique indexes so
        # normal/critical areas (and same-name areas) can coexist.
        cur.execute("SHOW INDEX FROM `areas`")
        area_index_rows = list(cur.fetchall())
        grouped_area_indexes = {}
        for idx_row in area_index_rows:
            grouped_area_indexes.setdefault(str(idx_row.get('Key_name','')), []).append(idx_row)
        for idx_name, idx_parts in grouped_area_indexes.items():
            cols = [str(z.get('Column_name','')) for z in idx_parts]
            if idx_name != 'PRIMARY' and len(idx_parts) == 1 and cols == ['area_name'] and int(idx_parts[0].get('Non_unique', 1)) == 0:
                cur.execute(f"ALTER TABLE `areas` DROP INDEX `{idx_name}`")
        cur.execute("SHOW INDEX FROM `areas`")
        area_index_names = {str(z.get('Key_name','')) for z in cur.fetchall()}
        if 'idx_areas_name_type' not in area_index_names:
            cur.execute("ALTER TABLE `areas` ADD INDEX `idx_areas_name_type` (`area_name`, `spare_type`)")

        cur.execute("CREATE TABLE IF NOT EXISTS `user_area_access` (user_id BIGINT UNSIGNED NOT NULL, area_id BIGINT UNSIGNED NOT NULL, created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(user_id, area_id), INDEX idx_user_area_area (area_id), CONSTRAINT fk_user_area_user FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE, CONSTRAINT fk_user_area_area FOREIGN KEY(area_id) REFERENCES areas(id) ON DELETE CASCADE) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci")
        cur.execute("CREATE TABLE IF NOT EXISTS `user_menu_access` (user_id BIGINT UNSIGNED NOT NULL, page_key VARCHAR(64) NOT NULL, enabled TINYINT(1) NOT NULL DEFAULT 1, updated_at DATETIME NULL DEFAULT NULL, PRIMARY KEY(user_id, page_key), CONSTRAINT fk_user_menu_user FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci")

        # Add area/legacy-export fields to existing installations without dropping data.
        cur.execute("SHOW COLUMNS FROM `parts`")
        existing_part_columns = {str(row.get("Field", "")) for row in cur.fetchall()}
        part_additions = {
            "area": "VARCHAR(120) NOT NULL DEFAULT 'General'",
            "area_id": "BIGINT UNSIGNED NULL",
            "spare_type": "VARCHAR(16) NOT NULL DEFAULT 'NORMAL'",
            "maker": "VARCHAR(160) NOT NULL DEFAULT ''",
            "part_number": "VARCHAR(180) NOT NULL DEFAULT ''",
            "machine_used": "VARCHAR(255) NOT NULL DEFAULT ''",
            "lead_time": "VARCHAR(100) NOT NULL DEFAULT ''",
            "maintaining_qty": "INT NOT NULL DEFAULT 0",
            "order_point": "INT NOT NULL DEFAULT 0",
            "order_quantity": "INT NOT NULL DEFAULT 0",
            "unit_cost_currency": "VARCHAR(10) NOT NULL DEFAULT 'PHP'",
            "remarks": "TEXT NULL",
            "machine_status": "VARCHAR(40) NOT NULL DEFAULT 'Active'",
        }
        for column_name, column_definition in part_additions.items():
            if column_name not in existing_part_columns:
                cur.execute(f"ALTER TABLE `parts` ADD COLUMN `{column_name}` {column_definition}")
        cur.execute("SHOW INDEX FROM `parts`")
        existing_part_indexes = {str(row.get("Key_name", "")) for row in cur.fetchall()}
        for index_name, expression in (("idx_parts_area", "`area`"), ("idx_parts_area_id", "`area_id`"), ("idx_parts_type", "`spare_type`")):
            if index_name not in existing_part_indexes:
                cur.execute(f"ALTER TABLE `parts` ADD INDEX `{index_name}` ({expression})")
        # Ensure a starter area exists without generating duplicate rows on every startup.
        cur.execute("SELECT id FROM `areas` WHERE `area_name`='General' AND `spare_type`='NORMAL' LIMIT 1")
        if not cur.fetchone():
            cur.execute("INSERT INTO `areas` (`area_name`,`spare_type`) VALUES ('General','NORMAL')")
        cur.execute("UPDATE `parts` SET `area`='General' WHERE `area` IS NULL OR TRIM(`area`)=''")
        cur.execute("UPDATE `parts` SET `spare_type`='NORMAL' WHERE `spare_type` IS NULL OR UPPER(`spare_type`) NOT IN ('NORMAL','CRITICAL')")
        # Backfill each legacy part to the exact area-type record. This permits duplicate
        # names while keeping every part and account assigned to a stable area ID.
        cur.execute("SELECT DISTINCT TRIM(`area`) AS area_name, UPPER(`spare_type`) AS spare_type FROM `parts` WHERE `area_id` IS NULL OR `area_id`=0")
        missing_pairs = list(cur.fetchall())
        for pair in missing_pairs:
            pair_name = (str(pair.get('area_name') or 'General').strip() or 'General')[:120]
            pair_type = str(pair.get('spare_type') or 'NORMAL').upper()
            if pair_type not in ('NORMAL','CRITICAL'):
                pair_type = 'NORMAL'
            cur.execute("SELECT id FROM `areas` WHERE `area_name`=%s AND `spare_type`=%s ORDER BY id LIMIT 1", (pair_name, pair_type))
            area_row = cur.fetchone()
            if not area_row:
                cur.execute("INSERT INTO `areas` (`area_name`,`spare_type`) VALUES (%s,%s)", (pair_name, pair_type))
                area_id = cur.lastrowid
            else:
                area_id = int(area_row['id'])
            cur.execute("UPDATE `parts` SET `area_id`=%s, `area`=%s, `spare_type`=%s WHERE (`area_id` IS NULL OR `area_id`=0) AND `area`=%s AND UPPER(`spare_type`)=%s", (area_id, pair_name, pair_type, pair_name, pair_type))
        # For existing accounts, initially grant current areas once to preserve prior visibility.
        cur.execute("SELECT id FROM users WHERE area_access_configured=0")
        unconfigured_area_users = [int(r['id']) for r in cur.fetchall()]
        if unconfigured_area_users:
            cur.execute("SELECT id FROM areas WHERE active=1")
            active_area_ids = [int(r['id']) for r in cur.fetchall()]
            for old_user_id in unconfigured_area_users:
                for old_area_id in active_area_ids:
                    cur.execute("INSERT IGNORE INTO user_area_access (user_id, area_id) VALUES (%s,%s)", (old_user_id, old_area_id))
                cur.execute("UPDATE users SET area_access_configured=1 WHERE id=%s", (old_user_id,))
        # The PIC approval stage is retired. Keep outstanding requests and advance
        # them to the engineer stage rather than dropping or cancelling them.
        cur.execute("UPDATE `withdrawal_requests` SET `status`='PENDING_ENGINEER', `updated_at`=NOW() WHERE `status`='PENDING_PIC'")

        # Compatibility migration for legacy MySQL/MariaDB versions. Older
        # engines allow only one TIMESTAMP column per table to use
        # CURRENT_TIMESTAMP in DEFAULT/ON UPDATE clauses. Keep created_at as
        # the automatic TIMESTAMP and maintain updated_at explicitly in writes.
        # These ALTERs preserve existing column values and do not drop tables.
        for table in ("users", "parts", "withdrawal_requests"):
            cur.execute(f"SHOW COLUMNS FROM `{table}` LIKE 'updated_at'")
            column = cur.fetchone()
            if not column:
                cur.execute(f"ALTER TABLE `{table}` ADD COLUMN `updated_at` DATETIME NULL DEFAULT NULL")
                continue
            column_type = str(column.get("Type", "")).lower()
            nullable = str(column.get("Null", "")).upper() == "YES"
            default_value = column.get("Default")
            extra = str(column.get("Extra", "")).lower()
            if not column_type.startswith("datetime") or not nullable or default_value is not None or "on update" in extra:
                cur.execute(f"ALTER TABLE `{table}` MODIFY COLUMN `updated_at` DATETIME NULL DEFAULT NULL")

        # Legacy InnoDB installations often have a 767-byte index-key limit.
        # A full utf8mb4 VARCHAR(254) index needs up to 1016 bytes, so index
        # email columns by a 191-character prefix (764 bytes max). This is
        # safe for normal email addresses and compatible with older servers.
        _ensure_prefix_index(cur, "users", "email", "uq_users_email", unique=True)
        _ensure_prefix_index(cur, "approval_tokens", "approver_email", "idx_token_approver", unique=False)

        # Add email diagnostics columns to existing installations without dropping logs.
        cur.execute("SHOW COLUMNS FROM `email_send_log`")
        existing_email_log_columns = {str(row.get("Field", "")) for row in cur.fetchall()}
        email_log_additions = {
            "purpose": "VARCHAR(40) NOT NULL DEFAULT 'EMAIL'",
            "request_no": "VARCHAR(40) NOT NULL DEFAULT ''",
            "stage": "VARCHAR(24) NOT NULL DEFAULT ''",
            "to_recipients": "TEXT NULL",
            "cc_recipients": "TEXT NULL",
            "attachment_names": "TEXT NULL",
        }
        for column_name, column_definition in email_log_additions.items():
            if column_name not in existing_email_log_columns:
                cur.execute(f"ALTER TABLE `email_send_log` ADD COLUMN `{column_name}` {column_definition}")
        cur.execute("SHOW INDEX FROM `email_send_log`")
        email_log_indexes = {str(row.get("Key_name", "")) for row in cur.fetchall()}
        if "idx_email_send_result" not in email_log_indexes:
            cur.execute("ALTER TABLE `email_send_log` ADD INDEX `idx_email_send_result` (`result`)")

        # When door control is first enabled, enroll currently approved-but-not-yet-released
        # requests so a completed newer request cannot lock the door while one of these
        # existing approvals is still waiting. Historical RELEASED requests are not enrolled.
        door_enabled = str(os.getenv("ARDUINO_DOOR_ENABLED", "0")).strip().lower() in ("1", "true", "yes", "on", "enabled")
        door_base_url = os.getenv("ARDUINO_DOOR_BASE_URL", "").strip()
        door_api_key = os.getenv("ARDUINO_DOOR_API_KEY", "").strip()
        if door_enabled and door_base_url.startswith(("http://", "https://")) and len(door_api_key) >= 32 and not door_api_key.lower().startswith("replace-"):
            cur.execute("UPDATE `withdrawal_requests` SET `door_unlock_at`=COALESCE(`door_unlock_at`,NOW()) WHERE `status`='APPROVED_AWAITING_RELEASE' AND `door_unlock_at` IS NULL")

    # V50: once any legacy weekly schedule has been migrated into each profile's
    # weekly_day/weekly_time columns, remove obsolete global recipient and schedule
    # keys from .env and the process environment. Notification categories 2–5 are
    # profile-only; they must never be configurable through a global Mail Setup.
    legacy_mail_keys = {
        "RELEASE_NOTIFICATION_EMAILS", "RELEASE_NOTIFICATION_CC",
        "STOCK_ADJUSTMENT_ALERT_EMAILS", "STOCK_ADJUSTMENT_ALERT_CC",
        "STOCK_MOVEMENT_ALERT_EMAILS", "STOCK_MOVEMENT_ALERT_CC",
        "LOW_STOCK_ALERT_EMAILS", "LOW_STOCK_ALERT_CC",
        "OUT_OF_STOCK_ALERT_EMAILS", "OUT_OF_STOCK_ALERT_CC",
        "WEEKLY_SUMMARY_EMAILS", "WEEKLY_SUMMARY_CC", "WEEKLY_SUMMARY_AREA_IDS",
        "WEEKLY_SUMMARY_DAY", "WEEKLY_SUMMARY_TIME",
    }
    from env_settings import remove_env_settings
    if mail_profile_rows_for_migration:
        try:
            remove_env_settings(Path(__file__).resolve().with_name(".env"), legacy_mail_keys)
        except Exception as exc:
            # Do not fail database/app startup if .env is read-only. Notification code
            # continues to use profile data only and never falls back to these keys.
            print(f"[V50] Could not remove retired global mail keys from .env: {type(exc).__name__}: {exc}")
        for legacy_key in legacy_mail_keys:
            os.environ.pop(legacy_key, None)
    else:
        # Retain old values until at least one profile exists, so first-run setup can
        # migrate them into the first profile instead of silently discarding recipients.
        print("[V50] No email profiles exist yet; legacy mail settings are retained for one-time migration when a profile is created.")


def fetch_all(sql: str, params: tuple = ()) -> list[dict]:
    with db_cursor(autocommit=True) as (_, cur):
        cur.execute(sql, params)
        return list(cur.fetchall())


def fetch_one(sql: str, params: tuple = ()) -> dict | None:
    with db_cursor(autocommit=True) as (_, cur):
        cur.execute(sql, params)
        return cur.fetchone()


def write_audit(cur, action: str, details: str, *, actor_user_id: int | None = None, actor_email: str = "", request_id: int | None = None) -> None:
    cur.execute(
        "INSERT INTO audit_log (actor_user_id, actor_email, action, request_id, details) VALUES (%s,%s,%s,%s,%s)",
        (actor_user_id, actor_email, action, request_id, details[:1000]),
    )


def available_qty(cur, part_id: int, *, lock_part: bool = False) -> int:
    cur.execute("SELECT qty_on_hand FROM parts WHERE id=%s" + (" FOR UPDATE" if lock_part else ""), (part_id,))
    part = cur.fetchone()
    if not part:
        raise ValueError("Part was not found.")
    cur.execute(
        "SELECT COALESCE(SUM(qty_requested - qty_released), 0) AS reserved "
        "FROM withdrawal_requests WHERE part_id=%s AND status IN ('PENDING_ENGINEER','APPROVED_AWAITING_RELEASE')",
        (part_id,),
    )
    reserved = int(cur.fetchone()["reserved"] or 0)
    return int(part["qty_on_hand"]) - reserved
