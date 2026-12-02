# SMK Digital Machine Maintenance Checklist — Daily Telegram Notifications

This guide covers the bot, group membership and permissions, group Chat ID, token verification, test message, and scheduled report. Follow the steps in order. **HTTP 404 is normally a bot-token/API URL problem, not a group permission problem.** A group permission or membership problem more commonly returns HTTP 403.

## 1. Create a new bot with BotFather

1. Open Telegram and search for the verified **@BotFather** account.
2. Send `/newbot` and follow its prompts. Choose a display name and a unique username ending in `bot`.
3. Copy the API token BotFather returns. Treat it like a password.
4. The token normally looks like a numeric bot ID, a colon, and a long string, for example `123456789:AA...`. The example is fake; use your own token.
5. In the SMK Admin page, enter **only the token itself**. Do not enter `@botusername`, a `t.me` link, the full API URL, an extra `bot` prefix, quotation marks, or spaces.

### If you get HTTP 404 again

A 404 from `https://api.telegram.org/bot<TOKEN>/getMe` or `sendMessage` almost always means the token is wrong, incomplete, copied with extra characters, or the URL was assembled incorrectly. It is not fixed by changing group permissions.

1. Return to @BotFather and copy the current token again. If you regenerated/revoked a token, the old one no longer works.
2. Paste it into a plain text editor temporarily and check there are no spaces, line breaks, quotes, or hidden extra text. Do not share the token with anyone.
3. In the Admin page, paste the token into **Telegram Bot Token** and click **Save Telegram Notification Settings**.
4. Click **Verify Bot Token**. A successful result displays the bot username and ID. This test uses Telegram's `getMe` method and does not need the group Chat ID.
5. If verification still gives 404, replace the token with the exact current token from @BotFather. Do not append `/getMe` to the token field.

For a manual check only, replace `PASTE_TOKEN_HERE` with the token in this URL and open it in a browser: `https://api.telegram.org/botPASTE_TOKEN_HERE/getMe`. Expect JSON containing `"ok": true` and the bot's username. Do not send anyone a screenshot that exposes the token or the full URL.

## 2. Create the target group and add the bot

1. In Telegram, create a new private group for the checklist reports (or open the intended existing group).
2. Open the group, tap/click its title to open **Group Info**, then choose **Add Members** (sometimes shown as **Add member**).
3. Search for the exact bot username you created with BotFather and add it. Check the spelling carefully; a similarly named bot is not your bot.
4. Confirm the bot appears in the group's member list. If it is not listed, it has not been added successfully.

### Check or change the bot's group permissions

1. Open **Group Info → Edit/Manage Group → Permissions**. The wording varies between Telegram Desktop, Android, and iOS.
2. Check that members are allowed to **Send Messages**. If sending messages is disabled for members, the bot may be blocked too.
3. If the group uses restricted members, open **Group Info → Members**, select the bot, and inspect its permissions/restrictions. Remove a restriction that prevents sending messages.
4. If your group's settings require administrator status for posting, promote the bot via **Group Info → Administrators → Add Administrator**, select your bot, and enable only the permissions needed to send messages/post. Full administrator rights are not normally required for a regular group where members can send messages.
5. Save the permission changes. Make sure the bot has not been removed or banned.

A token verification success proves only that the token is valid; it does not prove the bot is in the group or can post there.

## 3. Get the correct numeric group Chat ID

1. Ensure the bot is a member of the exact target group.
2. In that group, send a fresh message such as `/start@YourExactBotUsername` (replace it with the real username) or `/test@YourExactBotUsername`. A command addressed to the bot can be useful if group privacy mode is enabled.
3. Open this URL, replacing `PASTE_TOKEN_HERE` with the same current BotFather token: `https://api.telegram.org/botPASTE_TOKEN_HERE/getUpdates`.
4. In the JSON, find the update for the message you just sent. Read `message` → `chat` → `id`. If the update is a membership event instead, `my_chat_member` → `chat` → `id` can identify the group.
5. Copy that numeric ID into the Admin field **Telegram Group Chat ID**. Group IDs are negative; supergroup IDs commonly start with `-100`. Use the ID exactly as returned.

