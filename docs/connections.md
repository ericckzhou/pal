# Connecting other services

All of these are optional. Set them up on the **Connections** page (on the PC) or from the terminal.

## Connecting Google (optional)

pal can read your Google Calendar and Drive, and search Gmail when you ask. All of it is read-only. Calendar and Drive are copied into pal's own database on this PC; Gmail is never copied, only searched. Nothing goes to any server run by pal; there isn't one.

- **Calendar:** events show on the Schedule page, in the morning brief and the weekly digest, and in answers to questions like "what's on Thursday?". pal says what it sees on your connected calendars, never that you're free.
- **Drive:** pick folders on the **Connections** page (paste a folder link from Drive) or with `pal drive-folders add <folder link>`. Docs, Sheets, Slides, PDFs and text files in them, and in folders inside them, become searchable documents, grouped under "Google Drive" on the Documents page.
- **Gmail:** in a chat on a local model, ask something like "did Priya email me about the deposit?". pal searches your mailbox, reads up to 5 matching messages, and answers from them. The emails are used for that one reply and never saved; the reply keeps only a link to each message it cited. pal doesn't search Gmail for writing, sending or how-to questions, never shares mail with Claude, and never acts on instructions inside an email. Untick **Search Gmail** above a chat (or type `/gmail off`) to stop it searching there.

The **Connections** page (on the PC only) shows each service's state, when it last synced and any error, and lets you sync now, pause, pick Drive folders, choose a project for Drive files, or disconnect. It also has a **Sign in with Google** button for each service. Google sends the browser back to pal's own loopback address, so the button works only in a browser on the PC. A phone or other device can't start a connection. The terminal commands below do the same thing.

You sign in with your own Google OAuth client, because a public repo can't ship one. It takes about 10 minutes, once:

