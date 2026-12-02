"""Area-routed Telegram approval bot for SMK-PH Spare Parts Inventory V48.

Connection profiles are configured in Administration -> Telegram Setup. Telegram
API tokens are read from local .env keys TELEGRAM_PROFILE_<profile-id>_BOT_TOKEN;
multiple areas may share one profile, while an area requiring its own bot/group/
service actor should be assigned to a separate profile.
"""
from __future__ import annotations
import logging
import os
import time
from dotenv import load_dotenv
from db import init_db, connect, fetch_all, fetch_one, write_audit
from telegram_config import token_env_key, telegram_api_request, validate_profile
from workflow import decide_engineer_withdrawal_request, release_parts

load_dotenv()
logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
LOG = logging.getLogger('telegram_bot')


class TelegramError(RuntimeError):
    """Telegram API failure with its safe-to-display API error description."""


def api(profile: dict, method: str, payload: dict | None = None):
    try:
        return telegram_api_request(profile['token'], method, payload)
    except RuntimeError as exc:
        raise TelegramError(str(exc)) from None


def is_transient_telegram_error(exc: BaseException) -> bool:
    """Identify transport/rate-limit/server errors that should be retried."""
    message = str(exc).lower()
    return any(marker in message for marker in (
        'cannot connect to telegram api', 'timed out', 'timeout',
        'connection reset', 'connection aborted', 'temporarily unavailable',
        'http 429', 'http 500', 'http 502', 'http 503', 'http 504',
        'winerror 10060', 'winerror 10054', 'winerror 10051',
    ))


def log_telegram_delivery_failure(context: str, exc: BaseException) -> None:
    """Log network outages as retryable warnings, not per-request stack traces."""
    if is_transient_telegram_error(exc):
        LOG.warning('%s: temporary Telegram connection/API issue; the worker will retry: %s', context, exc)
    else:
        LOG.error('%s: %s', context, exc)


def load_profile_records(include_inactive: bool = False) -> list[dict]:
    active_clause = "" if include_inactive else "WHERE pr.active=1"
    return fetch_all(
        "SELECT pr.id,pr.profile_name,pr.chat_id,pr.service_user_id,pr.active,"
        "u.username AS service_username,u.display_name AS service_display_name,u.role AS service_role,u.active AS service_active "
        "FROM telegram_approval_profiles pr JOIN users u ON u.id=pr.service_user_id "
        f"{active_clause} ORDER BY pr.profile_name,pr.id"
    )


def load_area_routes() -> dict[int, int]:
    rows = fetch_all(
        "SELECT tar.area_id,tar.profile_id FROM telegram_area_routes tar "
        "JOIN areas a ON a.id=tar.area_id JOIN telegram_approval_profiles pr ON pr.id=tar.profile_id "
        "WHERE a.active=1 AND pr.active=1"
    )
    return {int(row['area_id']): int(row['profile_id']) for row in rows}


