# IPL Auction Desk 🏏

A Streamlit app for running an IPL mock auction off a Google Sheet. Pick the player, enter the price and team,
press **Confirm sale**, and the app:

1. writes the **price** and **team** beside the player on the auction tab,
2. adds the **player + price** to the next empty row in that team's column on the roster tab,
3. takes the price off the team's **purse**: the "Salary Purse Remaining" cell and the summary table
   (Purse Available / Purse Used, and Overseas Used / Left for overseas players).

Cells that are formulas are left alone, because the sheet recalculates them itself.

It also has:
- a **roulette** that draws a random unsold player from a set,
- a **password screen** for the app,
- **Undo last sale** and a **Reverse a sale** tab,
- tabs for team purses, squads and the full auction list.

## Switching to a different sheet

1. Share the new sheet as **Editor** with the Google account the Apps Script runs as (the spare account).
2. In the app's sidebar, open **🔗 Change sheet**, paste the sheet's link and press **Connect**.

The app first checks the new sheet has a player list and team columns; if not, nothing changes. Once
connected, every device using the app follows the new sheet. A device that already had the app open keeps
using the old sheet until **Refresh from sheet** is pressed, and shows a notice saying so. The new sheet
doesn't need its own Apps Script, and the Streamlit secrets don't change. Leave `auction_tab` and
`roster_tab` empty in the secrets so differently named tabs are found automatically.

Don't delete the sheet that holds the Apps Script: the script lives there.

## Accelerated auction

Open **⚡ Accelerated auction** in the sidebar.

1. **Nominations.** Paste each team's list from Discord or WhatsApp into its box, one player per line, e.g.
   `Akash Madhwal (India) - 0.3`. Numbering, bullets, emojis, `*bold*`, WhatsApp timestamps and lines like
   `CSK list:` are ignored. Country and base price are optional; prices like `30L` are read as 0.3 Cr.
   A preview shows the set before anything is written.
2. **Create AC set.** The app adds a set called **AC** at the bottom of the player list:
   - players named by several teams get every team in TEAM (e.g. `KKR/DC/CSK`), most nominations first;
   - an unsold or not-yet-auctioned player is **moved**: their old row is deleted and their details carried over;
   - a player already sold is not added (you'll see a warning);
   - a missing country or base price is left blank and coloured blue.
   Pressing it again later adds more nominations to the same AC set.
3. **Run the set on the website.** The AC table lists every player in set order. For each one, type the
   winning price and click the winning team's button: the sheet, the squad and the purse update at once.
   🚫 marks the player unsold. Team buttons are greyed out when that team can't afford the price or has no
   overseas slot left. **Undo** reverses the last sale or unsold and puts the nominations back.
   **Find a player** jumps to anyone in the list; **Show finished** hides players already done.
4. **Or run it in the sheet.** For no buyer, delete the row (or type UNSOLD in TEAM). For a sale, leave only
   the winning team in TEAM (e.g. `KKR`) and type the price in PRICE. Then press **UPDATE SHEET** to add those
   sales to the squads and purses. Rows still showing several teams or no price are skipped and listed. It's
   safe to press more than once: players already in a squad are not added again.

Both ways can be mixed: the table shows sales typed in the sheet as "Sold in the sheet · press UPDATE SHEET".

This needs the latest `Code.gs`. After pasting it in, use **Deploy → Manage deployments → Edit →
Version: New version → Deploy** (the URL stays the same).

## Rules the app enforces

A sale is **blocked** (Confirm stays greyed out) when:
- the team doesn't have enough purse left,
- the player is already sold (reverse the sale first to change it),
- the player is already in a squad on the roster tab,
- the player is overseas and the team has no overseas slots left (8 used, or Overseas Left is 0).

A **warning** is shown (the sale is still allowed) when the price is below the base price or the squad goes
over 25.

## Who counts as overseas

The app reads the `Country` column on the auction tab: any country other than India counts as overseas.
A team's overseas count comes from `Overseas Used` in the roster summary table (or, if that column isn't
there, from counting overseas players in the squad). For a player who isn't in the auction list, an
"Overseas player" tick box appears.

## How it connects

The app talks to a small **Google Apps Script** inside the sheet. The script runs as the sheet's owner, so:
- the sheet can be **view-only** for everyone else,
- no Google Cloud project, service account or key file is needed,
- whoever runs the app does **not** need their own Google access to the sheet.

Every request carries a password (`token`) that must match the one in the script, so the script URL alone
can't read or edit the sheet.

## Setup (using a spare Google account)

### 1. Apps Script (signed in to the spare account)

1. Open the auction sheet in the spare account. If it belongs to another account, use **File → Make a copy**
   and work on the copy.
