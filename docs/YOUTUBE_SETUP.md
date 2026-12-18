# Let Eddie post to YouTube (one-time setup, about 15 minutes)

Eddie needs exactly one credential: permission to upload to your channel. You create it once in Google Cloud,
sign in once, and Eddie keeps a token on your computer. No API key, no payment, no Anthropic key.

Everything below happens on **your Windows PC**, in the `Youtube-Shorts` folder, because the sign-in opens your browser.

## 1. Create a Google Cloud project
1. Open https://console.cloud.google.com/ and sign in with the Google account that **owns your YouTube channel**.
2. Click the project picker at the top, then **New project**. Name it `Eddie`, click **Create**, and make sure it is selected.

## 2. Turn on the YouTube API
1. Open **APIs & Services > Library**.
2. Search **YouTube Data API v3**, open it, click **Enable**.
3. Search **YouTube Analytics API**, open it, click **Enable**. The Analyst uses it to read your Shorts' views and watch time.

## 3. Set up the sign-in screen (Google Auth Platform)
1. Open **Google Auth Platform** (left menu, or search "Auth Platform"). If it asks, click **Get started**.
2. **App information:** app name `Eddie`, support email = your email. **Audience:** choose **External**. Contact email = your email. Agree and **Create**.
3. Go to **Audience > Test users > Add users** and add your own Gmail address. Save.

## 4. Create the desktop client
1. Go to **Google Auth Platform > Clients > Create client**.
2. Application type **Desktop app**, name `Eddie desktop`, **Create**.
3. Click **Download JSON**. Rename the file to `client_secret.json` and move it into the `secrets` folder inside `Youtube-Shorts`
   (create the folder if it isn't there). It is git-ignored, so it never gets committed.

## 5. Sign in once
In PowerShell, from the `Youtube-Shorts` folder:
```
uv run shorts auth youtube
```
Your browser opens. Pick your channel's account. Google shows "Google hasn't verified this app": click **Continue**
(it's your own app). Allow both permissions: **Manage your YouTube videos (upload)** and **View YouTube Analytics reports for your YouTube content**. You'll see "The authentication flow has completed".
Eddie saves `secrets/token.json`.

Check it worked:
```
uv run shorts doctor
```
"YouTube OAuth client", "YouTube sign-in" and "YouTube Analytics access" should all be green.

## 6. Switch posting on
Open `config/config.yaml` and under `poster:` set:
```yaml
  dry_run: false          # really upload
  privacy: private        # start private; publish from YouTube Studio when you're happy
  schedule:
    timezone: "America/New_York"   # your time zone
    slots: ["09:00", "17:00"]      # optional: publish times; empty = upload now
```
Then approve a clip in the dashboard (or `uv run shorts review`) and press **Post**. The Poster logs the video id and URL.

## Things to know
- **Token expiry:** while the app's audience is in **Testing**, Google expires the sign-in after about 7 days.
  When posting says the token expired, rerun `uv run shorts auth youtube`. To stop that, go to
  **Google Auth Platform > Audience > Publish app** (no Google review is needed for upload-only personal use;
  you'll keep seeing the "unverified" warning, which is fine).
- **Quota:** Google allows about 100 uploads a day per project; Eddie caps you at `daily_upload_limit` (10). `uv run shorts quota` shows today's use.
- **Private-only uploads:** some unaudited API projects can only upload private videos. Eddie uploads private by
  default anyway; publish from YouTube Studio, or apply for an audit at https://support.google.com/youtube/contact/yt_api_form.
- **Rights:** Eddie only processes sources marked `own`, `permission` or `cc-by`. For CC BY sources, keep the credit line in each description.
- **Never share** `secrets/client_secret.json` or `secrets/token.json`. If one leaks, delete the client in **Clients** and make a new one.