def build_runtime_profiles() -> tuple[dict[int, dict], dict[int, int]]:
    all_profiles = load_profile_records()
    area_routes = load_area_routes()
    routed_profile_ids = set(area_routes.values())
    if not routed_profile_ids:
        raise SystemExit(
            'No active Telegram area routes are configured. Sign in to the Streamlit app as Admin, '
            'open Administration → Telegram Setup, create a connection profile, and assign one or more areas.'
        )

    runtime: dict[int, dict] = {}
    token_owner: dict[str, str] = {}
    profile_by_id = {int(p['id']): p for p in all_profiles}
    for profile_id in sorted(routed_profile_ids):
        row = profile_by_id.get(profile_id)
        if not row:
            raise SystemExit(f'Telegram profile ID {profile_id} is missing or inactive. Check Administration → Telegram Setup.')
        if not int(row.get('service_active') or 0) or str(row.get('service_role') or '').upper() not in ('ENGINEER', 'ADMIN'):
            raise SystemExit(f'Telegram profile {row["profile_name"]!r} must use an active Engineer/Admin service account.')
        token = os.getenv(token_env_key(profile_id), '').strip()
        if not token:
            raise SystemExit(
                f'Telegram profile {row["profile_name"]!r} has no saved bot token. Configure it in Administration → Telegram Setup.'
            )
        if token in token_owner and token_owner[token] != str(profile_id):
            raise SystemExit(
                f'The same Telegram bot token is assigned to multiple profiles ({token_owner[token]} and {profile_id}). '
                'Use one profile for areas sharing the same bot/group/approver, and a different bot token for a separate profile.'
            )
        token_owner[token] = str(profile_id)
        row = dict(row)
        row['id'] = profile_id
        row['token'] = token
        row['chat_id'] = str(row['chat_id']).strip()
        row['service_user_id'] = int(row['service_user_id'])
        try:
            result = validate_profile(token, row['chat_id'])
        except Exception as exc:
            raise SystemExit(f'Telegram profile {row["profile_name"]!r} failed connection validation: {exc}') from None
        row['bot_id'] = result['bot_id']
        row['bot_username'] = result['username']
        LOG.info('Profile %r ready: bot=@%s, group=%r (%s), service user ID=%s',
                 row['profile_name'], row['bot_username'], result['chat_title'], row['chat_id'], row['service_user_id'])
        runtime[profile_id] = row

    # Include active profiles that currently have messages but no current area route, so
    # their existing Telegram messages can still be edited after web-side decisions.
    for row in all_profiles:
        pid = int(row['id'])
        if pid in runtime:
            continue
        token = os.getenv(token_env_key(pid), '').strip()
        if token:
            runtime[pid] = {**row, 'id': pid, 'token': token, 'chat_id': str(row['chat_id']).strip(),
                            'service_user_id': int(row['service_user_id'])}
    return runtime, area_routes


def who(user: dict) -> str:
    name = ' '.join(x for x in [user.get('first_name', ''), user.get('last_name', '')] if x).strip()
    uname = '@' + str(user.get('username')) if user.get('username') else ''
    return f'{name} ({uname}; id={user.get("id")})'.strip()


def keyboard(stage: str, request_no: str):
    if stage == 'PENDING_ENGINEER':
        buttons = [[{'text': 'Approve', 'callback_data': f'a|{request_no}'},
                    {'text': 'Reject', 'callback_data': f'j|{request_no}'}]]
    elif stage == 'APPROVED_AWAITING_RELEASE':
        buttons = [[{'text': 'Confirm Parts Released', 'callback_data': f'r|{request_no}'}]]
    else:
        buttons = []
    return {'inline_keyboard': buttons}


def request_text(r: dict, stage: str) -> str:
    status = {
        'PENDING_ENGINEER': 'PENDING ENGINEER APPROVAL',
        'APPROVED_AWAITING_RELEASE': 'ENGINEER APPROVED — AWAITING PHYSICAL RELEASE',
        'RELEASED': 'PHYSICAL RELEASE RECORDED — AWAITING REQUESTOR CONFIRMATION',
        'COMPLETED': 'COMPLETED', 'REJECTED': 'REJECTED', 'CANCELLED': 'CANCELLED'
    }.get(stage, stage)
    remaining = int(r.get('qty_requested') or 0) - int(r.get('qty_released') or 0)
    item_no = str(r.get('part_no') or '').strip()
    part_model_no = str(r.get('part_number') or '').strip() or 'N/A'
    return (
        'SMK-PH SPARE PARTS REQUEST\n'
        f'Area: {r.get("area_name", r.get("part_area", "Unassigned"))}\n'
        f'Request: {r.get("request_no")}\n'
        f'Item No.: {item_no}\n'
        f'Part No./Model No.: {part_model_no}\n'
        f'Description: {r.get("description", "")}\n'
        f'Quantity requested: {r.get("qty_requested")}\nRemaining to release: {remaining}\n'
        f'Machine: {r.get("machine_no", "")}\nWork order: {r.get("work_order", "") or "N/A"}\n'
        f'Requestor: {r.get("requestor_name", "")}\nReason: {r.get("reason", "")}\n\nStatus: {status}'
    )


