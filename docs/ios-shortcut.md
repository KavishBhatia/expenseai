# Add expenses from Apple Pay with an iOS Shortcut

After a payment, an iPhone Shortcut sends the amount and the merchant to the app, which saves it like a chat message ("4.80 Edeka"). Running the Shortcut by hand and real Apple Pay payments (Edeka, Netto) both saved the expense with the right merchant and category. Menu names may differ a little on your iOS version.

## 1. Create the token (once)

On the laptop:

```bash
uv run python scripts/make_token.py
```

It prints one line, `API_TOKEN='...'`. Paste it into the **server's** `.env` with the server's editor (not into chat or git), then:

```bash
cd ~/AI_agent_expense_tracker
git pull && docker compose up -d --build
```

The token is separate from your login. It works only for `POST /api/expense` and opens nothing else; the login cookie does not work there either. Five wrong tokens from one address block it for 15 minutes. Without `API_TOKEN` the endpoint answers 404.

## 2. Test with curl first

```bash
curl -s -X POST https://<your-domain>/api/expense \
  -H "Authorization: Bearer <your token>" -H "Content-Type: application/json" \
  -d '{"text": "4.80 Edeka milk"}'
```

Answer: `{"status": "added", "message": "..."}`. Optional `"date": "2026-12-01"` (default: today). Statuses:

| status | HTTP | Meaning |
|---|---|---|
| `added` | 200 | Saved. If Gemini was down the row is flagged; use **Re-check with Gemini** on History later |
| `duplicate` | 200 | Same date, merchant and amount already exist; nothing saved (a Shortcut that fires twice does not double count) |
| `error` | 400 / 422 | Bad input or the text could not be understood; nothing saved |
| unauthorized | 401 | Missing or wrong token |
| too many attempts | 429 | Locked for 15 minutes |

Saved rows show source `apple_pay` (or the fallback source when Gemini was down).

## Travelling: send expenses to a trip

On the **Trips** page, press **Set active** on a trip. While it is active, every Apple Pay expense is saved in that trip instead of the main list (the same shop, amount and date twice in a trip is reported as `duplicate`). The answer says `Added to trip <name>: ...`, so you can see it worked. Trip expenses stay out of the main totals and the dashboard.

Press **End trip** when you are home; new expenses then go to the main list again. Only one trip can be active, and nothing changes in the Shortcut.

## 3. Build the Shortcut

In the Shortcuts app: **Automation** tab, **+**, **Transaction** (Wallet), pick your cards, then:

1. Set it to **Run Immediately** (not "Ask Before Running"), notifications on.
2. Add the action **Get Contents of URL**:
   - URL: `https://<your-domain>/api/expense`
   - Method: **POST**
   - Headers: `Authorization` = `Bearer <your token>`
   - Request Body: **JSON**, one text field `text`. Build it as **Amount at Merchant**: the **Amount** from the transaction, then the word `at` with a space on each side, then the merchant (the Merchant from the transaction, or what you typed in an **Ask for Text** popup). Currency is read as euros, and `9,18 €` and `9.18` both work.
3. Add **Show Notification** after it, showing **Contents of URL** (the server's answer). Without this step you see no notification at all, whether it worked or not.

Why `at`: the app finds the shop after the words `at`, `from`, `bei` or `@`. `9,18 at Sanjha Punjab` saves the merchant; `9,18 Sanjha Punjab` is read as a description with no merchant when the AI is down, which also switches off the duplicate check for it.

To add an expense by hand, make a normal Shortcut with **Ask for Input** (text) feeding the same action.

## The Shortcut that worked

Automation: **Transaction** (Wallet), your cards, **Run Immediately**. Actions, in order:

1. **Ask for Text** with the prompt `Merchant / what for?`: a popup after the tap, where you type the shop (for example `Edeka`). The bank's own merchant name is often a company name, so your typed name is the one the app should save.
2. **Get Contents of URL**: POST to your `/api/expense` with the token header and a JSON field `text` made of the **Amount** chip and the **Provided Input** chip (what you typed). Put the word `at` between them as described in section 3: the two real payments above were shops the app already knew, so they did not need it, but a new shop does.
3. **Show Notification** with **Contents of URL**. The notification then shows the raw answer, for example `{"message":"Added: Netto €10.01 [Groceries] on 2026-12-11","status":"added"}`. For a cleaner text, add **Get Dictionary Value** for the key `message` between steps 2 and 3 and show that value.

## If nothing happens

- **No notification:** check that the Show Notification step exists and that notifications are allowed for Shortcuts (Settings, Notifications). Tap the automation's play button to see which step stops.
- **See whether the request arrived:** in Grafana, the dashboard panel **Apple Pay Shortcut requests by outcome** (see the Metrics section of `docs/deploy-oracle.md`) counts every request by result: `added`, `duplicate`, `error` (the text had no readable amount), `unauthorized` (wrong or missing token), `bad_request`, `locked`. If a payment shows nothing there, the request never reached the server, so look at the Shortcut and the phone's connection.
- **Amount missing from the text:** add a second Show Notification that shows the **Transaction** variable, to see what the payment really gives the Shortcut. In a real test it showed only the bank's merchant name (for example `Netto Marken-Discount` for a Netto shop, or the owner's company name for a smaller shop), followed by what was typed; the amount came from the **Amount** chip. To keep checking for a while, change it to **Amount** + **Provided Input**: the notification then shows exactly the text sent to the app, to compare with the saved row. Delete it when you trust the setup.

## Notes

- Keep the token out of screenshots and shared Shortcuts. If it leaks: make a new one, replace it in `.env`, `docker compose up -d`, and update the Shortcut.
- The server must be up, and the phone needs a connection. If the call fails, the expense is not saved; add it in the app.
- The request is answered within about 30 seconds (Gemini waits at most 25 s before the backup AI / rules take over).