2. **Extensions → Apps Script**. Delete everything in `Code.gs` and paste in `apps_script/Code.gs`.
3. Change the first line to your own long password:
   `const TOKEN = "your-script-password";` and save.
4. **Deploy → New deployment** → gear icon → **Web app**.
   - *Execute as:* **Me**
   - *Who has access:* **Anyone**
5. **Deploy → Authorize access**, pick the spare account. If Google says "Google hasn't verified this app",
   click **Advanced → Go to … (unsafe) → Allow**.
6. Copy the **Web app URL** (ends in `/exec`). Opening it in a browser should show
   `IPL Auction Desk script is running.`

Lost the URL? **Deploy → Manage deployments** shows it. Don't make a new deployment, because that creates a
different URL.

If you edit `Code.gs` later: **Deploy → Manage deployments → Edit → Version: New version → Deploy**. The URL
stays the same.

### 2. Share the sheet view-only

**Share → General access → Anyone with the link → Viewer.** Send that link to the participants.

### 3. GitHub

Create a **private** repository and upload:
```
app.py
accelerated.py
sheet_logic.py
backends.py
requirements.txt
```
`sample_data/` (only used for demo mode), `apps_script/`, `tests/` and this README are optional.
Never upload a `.streamlit/secrets.toml` file.

### 4. Streamlit Community Cloud

1. At <https://share.streamlit.io>, sign in with GitHub → **Create app → Deploy a public app from GitHub**
   (it stays private because the repo is private).
2. Repository: your repo · Branch: `main` · Main file path: `app.py`.
3. **Advanced settings**: Python 3.12, and paste into **Secrets**:
   ```toml
   app_password = "password for whoever runs the auction"

   [apps_script]
   url = "https://script.google.com/macros/s/XXXXXXXX/exec"
   token = "the same password as TOKEN in Code.gs"
   auction_tab = ""
   roster_tab = ""
   ```
   Leave `auction_tab` and `roster_tab` empty to find the tabs automatically (first tab = players; a tab
   named ROSTER / Squads / Squad / Teams, otherwise the second tab = squads). Or type the exact tab names.
4. **Deploy**. Then **Share → make sure the app is private**, and invite whoever will run the auction by
   email.

**Check it works:** the app asks for the app password, and the sidebar shows **Google Sheet · (sheet name)**,
not "Demo mode". Record a test sale, check the sheet, then press **Undo last sale**.

## Troubleshooting

| Message | Fix |
|---|---|
| `Wrong token` | `token` in Secrets and `TOKEN` in `Code.gs` don't match exactly. |
| `No tab called '…'` | The tab name in Secrets doesn't match the sheet. Fix it, or set it to `""`. |
| `didn't send back data` | The URL must end in `/exec`, and the deployment must have access set to Anyone. |
| Red error page with `requests.exceptions.HTTPError` | Google's server returned an error. Check the sheet first, because the last sale was probably saved. Then reload the page. If it keeps happening, open **Manage app → logs** and look for the status code (below). |
| `401` / `403` in the error or logs | The deployment's "Who has access" must be **Anyone**. |
| `404` | Wrong URL or archived deployment. Copy it again from **Manage deployments**. |
| `429` / `500` / `503` | A temporary Google problem. Wait a few seconds and reload the page. |
| Sidebar says **Demo mode** | The `[apps_script]` secrets weren't found. |

## Changing names later

To use a completely different sheet, see **Switching to a different sheet** above.

- **Spreadsheet name:** nothing to change.
- **Tab names:** update `auction_tab` / `roster_tab` in Secrets, or leave them as `""`.
- **Inside the tabs**, keep these labels: `FULL NAME`, `PRICE`, `TEAM` and `Country` on the player list;
  each team's full name with `in CR` next to it, and a `Salary Purse Remaining` row under each team, on the
  roster tab. Rows and columns can move; the app finds them by these labels.

## Handing over to someone else

Invite them to the private Streamlit app and give them the app password. The script keeps writing as the
spare account even when nobody is signed in to it, so they don't need edit access to the sheet.

## Try it locally

```bash
pip install -r requirements.txt
streamlit run app.py
```

Without secrets the app runs in demo mode on `sample_data/`. To use the real sheet locally, copy
`.streamlit/secrets.toml.example` to `.streamlit/secrets.toml` and fill it in.

## Files

| File | What it does |
|---|---|
| `app.py` | Streamlit app |
| `accelerated.py` | The accelerated auction page |
| `sheet_logic.py` | Finds the sheet layout and works out every cell to change |
| `backends.py` | Talks to the Apps Script, plus the local demo |
| `apps_script/Code.gs` | The script you paste into the Google Sheet |
| `tests/` | `pytest -q tests` (needs Node.js for the Apps Script tests) |