Do **not** use `update_id`, your personal/private chat ID, the group title, the bot username, or an invite link.

### If `getUpdates` returns `{"ok":true,"result":[]}` or no group message

- Send another fresh group command/message after adding the bot, then reload `getUpdates`.
- Make sure you are checking the correct bot token and the correct group.
- Stop any other app/script that is polling this bot's `getUpdates` while discovering the ID; another poller may consume the pending update. The SMK notification sender itself does not poll updates; it only calls `sendMessage`.
- If needed, remove and re-add the bot to the group, confirm it is a member, then send a fresh command.

## 4. Configure and test the SMK application

1. Extract the revised ZIP into your existing project folder, preserving your server/database settings.
2. Start the SMK Digital Machine Maintenance Checklist and log in with an Admin account.
3. Open **Admin → Telegram Notifications**.
4. Enter the BotFather token and numeric group Chat ID. Do not enter the token in any group or chat.
5. Choose the daily send time in 24-hour `HH:MM` format using the Windows server's local time (for example `17:00`).
6. Tick the Areas to include in the report.
7. Tick **Enable daily scheduled notification** and click **Save Telegram Notification Settings**.
8. Click **Verify Bot Token**. Wait for a successful response showing the bot username. If it fails with 404, fix the token before troubleshooting the group.
9. Click **Send Test Message Now**. Check that the test message appears in the exact target group.
10. If token verification succeeds but test sending fails, use the API error to diagnose the next step:
    - **400 Bad Request / chat not found**: wrong Chat ID, bot is not in that group, or the ID was copied incorrectly.
    - **403 Forbidden / bot was blocked / not enough rights**: add the bot to the target group and check member restrictions and Send Messages permission.
    - **404 Not Found**: re-copy the token; this is not a group-permission fix.

## 5. Keep the daily scheduler running

The Streamlit UI does not run the daily background schedule by itself. On the Windows server, run `run_telegram_notifications.bat` from the extracted project folder and keep it running. It uses `venv\Scripts\python.exe` if that virtual environment exists, otherwise it uses the system `python` command.

For unattended operation, create a Windows Task Scheduler task that starts `run_telegram_notifications.bat` when the server starts. Set **Run whether user is logged on or not** if appropriate for your environment. Confirm the task's working folder points to the project directory and the server has network access to `api.telegram.org`.

The database-polled worker reloads the saved settings every 15 seconds and checks the configured server-local clock against the scheduled `HH:MM` slot. It records the successful date and scheduled time to prevent duplicate sends for the same slot. Keep the BAT window open (or run it through Windows Task Scheduler). The window should show startup, configuration, heartbeat, send-attempt, success, and error entries. The worker also writes a rotating file log named `telegram_notifications.log` in the project folder and stores events in the database for **Admin → Telegram Notifications → Notification Activity Logs**. Admin logs can be refreshed and exported to CSV.

Heartbeat logs are diagnostic only; delivery does not depend on a heartbeat event. The worker checks the saved schedule continuously, and after a successful send it suppresses repeats for that same date/time slot. If the Admin schedule is changed to a different time later that same day, the new time is treated as a new slot and remains eligible to send. If no heartbeat appears in Admin, check the BAT window for startup/database errors, verify that it was launched from this exact project folder, and ensure it uses the same `.env`/database configuration as the Streamlit app. After editing settings, the running worker reloads the saved settings automatically. If a send attempt fails, it is logged and retried on a later minute after the scheduled time until a successful send is recorded. Keep the Windows server clock and time zone correct.

## 6. Message meaning

Example:

`Area: Area 1`

`Line: Line 01 (9/9) checked by technician (0/9) confirmed by engineer`