def load_request(request_no: str):
    return fetch_one(
        "SELECT r.*,p.part_no,p.part_number,p.description,"
        "COALESCE(p.area_id,(SELECT MIN(a2.id) FROM areas a2 WHERE a2.active=1 AND a2.area_name=p.area AND a2.spare_type=p.spare_type HAVING COUNT(*)=1)) AS area_id,"
        "COALESCE(a.area_name,p.area) AS area_name,u.display_name AS requestor_name "
        "FROM withdrawal_requests r JOIN parts p ON p.id=r.part_id "
        "JOIN users u ON u.id=r.requestor_id LEFT JOIN areas a ON a.id=p.area_id "
        "WHERE r.request_no=%s", (request_no,)
    )


def save_message(request_no: str, profile_id: int, bot_id: int | None, chat_id: str, message_id: int, stage: str):
    conn = connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO telegram_withdrawal_messages(request_no,profile_id,bot_id,chat_id,message_id,stage) "
                "VALUES(%s,%s,%s,%s,%s,%s) ON DUPLICATE KEY UPDATE profile_id=VALUES(profile_id),bot_id=VALUES(bot_id),chat_id=VALUES(chat_id),"
                "message_id=VALUES(message_id),stage=VALUES(stage),updated_at=NOW()",
                (request_no, int(profile_id), int(bot_id) if bot_id else None, str(chat_id), int(message_id), stage)
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def edit_message(request_no: str, stage: str, profiles: dict[int, dict]):
    mapping = fetch_one('SELECT profile_id,bot_id,chat_id,message_id FROM telegram_withdrawal_messages WHERE request_no=%s', (request_no,))
    r = load_request(request_no)
    if not mapping or not mapping.get('message_id') or not r:
        return
    profile_id = int(mapping.get('profile_id') or 0)
    profile = profiles.get(profile_id)
    if not profile:
        return
    # A saved message belongs to the bot identity and group that originally sent it.
    # If a profile's token or group was changed, let the notifier create a fresh message
    # rather than repeatedly trying to edit a message the new bot cannot control.
    if str(mapping.get('chat_id')) != str(profile.get('chat_id')):
        return
    if profile.get('bot_id') and (not mapping.get('bot_id') or int(mapping['bot_id']) != int(profile['bot_id'])):
        return
    markup = keyboard(stage, request_no)
    api(profile, 'editMessageText', {
        'chat_id': mapping['chat_id'], 'message_id': int(mapping['message_id']),
        'text': request_text(r, stage), 'reply_markup': markup
    })
    save_message(request_no, profile_id, profile.get('bot_id') or mapping.get('bot_id'), str(mapping['chat_id']), int(mapping['message_id']), stage)


