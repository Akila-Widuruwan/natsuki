# නෙතුකි — Natsuki 🌸

A Sinhala-speaking Telegram chat bot for the **AniLanka Community** anime group.

- Talks **casual spoken Sinhala** (සිංහල අකුරු), not textbook Sinhala
- Understands **Singlish** and still answers in Sinhala script
- **Welcomes new group members** with a cute Sinhala greeting
- **Sends Lucky Star stickers** when she feels expressive, not on every message
- **Helps with the AniLanka website** — how to watch, request, save, sign in
- **Knows the real catalogue** — which anime is on the site, which seasons, and
  what is tagged under a genre, with the page link as a tappable button
- **Rotates Gemini API keys automatically** — when one runs out, dies, or gets
  rate-limited, the next one takes over mid-request
- **Falls back across models** if one is retired or unavailable
- Remembers the last few messages of each chat
- Costs nothing on Google's free tier

Bot: [@Nethukii_bot](https://t.me/Nethukii_bot) ·
Site: <https://anilanka.netlify.app> ·
Channel: [@AniLankaMain](https://t.me/AniLankaMain)

---

## What she does

**Chat.** Anime, manga, recommendations, or just talking — in natural spoken
Sinhala. She understands Singlish (`machan hondama anime ekak kiyanna`) and
always answers in Sinhala script.

**Soft, cute voice.** No buddy-slang — `බං`, `බන්`, `මචං`, `මචන්` are banned
because they make her sound like one of the boys. Rough imperatives are
softened too: `කාපන්` → `කන්නකෝ`, `බීපන්` → `බොන්නකෝ`, `යාපන්` → `යන්නකෝ`.
Both rules live in `persona.py` *and* are enforced by a scrubber in `bot.py`,
so a model slip never reaches the group.

That soft form is deliberately **not** on every reply. Ending every message
with `-න්නකෝ` sounds syrupy and robotic, so she uses it in roughly a quarter of
replies, never twice in one message, and the rest end with a statement, a
question, or a short reaction (`හරි`, `නියමයි`, `හොඳේ`).

**Shy about ecchi / hentai — but still helpful.** These are anime genres, so
she does not dodge the question. Ask and she answers what they are, the
difference between them, whether AniLanka has them (`[[genre:Ecchi]]` finds the
eight Ecchi-tagged titles; `[[genre:Hentai]]` honestly reports none yet), and
shy recommendations — all while getting flustered: `අම්මෝ... ලැජ්ජයි 😳🙈`. She
keeps it non-explicit: no graphic scene descriptions or roleplay, nothing
sexual about minors, and an `18+` reminder.

**Welcomes new members.** When someone joins the group she greets them by name
with a warm Sinhala welcome, the site link, and a nudge to say hello. Three
different greetings rotate so it never looks copy-pasted. Bulk joins are capped
at three greetings so an alt-account spam wave cannot flood the chat. Joins
are picked up both from the `new_chat_members` service message and from
`chat_member` updates (join requests / approved joins), with a two-minute
dedupe so a normal join that arrives both ways is only greeted once.

**The welcome is editable — with GIFs, photos and buttons.** Admins prepare a
message in the group (text, a GIF, a photo or a video, with any formatting and
URL buttons), then **reply to it with `/setwelcome`**. That exact message
becomes the welcome: formatting, media and buttons are kept and sent to every
new member. Placeholders `{mention}` (tags the new member — inserted only where
you put it, nothing is added on top), `{name}`, `{chat}`, `{bot_mention}`, `{site}`,
`{channel}`, `{credit}` are filled in for each member — in the text/caption
and in the button labels/URLs. A plain `/setwelcome <text>` still works too
(plain text, HTML escaped). `/welcome` previews the current welcome (custom or
default) exactly as members will see it, and `/resetwelcome` goes back to the
built-in three. The welcome lives in `data/natsuki.db`, so it survives
restarts and `/reset` and travels with `data/`.

**Helps with the site.** She knows every page of AniLanka — watching, searching,
My List, Google sign-in, the request page, subtitles. Ask `site eke anime ekak
request karanne kohomada` and she gives the exact link and steps.

**Knows what is on the site.** Ask `Witch Hat Atelier site eke thiyenawada?`
and she checks the real catalogue, then answers **with the anime's banner image
as the message**, the episode count as the caption, and a tappable
**🎬 Anime එක බලන්න** button that opens the page. If a title is not there she
says so, with **🔍 search** and **📝 Request** buttons instead of inventing
anything. The check calls the site's own `/api/search`, so it always reflects
what members see right now, including titles added today.

**Says "one sec" instead of going quiet.** A lookup plus a second generation
takes a few seconds, so she immediately posts a placeholder that greets the
asker by name, picked at random from several natural lines (e.g.
`Akila, ටිකක් ඉන්න... මන් ඉක්මනට බලලා කියන්නම්`), never the same line twice in
a row. Big dots grow one by one on that same message
(no dot → `●` → `●●` → `●●●`), and she drops a 🤔 sticker from the Lucky Star
pack underneath it while she checks. When the answer is ready the dots stop,
the sticker is removed, and the placeholder is edited into the real reply (or
deleted if a banner photo replaces it). A 2-frame hourglass flip read as a
static emoji, and small `.` dots looked too tiny, which is why big dots grow
instead. When there is no banner (a title missing, or the site unreachable)
the same placeholder is edited into the text reply, so there is never a
leftover "checking" bubble.

**Why it is a two-step lookup.** She cannot see the database, so instead of
guessing she asks for a lookup (`[[site:Title]]`), the bot searches the site
and hands her the real result, and she answers from that. Only questions about
a specific title pay for the second call; everything else is unchanged. The
links ride on the inline keyboard, so the model cannot drop or misspell them —
the same URLs are stripped from her text so they are not shown twice.

### Anime questions (not just the site)

She is not limited to "is it on the site?". Any question about a title —
*"Aoashi anime එක ගැන විස්තර ටිකක් කියන්න"*, *"characters කවුද?"*, *"rating එක
කීයද?"*, *"බලන්න හොඳද?"* — uses the same lookup, then answers the **actual
question**:

> **you:** Aoashi anime එක ගැන විස්තර ටිකක් කියන්න
> **නෙතුකි:** *[banner]* අම්මෝ Aoashi Season 2 එක නම් පට්ට sports anime එකක් ⚽
> Ashito ගේ football ගමන… Tokyo City Esperion කණ්ඩායමේ A Team එකට ගිහින්…
> site එකේ score එකත් 8.1ක් තියෙනවා… 🌸
> **🎬 Anime එක බලන්න** → `/anime/21`

- The lookup block now carries the site's own facts — score, genres, episodes,
  year, status, plus the site synopsis (clipped to 500 chars) — and tells her to
  write a 4–6 sentence answer from **both** those facts and her own anime
  knowledge (premise, main characters, studio, rating/reception).
- **The anime's banner image is sent with the answer** (photo + caption +
  button), not only for "is it on the site" questions.
- If the title is **not** on the site, she still answers about the anime from
  her own knowledge, then gently says it is not on the site yet and offers the
  request button.
- If the site cannot be reached, she says she could not check the site just
  now but still answers about the anime. A failed search is retried once (the
  site is a serverless function and the first hit can be slow).
- Module logs (`catalog`, `gemini`, `subtitles`, …) now also go to
  `data/natsuki.log`, so a failed lookup shows the real reason there.

### Seasons

She asks the site for the **whole title, season included** — not just the name:

> **you:** Jujutsu Kaisen Season 2 site eke thiyenawada?
> **නෙතුකි:** *[banner]* අම්මෝ ඔව්, Jujutsu Kaisen Season 2 එක නම් site එකේ
> තියෙනවා! episodes 23ක් තියෙන 2023 ආපු නියම anime එකක් 🌸
> **🎬 Anime එක බලන්න** → `/anime/41`

Two wrinkles the site forces on us:

- **`Season 2` vs `Season 02`.** The catalogue stores zero-padded seasons, and
  `/api/search` is a plain substring filter, so `Season 2` matches nothing. The
  lookup retries `Season 02`, so both spellings work.
- **The season is not there.** Asking for `Season 5` when the site has `Season
  01`, `Season 03` and the movie no longer collapses into a flat "not found".
  She says that season is missing, lists the seasons that *do* exist, and gives
  each one its own 🎬 button — plus 🔍 search and 📝 Request.

### Genres

> **you:** site eke romance anime monawada thiyenne?
> **නෙතුකි:** site එකේ romance anime නම් කීපයක්ම තියෙනවා. "Your Name", "My Teen
> Romantic Comedy SNAFU TOO!" වගේම "Mysterious Girlfriend X" වගේ ලස්සන ඒවා
> බලන්න පුළුවන් හොඳේ 🌸
> **🎬 Your Name** · **🎬 Mysterious Girlfriend X** · **🎬 …**

The site's search matches the description text too, so a genre search returns
titles that merely *mention* the word. The lookup therefore re-checks each
hit's real `genres` array and only keeps true matches — a genre answer never
lists an anime that is not actually tagged with it. Up to five 🎬 buttons open
the anime pages. If nothing is tagged, she says so and points at 📝 Request
instead of padding the list with loose matches. Genres are matched in English
(`Action`, `Romance`, `Slice of Life`), whatever language the question is in.

### Subtitles

> **you:** Solo Leveling episode 3 subtitle ekak denna
> **නෙතුකි:** *[sends Solo Leveling S01E03.srt]* අන්න Solo Leveling episode 3
> එකේ subtitle file එක 🌸
> **📢 Channel post** → the original post in the subtitle channel

She looks for subtitle files in the **Sinhala Subtitles Completed** channel
(`SUBTITLE_CHAT_ID`, `@AniLankaSub`; the bot is an admin there). Both kinds of
posts work: one file per episode, and batch posts (a zip or an album of episode
files). For a batch she sends the whole pack; for an episode inside an album
she sends only that episode's file. Several files go out together as one
Telegram album, with the channel-post button on a short follow-up message
(Telegram does not allow buttons on media groups). The button uses the public
`t.me/AniLankaSub/<id>` link, so it opens for everyone — channel member or not.

The index lives in `data/subtitles.db` and is built in three ways:

- **New posts** are indexed automatically as they are published (the bot
  receives every channel post because it is an admin there).
- **Posts missed while the bot was down:** run **`/scan`** in the bot's PM.
  The Bot API cannot list a channel's history, so the bot walks the channel's
  message ids one by one and asks Telegram to forward each unseen post to your
  PM (`forwardMessage` works by message id for an admin bot). Each forward is
  deleted right away — the chat only flickers — and the document in the reply
  is indexed. A cursor remembers how far the scan got, so `/scan` continues
  from there; `/scan all` walks the whole channel from message #1 to fill
  older gaps. A run of missing ids means the end of the channel; service
  messages ("channel created", "photo changed") can't be forwarded by
  Telegram and are skipped (the summary counts them); a real error (bad
  channel, lost admin rights) stops the scan and says why.
- **Old posts** can also be backfilled by hand: open the channel, select the
  old posts, forward them to the bot's private chat. The bot indexes them
  quietly and replies with a progress count every 25 forwards. The forward
  keeps the original channel + message id, which is what the 📢 button needs.
  `/subs` in the bot's PM shows how many posts/files are indexed and the scan
  cursor.

When she cannot find it, she says so honestly (or asks which episode / which
anime if none was named). She never promises a subtitle that is not in the
index.

**`/sub` is the same lookup as a plain command, open to everyone in the group:**

```
/sub Solo Leveling episode 3
/sub Jujutsu Kaisen S2 E5 English
/sub Solo Leveling | S1 | E3 | Sinhala
/sub Frieren complete
```

It parses the words locally (`extract_title` + `build_value`, or the pipe form
as-is), searches the same index and sends the file(s) with the 📢 channel-post
button — **no Gemini call**, so it is instant and free. The caption is built in
Python (`subtitles.command_caption`). No arguments shows a usage hint; the
normal per-user / per-chat cooldown applies so the group cannot be flooded.
A batch zip that answers an episode request is captioned as the complete pack.

**Subtitle requests never get a "site" answer.** Any message that mentions
subtitles (`subtitle`, `subs`, `srt`, `උපසිරැසි`, `සබ්`...) is routed straight
to the subtitle index, even if the chat model forgets the `[[sub:...]]` tag
or tries to emit `[[site:...]]`. A tiny dedicated classifier prompt turns the
message into `Title | S<season> | E<episode> | <language>`; if that fails, the
English title is pulled out of the message itself. A plain anime question
("Solo Leveling site eke thiyenawada") contains no subtitle keyword and still
goes to the normal catalogue lookup, so asking about the anime gives the anime
page and asking for subtitles gives the files.

### When the model returns nothing — or stops mid-sentence

Gemini sometimes answers **HTTP 200 with no text**, or cuts the reply off
mid-word (`finishReason: MAX_TOKENS`) because the model's internal "thinking"
shares the output-token budget with the visible answer. Both used to leak into
the group — as `හ්ම්ම්... ඒකට මට හරියට උත්තරයක් හිතාගන්න බැරි උනා`, or as a
message ending on `...ලස්සන ක`. Three layers now stop that:

- `gemini.py` treats an empty reply as a **failed attempt** and a truncated one
  (`ReplyTruncated`) as unfinished: it retries that model once with **minimal
  thinking** (which frees the token budget for the reply), then moves to the
  next model. An empty string is never handed back as an answer.
- A lookup already knows the facts, so `catalog.fallback_text()` holds a
  ready-made Sinhala answer for every lookup outcome (genre list, found, season
  missing, not on the site, site unreachable). If the second generation still
  comes back empty or cut off, that complete text is sent with the same
  buttons — a found anime can no longer collapse into "no idea" or half a word.
- If every model is cut off on a plain chat reply, `trim_partial()` drops the
  half word and ends on `…` rather than sending a broken sentence.

The output cap (`GEMINI_MAX_OUTPUT_TOKENS`) is 1024 so a normal reply plus
minimal thinking fits comfortably.

**Stays in Sinhala.** Gemini sometimes leaks a word of another language into a
Sinhala reply (Hebrew `אה`, Vietnamese `bận`, stray Japanese kana). A scrubber
removes them, keeping the Sinhala text it was glued to.

**Sends stickers.** The [Lucky Star pack](https://t.me/addstickers/luckystarnicole)
— 120 stickers across 38 moods. She picks one when the moment is emotional and
skips them for plain how-to answers, so a busy group never gets sticker spam.

---

## Stickers

Ask her directly and she always sends one:

> **you:** sticker ekak ewanna
> **නෙතුකි:** අන්න මම දැම්මා එකක් 😜 *[sends a sticker]*

Or she chooses one herself when the reply has feeling in it — someone is sad,
she's embarrassed, she's laughing. She stays quiet for informational answers.

How it works: Gemini is asked to end a reply with `[[sticker:😭]]`. That tag is
stripped before the message is sent, looked up in the pack, and the matching
sticker goes out as a separate message. A tag costs **zero extra API calls** —
Gemini function-calling would have needed a second round trip, doubling quota
on a free-tier key.

| Behaviour | Result |
|---|---|
| Emotional chat (sad, shy, laughing, hyped) | sends a sticker |
| How-to / link / explanation answers | no sticker |
| Someone asks for a sticker | always sends, ignores cooldown |
| Two stickers in a row in one chat | blocked by `STICKER_COOLDOWN` |
| Emoji not in the pack (`😂`, `🥺`) | mapped to the closest mood it has |

`file_id` values are bot-specific, so the pack is fetched with *this* bot's
token and cached in `data/stickers_luckystarnicole.json` (refreshed weekly).
Swap packs by changing `STICKER_PACK` in `.env` — no code changes.

Test it: `/sticker` sends a random one, `/sticker 😭` a specific mood,
`/stickers` *(admin)* shows pack status.

---

## 1. Get free Gemini keys

1. Go to <https://aistudio.google.com/apikey>
2. Sign in with any Google account
3. **Create API key** → copy it
4. Repeat with more Google accounts to get more keys

Each free key gives roughly **500 requests/day** on `gemini-3.5-flash-lite`.
Three keys ≈ 1,400 replies a day. That is plenty for a group.

> Keys are per Google account, not per bot. More accounts = more daily quota.

## 2. Add the keys

Open `.env` and paste them, comma separated:

```ini
GEMINI_API_KEYS=AIzaSyAAA...key1,AIzaSyBBB...key2,AIzaSyCCC...key3
```

While you are there, set your own Telegram user id so you can use admin
commands (send `/id` to the bot to find it):

```ini
ADMIN_USER_IDS=123456789,987654321
```

And lock the bot to your group. Group ids start with `-100`, and `/id` in the
group will tell you yours:

```ini
ALLOWED_CHAT_IDS=-1004345825954
```

## 3. Verify

```bat
python check.py
```

You should see the bot's username and each model reported `[ OK ]`. Then:

```bat
run.bat
```

Leave the window open. That is the bot running.

---

## Putting it in your group

1. Add [@Nethukii_bot](https://t.me/Nethukii_bot) to the group
2. Make it an admin (optional, but recommended so it can read messages)

The bot answers when someone:

- **@mentions** it — `@Nethukii_bot මොකද කරන්නේ`
- **replies** to one of its messages
- **calls its name** — `නෙතුකි, anime recommendation එකක් දෙන්න`
- **calls its name in Latin letters** — `nethuki`, `nethukii`, `nethu`

Those five — `natsuki`, `nethuki`, `nethukii`, `නෙතුකි`, `නට්සුකි` — are
built into `CORE_TRIGGERS` in `config.py` and cannot be switched off. A
`TRIGGER_WORDS` value in `.env` or a panel variable only **adds** to them.
That is deliberate: a stale env var silently disabling her own name is a real
failure mode, and it is hard to spot from outside.

A stretched ending works too: `nethukiii` matches without being listed. The
name has to stand on its own, so `nethuwa` ("without") and `anethuki` do **not**
wake her up — a false trigger costs a real API call.

Check what is actually loaded with `/stats` (admins) — it prints the trigger
list and `version`. `/ping` prints the version, so you can tell which copy
answered when the bot runs on both a PC and a host.

This is `GROUP_MODE=mention`, the default. Telegram's privacy mode is already
on for this bot, which is exactly what mention mode needs.

**Want it to answer everything?** Turn off privacy mode in @BotFather
(`/setprivacy` → Disable), then set `GROUP_MODE=always` in `.env`. Be careful:
free quota disappears fast if a busy group triggers it on every message.

---

## Locking her to one group

`ALLOWED_CHAT_IDS` is the whitelist. With it set, the bot is **deaf everywhere
else** — no replies, no welcomes, no stickers, no commands, no quota spent.

```ini
ALLOWED_CHAT_IDS=-1004345825954
```

Group ids are negative and start with `-100`. To find one, send `/id` in the
group; that command is never blocked, so you can always discover an id.

Two deliberate exceptions:

- **`/id` works in every chat.** It is how you discover a chat id, and it costs
  nothing — it just echoes back the ids of whoever asked.
- **Admins keep private-chat access**, so you can run `/stats` and `/keys` in a
  DM instead of in front of the whole group. This needs `ADMIN_USER_IDS` set;
  a stranger's DM is ignored like any other blocked chat.

If someone adds her to a group that is not on the list, she says one line —
"මම AniLanka group එකේ විතරයි ඉන්නේ" with the site link — and then goes silent
there permanently. Nothing else is sent, and nothing is retried.

Leave `ALLOWED_CHAT_IDS` empty to disable the lock entirely while testing.

---

## Deploy to Render

This is set up and ready — `render.yaml` and `.python-version` are in the repo.

**Read this part first.** Render's Free plan is not a hosting tier for a bot
that must always answer:

| Free plan behaviour | What it means for Natsuki |
|---|---|
| Spins down after **15 min** with no inbound traffic | She goes offline when the group is quiet |
| Takes **~1 min** to wake up | First message after idle is slow; Telegram retries it |
| **Ephemeral** filesystem | `data/natsuki.db` is wiped on every restart — **conversation memory resets** |
| **No persistent disks** on Free | Cannot fix the above without paying |
| **No Free background workers** | Cannot run plain polling, hence webhook mode |
| **750 instance hours/month** | A 31-day month is 744 h, so 24/7 barely fits and nothing is left over |

That last row is the important one: keeping her awake around the clock uses
essentially your entire free allowance.

### Why webhook mode

A polling bot only makes *outbound* calls, so nothing would ever wake a spun-down
service — she would be deaf with no way back. Telegram posting to a webhook is
inbound traffic, which is exactly the signal Render wakes up for. So `bot.py`
supports both modes and `render.yaml` sets `BOT_MODE=webhook`.

Locally nothing changes: `BOT_MODE` defaults to `polling`, so `run.bat` works
exactly as before.

### Steps

1. **Push the repo to GitHub** (Render deploys from Git):

   ```bat
   git init
   git add .
   git commit -m "Natsuki"
   gh repo create natsuki --private --source=. --push
   ```

   `.env` is git-ignored, so your token and keys stay out of the repo.

2. **Render → New → Blueprint**, pick the repo, **Apply**.

3. Render asks for four values (`sync: false` in `render.yaml`):
   `TELEGRAM_BOT_TOKEN`, `GEMINI_API_KEYS`, `ADMIN_USER_IDS`, `ALLOWED_CHAT_IDS`.
   Paste the same values you have in `.env`.

4. Wait for the build. The log should show `webhook set -> https://...` and
   `listening on 0.0.0.0:10000`.

5. Open `https://<your-service>.onrender.com/health` — JSON means it is alive.

### If you use "New → Web Service" instead of Blueprint

`render.yaml` is only read by the **Blueprint** flow. A plain Web Service asks
you to type everything, so use these values:

| Field | Value |
|---|---|
| Language | `Python 3` |
| Build Command | `pip install -r requirements.txt` |
| **Start Command** | `python -u bot.py` |
| Health Check Path | `/health` |
| Instance Type | `Free` |

`-u` is not cosmetic: without it Python buffers stdout and Render's log stays
empty for minutes, which makes a failing deploy look like a hanging one.

Then set these **five** environment variables. Miss `BOT_MODE` and the service
starts in polling mode — it will spin down and never wake up again:

```ini
BOT_MODE=webhook
TELEGRAM_BOT_TOKEN=9094961357:AA...
GEMINI_API_KEYS=key1,key2,key3
ADMIN_USER_IDS=1940743417,1864182158
ALLOWED_CHAT_IDS=-1004345825954
```

Everything else has a working default in `config.py`, so you do not need to copy
your whole `.env`. Do not set `PORT` — Render injects it, and the bot reads it.

### Any other host (Railway, Koyeb, bot panels, a VPS)

The rule that breaks deploys everywhere else: **a polling bot opens no port**, so
a platform that health-checks a port sees a dead container and kills it — even
though the bot is working perfectly.

This is handled automatically. If the platform sets a `PORT` environment
variable, the bot opens `/health` on it **while still polling**. No public URL,
no webhook, no extra configuration:

```ini
BOT_MODE=polling
# SERVE_HEALTH=auto   <- default; on when the platform provides PORT
```

Start command on any of these: `python -u bot.py`. Set `SERVE_HEALTH=false` to
disable it, or `true` to force it on.

**If the host ignores your start command** and insists on `python main.py`, that
is already covered — `main.py` exists purely as a shim that calls `bot.py`. The
give-away is an error like
`can't open file '/app/main.py': [Errno 2] No such file or directory`.
Do not put logic in `main.py`; it only forwards.

If the next error is `ModuleNotFoundError: No module named 'telegram'`, the host
is not installing `requirements.txt`. Set the build/install command to
`pip install -r requirements.txt`.

Webhook mode also works on non-Render hosts — it looks for a public URL in
`WEBHOOK_URL`, `PUBLIC_URL`, `RENDER_EXTERNAL_URL`, then
`RAILWAY_PUBLIC_DOMAIN`, and adds `https://` if the platform only gives you a
bare hostname. Only reach for this if you specifically want webhooks; polling
plus the health port needs no URL at all and is the simpler option.

### Stop your local bot first

Telegram allows either polling or a webhook, **not both**. If `run.bat` is still
running you get `Conflict: can't use getUpdates method while webhook is active`.
Close the local window once Render is live.

Going back to running on your PC:

```bat
python bot.py --clear-webhook     :: removes it, run.bat works again
python bot.py --webhook-info      :: shows what Telegram currently has
```

### Keeping her awake (optional)

Render spins a Free service down after 15 idle minutes. Any HTTP request wakes
it. Point a free uptime pinger at the health URL every 10 minutes:

- [UptimeRobot](https://uptimerobot.com) — free monitor, 5-minute interval
- [cron-job.org](https://cron-job.org) — free, runs every minute if you want

Monitor URL: `https://<your-service>.onrender.com/health`

Remember the 750-hour ceiling above. If you would rather not spend it, skip the
pinger and accept that the first message after a quiet spell takes about a
minute while she boots.

### The honest recommendation

For a group that expects an instant reply, **$7/month for a paid instance** (no
spin-down, always warm, plus a persistent disk for memory) is the clean answer.
The free tier works, but treat it as "usually online" rather than "always
online". Running her on your own PC with `run.bat` is still the only free option
that is genuinely always-on.

### Deploy checklist

- [ ] Local bot window closed (avoids the getUpdates conflict)
- [ ] `ALLOWED_CHAT_IDS` and `ADMIN_USER_IDS` set in Render, not just locally
- [ ] `/health` returns JSON
- [ ] `/id` in the group replies (proves the webhook is delivering)
- [ ] Memory resets on redeploy — expected, not a bug

---

## Commands

| Command | What it does |
|---|---|
| `/start` | Greeting + how to talk to it |
| `/site` | AniLanka links (site, request, my list, channel) |
| `/sub` | Anyone: find a subtitle file — `/sub Solo Leveling episode 3`, `/sub Jujutsu Kaisen S2 E5 English`, `/sub Frieren complete` (no AI used) |
| `/sticker` | Send a sticker (`/sticker 😭` for a specific mood) |
| `/help` | Command list |
| `/reset` | Forget this chat's conversation history |
| `/ping` | Is it alive, how many keys are ready |
| `/id` | Your user id and the chat id |
| `/stats` | *(admin)* usage, quota used today |
| `/keys` | *(admin)* status of every API key |
| `/models` | *(admin)* model fallback chain |
| `/welcome` | *(admin)* preview the welcome message (custom or default) |
| `/setwelcome` | *(admin)* reply to a message (text, GIF, photo, video, with buttons) to use it as the welcome; `/setwelcome <text>` sets a plain-text welcome. Placeholders `{mention}`, `{name}`, `{chat}`, `{bot_mention}`, `{site}`, `{channel}`, `{credit}` are filled in |
| `/resetwelcome` | *(admin)* drop the custom welcome and use the built-in three again |
| `/stickers` | *(admin)* sticker pack status |
| `/subs` | *(admin, PM)* subtitle index status + backfill hint |
| `/scan` | *(admin, PM)* re-read the subtitle channel for posts the bot missed (`/scan all` = from message #1) |

---

## How the failover actually works

Free Gemini keys fail in three different ways, and each needs a different
response. The bot handles all of them:

| What Google returns | What it means | What the bot does |
|---|---|---|
| `429` per-minute | key is fine, just busy | cool that key for the retry delay, use the next key |
| `429` per-day | key is done until tomorrow | park it until the next UTC day, use the next key |
| `401` / `403` invalid | key is revoked or wrong | mark it dead for this run, never touch it again |
| `404` model | that model is not available | skip the whole model, move down the chain |
| `503` overloaded | Google is having a moment | short backoff, try another key |

Model chain, tried in order (all four verified live on 2026-12-14):

```
gemini-3.5-flash-lite  ->  gemini-3.1-flash-lite  ->  gemini-flash-lite-latest  ->  gemini-3.5-flash
   500 req/day             500 req/day              alias, auto-updates            20 req/day
```

`gemini-3.5-flash-lite` is the right primary: on the free tier it allows
**500 requests/day**, while the full `3.x Flash` models allow only **20/day**.
It is also the cheapest per token, the lowest latency (~1.8s), and produced the
most natural colloquial Sinhala of the models tested — `3.1-flash-lite` drifts
slightly formal by comparison.

> `gemini-2.5-flash-lite` still appears in Google's model list but returns
> `404 NOT_FOUND` on generate, so it has been removed from the chain.

Keys are picked **least-used-first**, so all your keys drain evenly instead of
burning the first one to death before touching the second.

Run `python selftest.py` to watch all of this simulated offline — no keys
needed, 15 scenarios, all should pass.

---

## Settings reference (`.env`)

| Setting | Default | Notes |
|---|---|---|
| `ALLOWED_CHAT_IDS` | empty | whitelist of chats; empty = every chat. **Set this in production.** |
| `ADMIN_USER_IDS` | empty | who can run `/stats`, `/keys`, `/models`, `/welcome`, `/setwelcome`, `/resetwelcome`, `/stickers` |
| `GEMINI_API_KEYS` | — | comma separated, add as many as you like |
| `GEMINI_MODELS` | 3.5-lite → 3.1-lite → lite-latest → 3.5-flash | fallback order |
| `GEMINI_THINKING` | `low` | `off` = fastest/cheapest, `default` = let Google decide |
| `GEMINI_MAX_OUTPUT_TOKENS` | `1024` | reply cap; thinking shares this budget, so do not go tiny |
| `SITE_URL` | `https://anilanka.netlify.app` | the site she helps with |
| `SUBTITLE_CHAT_ID` | `-1005698953558` | subtitle channel; `0` disables subtitle search |
| `SUBTITLE_CHAT_USERNAME` | `AniLankaSub` | public username for the channel-post button (`t.me/<name>/<id>`); empty = `t.me/c/...` |
| `CHANNEL_URL` | `https://t.me/AniLankaMain` | update channel |
| `COMMUNITY` | `AniLanka Community` | shown in `/start` and welcomes |
| `WELCOME_ENABLED` | `true` | greet new group members |
| `STICKERS_ENABLED` | `true` | send stickers |
| `STICKER_PACK` | `luckystarnicole` | pack name from `t.me/addstickers/<name>` |
| `STICKER_COOLDOWN` | `60` | seconds between unprompted stickers per chat |
| `GROUP_MODE` | `mention` | or `always` |
| `TRIGGER_WORDS` | `nethu` | **extra** names, added to the built-in ones |
| `MAX_HISTORY_MESSAGES` | `16` | context kept per chat |
| `USER_COOLDOWN` | `6` | seconds between one person's requests |
| `CHAT_COOLDOWN` | `1.5` | seconds between answers in a chat |
| `DAILY_LIMIT_PER_KEY` | `470` | stay just under Google's 500 so it degrades politely |
| `BOT_MODE` | `polling` | `webhook` when hosted; `render.yaml` sets this for you |
| `PORT` | `10000` | webhook mode only; Render injects it |
| `WEBHOOK_URL` | from `RENDER_EXTERNAL_URL` | public base URL, webhook mode only |
| `WEBHOOK_PATH` | `/telegram` | path Telegram posts to |
| `WEBHOOK_SECRET` | derived from the token | signs every webhook request |
| `SERVE_HEALTH` | `auto` | open `/health` on `$PORT` in polling mode; `auto` = only when a platform supplies `PORT` |

Tuning the personality is done in `persona.py`. All the Sinhala language rules
live at the top of that file.

Changing what she knows about the site is done in `anilanka.py` — the
`KNOWLEDGE` block and the welcome message templates. Edit a page list, add a
feature, or reword a greeting and it takes effect on the next restart.

---

## Files

```
bot.py        main app - handlers, triggers, rate limits, new-member welcomes
gemini.py     API client, key rotation, model fallback, error classification
persona.py    Natsuki's character + Sinhala language rules
anilanka.py   site knowledge, branding, welcome message templates
catalog.py    live lookup of the site catalogue (is this anime on AniLanka?)
subtitles.py  subtitle channel index + search (finds subtitle files on request)
stickers.py   sticker pack loading, emoji->sticker lookup, tag parsing
memory.py     SQLite conversation history
config.py     .env loading and validation
check.py      health check: token + keys + models
selftest.py   offline simulation of every failover path
livetest.py   run the real pipeline without Telegram, see her replies
test_clean.py output-cleanup tests (foreign scripts, kaomoji, markdown)
test_scope.py chat whitelist + admin tests (locked-group behaviour)
test_trigger.py name-trigger tests (nethuki / nethukii / නෙතුකි, no false hits)
test_catalog.py site lookup tests (tag, ranking, found/not-found/unreachable)
test_subtitles.py subtitle channel index + search + send + /scan tests
test_welcome.py welcome greeting + /setwelcome /resetwelcome tests
welcome.py    custom welcome capture (text/GIF/photo/video + buttons) and rendering
test_webhook.py webhook server tests (secret, routes, update queue)
webserver.py  the HTTP server used when hosted: /health + the webhook route
main.py       shim for hosts that insist on running `python main.py`
render.yaml   Render Blueprint - one-click deploy
run.bat       start the bot on Windows
data/         created automatically - database and logs
```

Test without touching Telegram:

```bat
python selftest.py          :: 15 failover scenarios, no keys needed
python test_clean.py        :: output scrubber, no keys needed
python test_scope.py        :: chat lock, no keys needed
python test_trigger.py      :: name triggers, no keys needed
python test_catalog.py      :: site lookup logic, no keys or network needed
python test_subtitles.py    :: subtitle channel index + search + /scan, no keys or network needed
python test_welcome.py      :: welcome greeting + edit commands, no keys needed
python test_webhook.py      :: webhook server, no keys needed
python livetest.py          :: full pipeline, prints her replies
python livetest.py "ඔයාට කොහොමද"   :: ask one thing
```

---

## Troubleshooting

**`[FAIL] No model answered`**
The key is wrong, or the project behind it does not have the Generative
Language API enabled. Create a fresh key at aistudio.google.com and try again.
Make sure there is no trailing space when pasting into `.env`.

**Bot is online but silent in the group**
Two things cause this, check in order:

1. `ALLOWED_CHAT_IDS` does not contain this group's id. Send `/id` — that
   command is never blocked — and compare. Remember group ids are negative.
2. Privacy mode is on, so it only sees messages that mention it, reply to it,
   or are commands. That is intended for `GROUP_MODE=mention`. Use
   `@Nethukii_bot` or call it by name.

**She said "මෙතන මට වැඩ කරන්න බෑ" and went quiet**
She was added to a group that is not in `ALLOWED_CHAT_IDS`. Either add that id
to the list, or leave her in the main group only.

**`අදට මගේ AI quota ඉවරයි`**
Every key hit its daily limit. Add more keys, or wait for the UTC reset.

**`Conflict: can't use getUpdates method while webhook is active`**
A webhook is registered, so polling refuses to start. Either you are running
`run.bat` while Render is also live (close one), or you switched back to your PC
without clearing it: `python bot.py --clear-webhook`.

**`Conflict: terminated by other getUpdates request; make sure that only one bot instance is running`**
Two copies of the bot are polling the same token at the same time — typically
the copy on your PC and the copy on the server (Pella). Telegram allows only
one; the loser gets this error every few seconds and the winner answers the
chat. The bot now prints it as one short warning per minute instead of a long
traceback, but the fix is operational: run **one** instance.

- Want the server to be the live bot? Close the local window (or don't start
  `run.bat`). Check with `tasklist | findstr python` — nothing should be listed.
- Want to test on your PC? Stop the server app first, or make a second test bot
  with @BotFather and put its token in the PC's `.env`.
- Remember `data/` is per machine: the subtitle index (`data/subtitles.db`)
  and chat memory (`data/natsuki.db`) do not move between PC and server.
  Backfill subtitles on the instance that actually answers.

**Render deploy fails, or the service starts then goes unhealthy**
The health check is `/health`. If that 404s or errors, Render marks the deploy
bad. Check the logs for `webhook set ->` and `listening on 0.0.0.0:10000`. A
missing `WEBHOOK_URL`/`RENDER_EXTERNAL_URL` exits early with a clear message
instead of starting half-broken.

**Bot answers locally but is dead on Render**
Almost always `ALLOWED_CHAT_IDS`: the values in `.env` do not reach Render. Set
them in the dashboard under Environment. `/id` works even in a blocked chat, so
you can always confirm the id.

**Deploy fails, or the app starts then gets killed for "no open port"**
On a host, the bot must listen on `$PORT`. In webhook mode it does that itself;
in polling mode it does it automatically whenever the platform provides `PORT`
(`SERVE_HEALTH=auto`). If the platform does *not* provide `PORT`, set it to
whatever the panel expects, or set `SERVE_HEALTH=true`. Start command should be
`python -u bot.py`.

**Sinhala shows as boxes in the console window**
Cosmetic only — the bot is fine. `run.bat` already switches the console to
UTF-8; if it persists, change the console font to Nirmala UI or Consolas.

---

## Note on the token

`.env` holds your bot token and API keys. It is listed in `.gitignore`, so it
will not be committed if you push this to git. Do not share it — anyone with
the token controls the bot.