- `9/9 checked by technician`: 9 of 9 active physical machine instances assigned to the Line have a checklist submission dated today.
- `0/9 confirmed by engineer`: 0 of those 9 instances have a latest submission whose status is `confirmed` today.
- Only the Areas selected in Admin are included. Each selected Area includes its active Lines.
- A Line with no active machine instances reports a total of zero.

## Troubleshooting quick reference

| Error / symptom | Likely cause | Action |
|---|---|---|
| HTTP 404 Not Found | Invalid, incomplete, revoked, or malformed bot token/API URL | Re-copy token from @BotFather and use **Verify Bot Token**. |
| HTTP 401 Unauthorized | Token rejected | Re-copy the current token from @BotFather. |
| HTTP 400 chat not found | Wrong Chat ID or bot not a member of the group | Re-check the numeric `message.chat.id` and add bot to the exact group. |
| HTTP 403 Forbidden | Bot blocked, restricted, or not allowed to post | Check group membership, member restrictions, and Send Messages permission. |
| No update from `getUpdates` | No fresh bot-addressed message, wrong bot/group, or another poller consumed update | Send `/start@YourExactBotUsername`, stop other pollers temporarily, then fetch updates again. |
| Test message works but scheduled report does not | Scheduler not running, notifications disabled, no Areas selected, wrong time zone, or worker uses another database configuration | Start the BAT worker, confirm the `WORKER_STARTED` and `SCHEDULER_HEARTBEAT` entries in Admin, check saved settings and server clock. |
| No CMD output or no Admin scheduler logs | BAT not running, wrong project folder, Python/database startup error, or worker connected to a different database | Run `run_telegram_notifications.bat` from the project folder; inspect the console and `telegram_notifications.log`; compare `.env` database settings with the Streamlit app. |


## v63 scheduler troubleshooting and Admin logs

- Keep `run_telegram_notifications.bat` open on the server. The worker is a separate process from Streamlit; enabling the checkbox alone does not start it.
- The console and `telegram_notifications.log` should immediately show `WORKER_STARTED`, `SCHEDULER_HEARTBEAT`, and `CONFIG_LOADED`. If the window closes or no startup line appears, read the Python/import/database error shown in that window.
- In Admin → Telegram Notifications, use Refresh Notification Logs. `CONFIG_LOADED` shows the worker's actual enabled setting, send time, selected Area IDs, whether a Chat ID is configured, and last sent date. Heartbeats occur about once per minute.
- `SEND_ATTEMPT`, `SEND_SUCCESS`, and `SEND_FAILED` explain what happened at the scheduled time. After a failed send, the worker retries on a later minute while the report remains due.
- The schedule uses the Windows/server local clock. Keep the computer awake and do not close the scheduler window. Confirm the worker is using the same project folder and `.env` database settings as Streamlit.
- If the Admin tab shows `Unable to preload CSS for ... DataFrame...css` after updating, hard-refresh the page with Ctrl+F5. If it persists, close the browser tab, clear cached site files for the local app, and reopen `https://SERVER-IP:8502`. The Telegram activity log display no longer uses `st.dataframe`; other Admin functions may still use Streamlit's data editor component.


## v64 schedule-slot reliability fix

- The worker polls the database every 15 seconds, just like a persistent schedule runner, and compares the current server-local `HH:MM` against the saved target time. It does not schedule a one-time in-memory timer based on when the Admin form was saved.
- The database now stores `last_sent_time` alongside `last_sent_date`. A successful send blocks a duplicate for the same daily time slot, but changing the target to a different time later that day will not be blocked solely because another slot was already sent. Existing databases are migrated automatically when the app or worker starts.
- If a send fails, it logs `SEND_FAILED` and keeps retrying on later polling minutes until a successful send is recorded. If the target time is two hours away, the worker must remain running for those two hours; a heartbeat by itself is not required for delivery.
- Check `CONFIG_LOADED` for the worker's actual saved target time and `SEND_ATTEMPT` / `SEND_SUCCESS` / `SEND_FAILED` around the target time.