def notify_pending(profiles: dict[int, dict], routes_by_area: dict[int, int]):
    rows = fetch_all(
        "SELECT r.request_no,COALESCE(p.area_id,(SELECT MIN(a2.id) FROM areas a2 WHERE a2.active=1 AND a2.area_name=p.area AND a2.spare_type=p.spare_type HAVING COUNT(*)=1)) AS area_id "
        "FROM withdrawal_requests r JOIN parts p ON p.id=r.part_id "
        "WHERE r.status='PENDING_ENGINEER' ORDER BY r.created_at"
    )
    for row in rows:
        request_no = str(row['request_no'])
        area_id = int(row['area_id'] or 0)
        profile_id = routes_by_area.get(area_id)
        profile = profiles.get(int(profile_id or 0))
        if not profile:
            continue
        mapping = fetch_one('SELECT profile_id,bot_id,chat_id,stage FROM telegram_withdrawal_messages WHERE request_no=%s', (request_no,))
        if (mapping and int(mapping.get('profile_id') or 0) == int(profile['id'])
                and str(mapping.get('chat_id')) == str(profile['chat_id'])
                and bool(mapping.get('bot_id')) and int(mapping['bot_id']) == int(profile.get('bot_id') or 0)
                and mapping.get('stage') == 'PENDING_ENGINEER'):
            continue
        r = load_request(request_no)
        if not r:
            continue
        try:
            result = api(profile, 'sendMessage', {
                'chat_id': profile['chat_id'], 'text': request_text(r, 'PENDING_ENGINEER'),
                'reply_markup': keyboard('PENDING_ENGINEER', request_no)
            })
            save_message(request_no, int(profile['id']), profile.get('bot_id'), profile['chat_id'], int(result['message_id']), 'PENDING_ENGINEER')
        except TelegramError as exc:
            log_telegram_delivery_failure(f'Could not notify Telegram profile {profile["profile_name"]!r} for request {request_no}', exc)
        except Exception as exc:
            LOG.exception('Unexpected error notifying Telegram profile %r for request %s: %s', profile['profile_name'], request_no, exc)

    # Also route requests already approved on the web when Telegram was not configured yet,
    # or when an area's route changed to a different profile. These need a release-confirmation
    # button even though the engineer decision happened before the new profile existed.
    approved_rows = fetch_all(
        "SELECT r.request_no,COALESCE(p.area_id,(SELECT MIN(a2.id) FROM areas a2 WHERE a2.active=1 AND a2.area_name=p.area AND a2.spare_type=p.spare_type HAVING COUNT(*)=1)) AS area_id "
        "FROM withdrawal_requests r JOIN parts p ON p.id=r.part_id "
        "WHERE r.status='APPROVED_AWAITING_RELEASE' ORDER BY r.updated_at"
    )
    for row in approved_rows:
        request_no = str(row['request_no'])
        profile_id = routes_by_area.get(int(row['area_id'] or 0))
        profile = profiles.get(int(profile_id or 0))
        if not profile:
            continue
        mapping = fetch_one('SELECT profile_id,bot_id,chat_id,stage FROM telegram_withdrawal_messages WHERE request_no=%s', (request_no,))
        if (mapping and int(mapping.get('profile_id') or 0) == int(profile['id'])
                and str(mapping.get('chat_id')) == str(profile['chat_id'])
                and bool(mapping.get('bot_id')) and int(mapping['bot_id']) == int(profile.get('bot_id') or 0)):
            if mapping.get('stage') != 'APPROVED_AWAITING_RELEASE':
                try:
                    edit_message(request_no, 'APPROVED_AWAITING_RELEASE', profiles)
                except TelegramError as exc:
                    log_telegram_delivery_failure(f'Could not update release confirmation message for request {request_no}', exc)
            continue
        r = load_request(request_no)
        if not r:
            continue
        try:
            result = api(profile, 'sendMessage', {
                'chat_id': profile['chat_id'], 'text': request_text(r, 'APPROVED_AWAITING_RELEASE'),
                'reply_markup': keyboard('APPROVED_AWAITING_RELEASE', request_no)
            })
            save_message(request_no, int(profile['id']), profile.get('bot_id'), profile['chat_id'], int(result['message_id']), 'APPROVED_AWAITING_RELEASE')
        except TelegramError as exc:
            log_telegram_delivery_failure(f'Could not notify Telegram release confirmation for profile {profile["profile_name"]!r} request {request_no}', exc)
        except Exception as exc:
            LOG.exception('Unexpected error routing release confirmation for request %s: %s', request_no, exc)

    # Synchronize Telegram messages when a decision/release was performed in the web UI.
    rows = fetch_all(
        "SELECT r.request_no,r.status,t.stage,t.profile_id FROM withdrawal_requests r "
        "JOIN telegram_withdrawal_messages t ON t.request_no=r.request_no "
        "WHERE (r.status='APPROVED_AWAITING_RELEASE' AND t.stage='PENDING_ENGINEER') "
        "OR (r.status IN ('REJECTED','CANCELLED','RELEASED','COMPLETED') AND t.stage IN ('PENDING_ENGINEER','APPROVED_AWAITING_RELEASE')) "
        "LIMIT 100"
    )
    for row in rows:
        if not row.get('profile_id') or int(row['profile_id']) not in profiles:
            continue
        try:
            edit_message(str(row['request_no']), str(row['status']), profiles)
        except TelegramError as exc:
            log_telegram_delivery_failure(f'Could not synchronize Telegram message for request {row["request_no"]}', exc)
        except Exception as exc:
            LOG.exception('Unexpected error synchronizing Telegram message for %s: %s', row['request_no'], exc)