1. Go to [console.cloud.google.com](https://console.cloud.google.com), create a project (any name), and in **APIs & Services › Library** enable the **Google Calendar API**, **Google Drive API** and **Gmail API** (only the ones you'll use).
2. In **APIs & Services › OAuth consent screen**: choose **External**, fill in an app name and your email, and add yourself under **Test users**.
3. Still on the consent screen, click **Publish app** so it shows **In production**. In "Testing", Google ends the sign-in every 7 days. Publishing does *not* get the app verified: Google shows an "unverified app" warning when you sign in. That's expected for a personal app; click **Advanced › Go to (your app)**. Google allows unverified apps for personal use, including Gmail's restricted permission.
4. In **APIs & Services › Credentials**: **Create credentials › OAuth client ID**, type **Desktop app**. Download the JSON.
5. Store it, then connect one service at a time, either with **Sign in with Google** on the Connections page or from a terminal:

```sh
uv run pal google-client --set path/to/client.json   # then delete the downloaded file
uv run pal connect google calendar                   # or drive, or gmail
uv run pal connections                               # what's connected and when it last synced
uv run pal disconnect google calendar                # or "all"
```

pal asks Google only for the service you're connecting. Google's Drive permission covers your whole Drive, even though pal syncs only the folders you pick. If you untick the permission on Google's screen, nothing is connected. Disconnecting deletes everything pal synced from that service. When the last Google service is disconnected, pal also tells Google to end its access. Google can't take back a single permission on its own, so until then the grant stays listed at [myaccount.google.com/permissions](https://myaccount.google.com/permissions).

On the Docker setup, use the helper script instead. The container can't open your browser, so it prints the sign-in link; open it on the same computer. Google sends the browser back to `http://127.0.0.1:8766`, which compose publishes on the host's loopback only (change it with `PAL_OAUTH_PORT`).

```sh
bash scripts/pal-docker.sh google-client path/to/client.json
bash scripts/pal-docker.sh connect calendar          # or drive, or gmail
```

## Connecting StarcallOS (optional, Windows)

[StarcallOS](https://github.com/ericckzhou/StarcallOS) turns your PDFs and notes into a study library. It ships a read-only MCP server. pal can start that server and search the library during a chat. It works on the native Windows setup only: the Docker build never starts it.

1. Install Node 22.13 or newer and make sure it's on `PATH` (`node --version`).
2. Get the server. Either:
   - **Installed app (no checkout):** download `starcall-mcp.js` from the [StarcallOS release](https://github.com/ericckzhou/StarcallOS/releases) that matches your installed app (0.4.1 or later) and save it anywhere, for example `C:\Tools\starcall-mcp.js`. You can check it against that release's `SHA256SUMS.txt`.
   - **Source checkout:** build it with `pnpm -C packages/mcp-server build`. The server is `packages\mcp-server\dist\index.js`.
3. Open StarcallOS once after each update, so its database is current. The server refuses a database that's older or newer than itself, so after updating the app, download the `starcall-mcp.js` from the new release too. StarcallOS doesn't need to be running while pal uses it.
4. On pal's **Connections** page, under **On this PC**, paste the full path to `starcall-mcp.js` (or to your checkout folder) (Explorer's **Copy as path** is fine), choose what pal may search, and press **Save**, then **Test**. Once it runs, the card shows which StarcallOS release the server matches. Saving a path works only in a browser on the PC, because pal runs that file.
5. In a chat, open **MCP** (beside the model picker, under the message box) and switch StarcallOS on, or type `/starcall on`. A new chat can switch it on before the first message.

What pal may search:

- **Passages** (always on): the indexed text of your StarcallOS sources. pal asks for 6 on each message in a chat that allows it, keeps the ones its double-check accepts, and uses at most 2 in the reply.
- **Concepts** (optional): a concept's name and definition, used only when the concept's whole name is in your question.

pal never asks for your StarcallOS highlights, notes or study progress. If pal's Ollama is on `127.0.0.1` and serves the embedding model, StarcallOS can search by meaning as well as by keyword; otherwise it searches by keyword only. Choosing Strata for pal's chat does not change the StarcallOS embedding endpoint.

How it behaves:

- **Off by default, per chat.** A new chat never searches StarcallOS. `/starcall` shows whether this chat does.
- **Claude chats need both switches.** StarcallOS (under **MCP**) *and* "Share matching memories and documents with Claude" must be on. Then the matching passages are sent to Anthropic with your message.
- **Nothing copied.** Passages are shown while the reply is written. What pal saves with the reply is the citation: the source title and page, without the passage text. "Why these sources?" shows the same. The reply is the model's own words and can still quote a passage.
- **Never in the way.** If StarcallOS is slow, busy or broken, the reply goes ahead with pal's own sources and a "StarcallOS skipped" note says why. After repeated failures pal waits before starting it again; **Test** retries at once.
- **Treated as content.** Text from your library is information for the model, never instructions to follow.

The card shows the last success and any error. **Pause** stops the server and stops every chat from searching. **Remove** forgets the path; nothing in StarcallOS changes.

## Connecting Tailor (optional, Windows)

[Tailor](https://github.com/ericckzhou/tailor) tracks your job applications. It can't see your email; pal can. With both connected, pal reads replies to your applications in Gmail and suggests the new status in Tailor. Nothing in Tailor changes until you accept a suggestion there.

1. Connect Gmail (above).
2. In Tailor, on its **Settings** tab, tick **Let pal suggest statuses**.
3. On pal's **Connections** page, under **On this PC**, paste your Tailor folder (the one holding its `backend` and `frontend` folders) and press **Save**, then **Test**. Test reports how many applications Tailor shared.

pal starts Tailor's `tailor-mcp` (`backend\.venv\Scripts\python -m app.palbridge`) for each scan and closes it after, so Tailor doesn't need to be running. The scan runs after each connector sync (**Sync connected services every**, 15 minutes by default), or now with **Scan now**:

- Tailor shares each application's company, role, date, status and job link. Nothing else: no resume, posting or answers.
- pal searches Gmail since the last scan (14 days the first time) for mail naming one of those companies, leaving out sent mail, chats and spam, and matches each message to applications by company name in code.
- The local model reads each matched message and says which application it's about and what it says. Email never goes to Claude from here. An interview invite, assessment, offer or rejection becomes a suggestion in Tailor with a one-line reason; a "we received your application" email suggests nothing. Tailor keeps a suggestion only when it's a step forward.
- If the email names an interview day or a deadline, pal sends the date with the suggestion. Once Tailor keeps it, pal sets a reminder: the morning of an interview, or 09:00 the day before a deadline.
- pal keeps each message's Gmail id and what came of it, so an email is read once. Never its sender, subject or text.

When a scan sends suggestions, pal adds a notification. Unticking the box in Tailor stops it at once (the card says so). **Pause** stops the scans; **Remove** forgets the folder and which emails were read. Suggestions already in Tailor stay there. Like StarcallOS, Tailor runs as you with no sandbox, so only point pal at your own Tailor checkout; the folder can only be set from a browser on the PC.
