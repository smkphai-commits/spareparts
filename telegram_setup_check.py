"""Diagnose database-configured Telegram approval profiles without changing stock."""
from __future__ import annotations
import os
from pathlib import Path
from dotenv import load_dotenv
from db import init_db, fetch_all, fetch_one
from telegram_config import token_env_key, validate_profile

load_dotenv(Path(__file__).resolve().with_name('.env'))


def fail(message: str, code: int = 1):
    print(f'\nFAILED: {message}')
    raise SystemExit(code)


def main():
    print('SMK-PH area-based Telegram setup diagnostic')
    try:
        init_db()
    except Exception as exc:
        fail(f'Could not initialize/connect to the configured database: {type(exc).__name__}: {exc}\nCheck DB settings in .env.')

    profiles = fetch_all(
        "SELECT DISTINCT tp.id,tp.profile_name,tp.chat_id,tp.service_user_id,tp.active "
        "FROM telegram_approval_profiles tp JOIN telegram_area_routes tar ON tar.profile_id=tp.id "
        "JOIN areas a ON a.id=tar.area_id WHERE tp.active=1 AND a.active=1 ORDER BY tp.id"
    )
    if not profiles:
        fail('No active Telegram connection profiles are assigned to active areas. Sign in as Admin → Administration → Telegram Setup, create profile(s), then assign area routes.')

    area_counts = {int(r['id']): int(r['n']) for r in fetch_all(
        "SELECT profile_id AS id,COUNT(*) AS n FROM telegram_area_routes tar JOIN areas a ON a.id=tar.area_id "
        "WHERE a.active=1 GROUP BY profile_id"
    )}
    token_to_profile = {}
    failed = False
    for profile in profiles:
        pid = int(profile['id'])
        token = os.getenv(token_env_key(pid), '').strip()
        print(f"\nProfile: {profile['profile_name']} (ID {pid}); group={profile['chat_id']}; routed active areas={area_counts.get(pid, 0)}")
        if not token:
            print(f"FAILED: Missing token in local .env key {token_env_key(pid)}. Enter the token in Administration → Telegram Setup.")
            failed = True
            continue
        if token in token_to_profile:
            print(f"FAILED: Same bot token is assigned to both {token_to_profile[token]!r} and {profile['profile_name']!r}. Reuse one profile for shared areas, and use a different bot token for a separate bot.")
            failed = True
            continue
        token_to_profile[token] = profile['profile_name']
        try:
            check = validate_profile(token, str(profile['chat_id']))
            print(f"PASS: @{check['username']} can access group {check['chat_title']!r}; membership={check['membership']}.")
        except Exception as exc:
            print(f'FAILED: {exc}')
            failed = True
        service = fetch_one('SELECT username,display_name,role,active FROM users WHERE id=%s', (int(profile['service_user_id']),))
        if not service or not int(service.get('active') or 0) or str(service.get('role') or '').upper() not in ('ENGINEER', 'ADMIN'):
            print('FAILED: Profile system approval account must be an active Engineer/Admin. Fix it in Administration → Telegram Setup.')
            failed = True
        else:
            print(f"PASS: system approval account {service['display_name']} ({service['role']}; ID {profile['service_user_id']}).")
    if failed:
        raise SystemExit(1)
    print('\nPASS: all active routed Telegram profiles passed setup checks.')
    print('Now run START_TELEGRAM_BOT.bat and create a test withdrawal request in each routed area.')


if __name__ == '__main__':
    main()