def answer_callback(profile: dict, callback_id: str, text: str, alert=False):
    try:
        api(profile, 'answerCallbackQuery', {'callback_query_id': callback_id, 'text': text[:180], 'show_alert': alert})
    except Exception:
        LOG.exception('Failed to answer Telegram callback for profile %r', profile.get('profile_name'))


def handle_callback(profile: dict, q: dict, profiles: dict[int, dict], routes_by_area: dict[int, int]):
    callback_id = q.get('id', '')
    msg = q.get('message') or {}
    chat = msg.get('chat') or {}
    tg_user = q.get('from') or {}
    if str(chat.get('id')) != str(profile['chat_id']):
        answer_callback(profile, callback_id, 'This button is not valid in the configured group for this profile.', True)
        return
    data = str(q.get('data') or '').split('|', 1)
    if len(data) != 2:
        answer_callback(profile, callback_id, 'Invalid action.', True)
        return
    action, request_no = data
    actor = who(tg_user)
    try:
        r = load_request(request_no)
        if not r:
            raise ValueError('Request no longer exists.')
        request_area_id = int(r.get('area_id') or 0)
        if routes_by_area.get(request_area_id) != int(profile['id']):
            raise PermissionError('This request is not assigned to this Telegram approval profile. Use the group configured for its area.')
        service_user_id = int(profile['service_user_id'])
        service = fetch_one('SELECT id,role,active FROM users WHERE id=%s', (service_user_id,))
        if not service or not int(service.get('active') or 0) or str(service.get('role') or '').upper() not in ('ENGINEER', 'ADMIN'):
            raise RuntimeError(f'Profile {profile["profile_name"]!r} is configured with an inactive or unauthorized service account. Ask Admin to fix Telegram Setup.')
        if action in ('a', 'j'):
            decision = 'APPROVE' if action == 'a' else 'REJECT'
            reason = f'Rejected in Telegram group by {actor}' if decision == 'REJECT' else ''
            decide_engineer_withdrawal_request(
                request_no=request_no, decision=decision, actor_user_id=service_user_id,
                rejection_reason=reason, actor_context=f'TELEGRAM_GROUP profile={profile["profile_name"]}; actor={actor}'
            )
            if decision == 'APPROVE':
                edit_message(request_no, 'APPROVED_AWAITING_RELEASE', profiles)
                answer_callback(profile, callback_id, 'Approved. Physical release confirmation is now available.')
            else:
                edit_message(request_no, 'REJECTED', profiles)
                answer_callback(profile, callback_id, 'Request rejected.')
        elif action == 'r':
            r = load_request(request_no)
            if str(r.get('status') or '').upper() != 'APPROVED_AWAITING_RELEASE':
                raise ValueError(f'Request is no longer awaiting release (status: {r.get("status")}).')
            remaining = int(r['qty_requested']) - int(r['qty_released'])
            if remaining < 1:
                raise ValueError('No remaining quantity to release.')
            status = release_parts(
                request_no=request_no, quantity=remaining, actor_user_id=service_user_id,
                reference_no=request_no, notes=f'Physical release confirmed in Telegram group by {actor}',
                actor_context=f'TELEGRAM_GROUP profile={profile["profile_name"]}; actor={actor}'
            )
            edit_message(request_no, status, profiles)
            answer_callback(profile, callback_id, f'Physical release recorded. Inventory reduced by {remaining}.')
        else:
            raise ValueError('Unknown action.')
    except Exception as exc:
        # Telegram messages can remain visible on several phones after another member
        # has already approved/rejected/released the request. Reload the database's
        # current state and refresh the tracked message so stale inline buttons disappear.
        current = None
        try:
            current = load_request(request_no)
        except Exception as refresh_exc:
            LOG.warning('Could not reload request %s after Telegram action failure: %s', request_no, refresh_exc)

        current_status = str((current or {}).get('status') or '').upper()
        stale_approval = action in ('a', 'j') and current_status and current_status != 'PENDING_ENGINEER'
        stale_release = action == 'r' and current_status and current_status != 'APPROVED_AWAITING_RELEASE'
        if current and (stale_approval or stale_release):
            try:
                if current_status in ('PENDING_ENGINEER', 'APPROVED_AWAITING_RELEASE', 'RELEASED', 'COMPLETED', 'REJECTED', 'CANCELLED'):
                    edit_message(request_no, current_status, profiles)
            except Exception as sync_exc:
                log_telegram_delivery_failure(f'Could not refresh stale Telegram button for request {request_no}', sync_exc)

            if stale_approval:
                message = f'This request was already handled. Current status: {current_status}. The message has been refreshed; no duplicate action was taken.'
                answer_callback(profile, callback_id, message, True)
                LOG.info('Ignored stale Telegram approval click profile=%s request=%s actor=%s current_status=%s',
                         profile.get('profile_name'), request_no, actor, current_status)
                return
            if stale_release:
                message = f'This release action is already complete or no longer available. Current status: {current_status}. Inventory was not changed again.'
                answer_callback(profile, callback_id, message, True)
                LOG.info('Ignored stale Telegram release click profile=%s request=%s actor=%s current_status=%s',
                         profile.get('profile_name'), request_no, actor, current_status)
                return

        answer_callback(profile, callback_id, str(exc), True)
        if is_transient_telegram_error(exc):
            LOG.warning('Telegram action temporarily failed profile=%s request=%s actor=%s error=%s', profile.get('profile_name'), request_no, actor, exc)
        else:
            LOG.warning('Telegram action failed profile=%s request=%s actor=%s error=%s', profile.get('profile_name'), request_no, actor, exc)


def get_offset(profile_id: int, bot_id: int) -> int:
    row = fetch_one("SELECT state_value FROM telegram_bot_state WHERE state_key=%s", (f'update_offset_{int(profile_id)}_{int(bot_id)}',))
    try:
        return int(row['state_value']) if row else 0
    except Exception:
        return 0


def set_offset(profile_id: int, bot_id: int, offset: int):
    conn = connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO telegram_bot_state(state_key,state_value) VALUES(%s,%s) "
                "ON DUPLICATE KEY UPDATE state_value=VALUES(state_value)",
                (f'update_offset_{int(profile_id)}_{int(bot_id)}', str(offset))
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def main():
    init_db()
    profiles, routes_by_area = build_runtime_profiles()
    LOG.info('Area-based Telegram approval worker started for %s profile(s) across %s area route(s).',
             len(set(routes_by_area.values())), len(routes_by_area))
    retry_delay = 5
    while True:
        try:
            notify_pending(profiles, routes_by_area)
            for profile_id in sorted(set(routes_by_area.values())):
                profile = profiles[profile_id]
                offset = get_offset(profile_id, int(profile.get('bot_id') or 0))
                updates = api(profile, 'getUpdates', {'offset': offset, 'timeout': 0, 'allowed_updates': ['callback_query']})
                for upd in updates or []:
                    if upd.get('callback_query'):
                        handle_callback(profile, upd['callback_query'], profiles, routes_by_area)
                    set_offset(profile_id, int(profile.get('bot_id') or 0), int(upd['update_id']) + 1)
            retry_delay = 5
            time.sleep(2)
        except KeyboardInterrupt:
            break
        except TelegramError as exc:
            # A brief company-network/internet outage must not kill the approval worker.
            # Back off gradually rather than writing a full traceback every five seconds.
            if is_transient_telegram_error(exc):
                LOG.warning('Telegram API temporarily unreachable; retrying in %s seconds: %s', retry_delay, exc)
                time.sleep(retry_delay)
                retry_delay = min(retry_delay * 2, 60)
            else:
                LOG.error('Telegram API returned an error; retrying in 15 seconds: %s', exc)
                time.sleep(15)
        except Exception as exc:
            LOG.exception('Unexpected Telegram bot loop error: %s', exc)
            time.sleep(5)


if __name__ == '__main__':
    main()
